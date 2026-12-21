from __future__ import annotations

import asyncio
import json
import math
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Literal
import socket
from urllib.parse import quote, urlparse

import httpx
from cryptography.exceptions import InvalidTag
from fastapi import Cookie, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .accounts import AccountStore, SESSION_COOKIE_NAME
from .comfy_bootstrap import BuiltinComfyManager
from .engine import create_engine, probe_node
from .hardware import detect_hardware, resource_root
from .i18n import translate_api_detail
from .jobs import JobManager, JobStore, ROOT_FOLDER_ID, TERMINAL_STATES, UNFILED_FOLDER_ID, create_video_preview, output_file_name, output_file_stem, prepare_output_path, utc_now
from .local_comfy import LocalComfySupervisor
from .local_state import LocalStateStore
from .model_manager import ModelManager
from .nodes import NodeRegistry
from .peering import (
    PairingRateLimiter,
    PeeringDiscoveryService,
    discover_network_endpoints,
    is_loopback_client,
    is_private_or_tailscale_client,
    is_usable_advertised_ipv4,
    local_peer_addresses,
    normalize_peer_url,
    routable_local_url_for_peer,
)
from .prompts import FL2VA_SYSTEM_PROMPT
from .ref2va_prompts import REF2VA_SYSTEM_PROMPT
from .runninghub import assign_media_fields, normalize_parameters, output_media_type
from .settings import settings
from .workflows import REFERENCE_LIMITS, WorkflowRegistry, eligible_node_ids, validate_workflow_config


ExecutionMode = Literal["native", "turbo-lora", "dual-sampling", "h3-sa", "vdn-h3", "h3-nsfw", "digital-human"]
ModelVariant = Literal["fl2va-fp8", "ref2va-fp8"]
TaskType = Literal["generation", "upscale"]
UpscaleCategory = Literal["real", "anime", "3d"]
APP_VERSION = "1.0.0"
UpscaleScale = int
PEER_CLIENT_COOKIE_NAME = "h3_peer_token"
PEER_LIBRARY_FOLDER_ID = "__peers__"
_INTERNAL_PROXY_SECRET = secrets.token_urlsafe(32)


settings.ensure_directories()
store = JobStore(settings.jobs_dir)
builtin_comfy = BuiltinComfyManager(settings.data_dir)
model_manager = ModelManager(resource_root() / "model-manifest.json")
account_store = AccountStore(settings.data_dir / "config.db")
pairing_limiter = PairingRateLimiter()
node_registry = NodeRegistry(settings.data_dir / "config.db")
local_state = LocalStateStore(settings.data_dir / "config.db")
workflow_registry = WorkflowRegistry(
    settings.data_dir / "config.db",
    resource_root() / "workflows",
)
local_comfy = LocalComfySupervisor(
    settings.data_dir / "local-comfy",
    event_sink=store.system_log,
    on_ready=lambda _: manager.wake_health_check(),
)
manager = JobManager(
    store,
    lambda node: create_engine(settings, node, workflow_registry=workflow_registry),
    nodes=node_registry.configs(),
    health_probe=(
        probe_node
        if settings.engine_backend == "comfyui" and not settings.fake_engine
        else None
    ),
    health_interval=node_registry.health_interval(),
    node_runtime_update=node_registry.update_runtime,
)
manager.exclude_runninghub_auto = local_state.general_settings()["exclude_runninghub_auto"]
discovery_service = PeeringDiscoveryService(
    http_port=settings.port,
    status_provider=lambda: {
        "device_id": local_state.device_id,
        "machine_name": local_state.machine_name,
        "sharing_enabled": local_state.sharing_enabled,
        "version": APP_VERSION,
    },
)
proxy_poll_tasks: dict[str, asyncio.Task] = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    manager.start()
    discovery_service.start()
    for job_id in store.active_proxy_job_ids():
        schedule_proxy_poll(job_id)
    try:
        yield
    finally:
        discovery_service.stop()
        tasks = list(proxy_poll_tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        proxy_poll_tasks.clear()
        manager.stop()
        local_comfy.shutdown()


app = FastAPI(
    title="MiniMax H3 Studio API",
    version=APP_VERSION,
    description="MiniMax H3 video generation and ComfyUI / RunningHub workflow control service.",
    lifespan=lifespan,
)


@app.middleware("http")
async def asset_cache_control(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


def _extract_peer_client_token(request: Request | None) -> str:
    if request is None:
        return ""
    header_tok = request.headers.get("x-h3-peer-token", "").strip()
    if header_tok:
        return header_tok
    cookie_tok = request.cookies.get(PEER_CLIENT_COOKIE_NAME, "").strip()
    if cookie_tok:
        return cookie_tok
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() if auth.startswith("Bearer ") else ""


def _has_valid_paired_client_access(request: Request | None) -> bool:
    if request is None or not local_state.sharing_enabled:
        return False
    client_host = request.client.host if request.client else None
    if client_host and not is_private_or_tailscale_client(client_host):
        return False
    token = _extract_peer_client_token(request)
    if not token:
        return False
    return local_state.authenticate_peer(token) is not None


@app.middleware("http")
async def desktop_network_boundary(request: Request, call_next):
    client_host = request.client.host if request.client else None
    if settings.desktop_mode and not is_loopback_client(client_host):
        path = request.url.path
        private_net = not client_host or is_private_or_tailscale_client(client_host)
        remote_allowed = (
            path == "/AGENT.md"
            or path == "/docs"
            or path == "/openapi.json"
            or (
                private_net
                and (
                    path == "/api/v1/peering/discover"
                    or path == "/api/v1/peering/pair"
                    or path == "/api/v1/peering/pair-client"
                    or path == "/api/v1/peering/revoke"
                    or path.startswith("/api/v1/peering/export/")
                    or path.startswith("/api/v1/peering/proxy/")
                )
            )
            or _has_valid_paired_client_access(request)
        )
        if not remote_allowed:
            return JSONResponse(
                status_code=403,
                content={
                    "detail": translate_api_detail(
                        "桌面应用仅允许本机访问普通接口",
                        request.headers.get("accept-language"),
                    )
                },
            )
    return await call_next(request)


class GenerationPatch(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    title: str | None = Field(None, max_length=120)
    prompt: str | None = Field(None, max_length=12000)
    width: int | None = None
    height: int | None = None
    ratio: str | None = Field(None, max_length=20)
    megapixels: float | None = Field(None, gt=0, le=16)
    duration: float | None = None
    steps: int | None = None
    seed: int | None = Field(None, ge=0, le=2**31 - 1)
    model_variant: ModelVariant | None = None
    execution_mode: ExecutionMode | None = None
    task_type: TaskType | None = None
    upscale_category: UpscaleCategory | None = None
    upscale_scale: UpscaleScale | None = None
    auto_upscale: bool | None = None
    auto_upscale_category: UpscaleCategory | None = None
    auto_upscale_scale: UpscaleScale | None = None
    sa_tau: float | None = Field(None, ge=0, le=4)
    sa_start_percent: float | None = Field(None, ge=0, le=1)
    sa_end_percent: float | None = Field(None, ge=0, le=1)
    sa_min_tokens: int | None = Field(None, ge=0, le=1048576)
    sa_int8_qk: bool | None = None
    sa_int8_pv: bool | None = None
    sa_sink_conditioning: Literal["exact_kv", "exact_kv_and_rows", "off"] | None = None
    sa_morton: bool | None = None
    sa_morton_curve: Literal["3d", "2d_frame"] | None = None
    sa_dense_blocks: str | None = Field(None, max_length=256)
    sa_stage2_denoise: float | None = Field(None, ge=0, le=1)
    lyrics: str | None = Field(None, max_length=12000)
    comfy_node: str | None = Field(None, min_length=1, max_length=200)
    runninghub_parameters: dict[str, object] | None = None


class RegenerateRequest(BaseModel):
    folder_id: str | None = Field(default=None, max_length=100)


class AssetFolderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class AssetFolderUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class AssetFolderMove(BaseModel):
    job_ids: list[str] = Field(min_length=1, max_length=500)
    folder_id: str | None = Field(default=None, max_length=100)


class GenerationRename(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class OptimizePromptRequest(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    prompt: str = Field(min_length=2, max_length=12000)
    base_url: str = Field(min_length=8, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    references: list[dict[str, str]] = Field(default_factory=list, max_length=15)
    duration: float = Field(default=5, ge=1, le=300)
    model_variant: Literal["fl2va-fp8", "ref2va-fp8"] = "fl2va-fp8"
    execution_mode: Literal["native", "h3-sa", "vdn-h3"] = "native"


class ComfyNodeCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(default="", max_length=500)
    provider: Literal["comfyui", "runninghub"] = "comfyui"
    api_key: str = Field(default="", max_length=2000)
    workflow_url: str = Field(default="", max_length=500)
    max_concurrency: int = Field(default=1, ge=1, le=64)
    launch_path: str = Field(default="", max_length=1000)


class ComfyNodeUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(default="", max_length=500)
    enabled: bool = True
    provider: Literal["comfyui", "runninghub"] | None = None
    api_key: str | None = Field(default=None, max_length=2000)
    workflow_url: str | None = Field(default=None, max_length=500)
    max_concurrency: int | None = Field(default=None, ge=1, le=64)
    launch_path: str | None = Field(default=None, max_length=1000)


class ComfySettingsUpdate(BaseModel):
    health_interval_seconds: float = Field(ge=5, le=3600)


class WorkflowConfigCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    workflow_json: dict[str, Any]
    field_mappings: dict[str, dict[str, str]] = Field(default_factory=dict)
    reference_mappings: list[dict[str, Any]] = Field(default_factory=list, max_length=45)
    static_inputs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    result_node_id: str = Field(min_length=1, max_length=100)
    media_type: Literal["image", "video", "audio"]
    target_node_ids: list[str] = Field(min_length=1, max_length=32)
    visible_in_composer: bool = True


class WorkflowConfigUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    workflow_json: dict[str, Any] | None = None
    field_mappings: dict[str, dict[str, str]] | None = None
    reference_mappings: list[dict[str, Any]] | None = Field(default=None, max_length=45)
    static_inputs: dict[str, dict[str, Any]] | None = None
    result_node_id: str | None = Field(default=None, min_length=1, max_length=100)
    media_type: Literal["image", "video", "audio"] | None = None
    target_node_ids: list[str] | None = Field(default=None, max_length=32)
    visible_in_composer: bool | None = None


class WorkflowSyncRequest(BaseModel):
    node_ids: list[str] | None = Field(default=None, max_length=32)
    manual_confirm: bool = False


class AISettingsUpdate(BaseModel):
    enabled: bool = False
    base_url: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=200)
    api_key: str | None = Field(default=None, max_length=2000)
    clear_api_key: bool = False


class PeeringSettingsUpdate(BaseModel):
    enabled: bool | None = None
    machine_name: str | None = Field(default=None, max_length=80)


class GeneralSettingsUpdate(BaseModel):
    show_runtime_logs: bool | None = None
    show_peering: bool | None = None
    backup_outputs: bool | None = None
    auto_compress_large_images: bool | None = None
    runninghub_enabled: bool | None = None
    exclude_runninghub_auto: bool | None = None
    remote_disconnect_policy: Literal["encrypt", "delete"] | None = None
    remote_records_key: str | None = Field(default=None, min_length=8, max_length=256)
    bind_local_comfyui: bool | None = None
    local_comfy_command: str | None = Field(default=None, max_length=2000)
    eros_model_tier: Literal["auto", "bf16", "int8", "w4a8-14gb"] | None = None


class BuiltinComfyPrepareRequest(BaseModel):
    node_id: str | None = Field(default=None, max_length=120)
    start_service: bool = False


class AccountAuthRequest(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    password: str = Field(min_length=4, max_length=128)
    remember: bool = True
    device_name: str = Field(default="", max_length=80)


class UserStoragePurgeRequest(BaseModel):
    user_id: str = Field(default="", max_length=100)
    scope: Literal["outputs", "cache", "all"] = "outputs"
    password: str = Field(default="", max_length=128)


class AssetArtifactsDeleteRequest(BaseModel):
    job_ids: list[str] = Field(min_length=1, max_length=200)


class LocalAssetsDeleteRequest(BaseModel):
    asset_ids: list[str] = Field(min_length=1, max_length=500)


class PeerAssetUnlockRequest(BaseModel):
    owner_device_id: str = Field(min_length=8, max_length=100)
    records_key: str = Field(min_length=8, max_length=256)


class PeerConnectRequest(BaseModel):
    address: str = Field(min_length=8, max_length=500)
    code: str = Field(min_length=6, max_length=6)


class PeerPairRequest(BaseModel):
    device_id: str = Field(min_length=8, max_length=100)
    device_name: str = Field(min_length=1, max_length=80)
    address: str = Field(min_length=8, max_length=500)
    addresses: list[str] = Field(default_factory=list, max_length=16)
    code: str = Field(min_length=6, max_length=6)
    callback_token: str = Field(min_length=20, max_length=200)
    records_key: str = Field(min_length=8, max_length=256)


class PeerClientPairRequest(BaseModel):
    device_id: str = Field(min_length=8, max_length=100)
    device_name: str = Field(min_length=1, max_length=80)
    code: str = Field(min_length=6, max_length=6)
    client_type: Literal["android", "client"] = "android"


class IncognitoAuthRequest(BaseModel):
    code: str = Field(min_length=1, max_length=200)


async def authorize(
    request: Request = None,
    authorization: Annotated[str | None, Header()] = None,
    api_cookie: Annotated[str | None, Cookie(alias="h3_api_key")] = None,
) -> None:
    if not settings.api_key:
        return
    if authorization == f"Bearer {settings.api_key}" or api_cookie == settings.api_key:
        return
    if _has_valid_paired_client_access(request):
        return
    if authorization != f"Bearer {settings.api_key}":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的 API Key")


def _extract_user_session_token(request: Request | None) -> str:
    if request is None:
        return ""
    header_tok = request.headers.get("x-h3-user-token", "").strip()
    if header_tok:
        return header_tok
    return request.cookies.get(SESSION_COOKIE_NAME, "").strip()


def resolve_request_user(request: Request | None) -> dict[str, Any] | None:
    token = _extract_user_session_token(request)
    if not token:
        return None
    return account_store.authenticate_session(token)


def resolve_owner_user_id(request: Request | None) -> str:
    user = resolve_request_user(request)
    return str(user["id"]) if user else ""


def job_belongs_to_owner(job: dict[str, Any], owner_user_id: str) -> bool:
    item_owner = str(job.get("owner_user_id") or "").strip()
    return item_owner == "" or item_owner == owner_user_id


def align_frames(duration: float) -> int:
    frames = max(5, round(duration * 24))
    while frames % 17 != 5:
        frames += 1
    return frames


def validate_generation(
    width: int,
    height: int,
    duration: float,
    steps: int,
    execution_mode: str = "native",
) -> None:
    if execution_mode == "upscale":
        return
    if execution_mode == "dual-sampling":
        if not 1 <= duration <= 15:
            raise HTTPException(status_code=422, detail="双采工作流时长范围为 1–15 秒")
        if not 4 <= steps <= 50:
            raise HTTPException(status_code=422, detail="双采工作流采样步数范围为 4–50")
        if width % 32 or height % 32 or width < 352 or height < 352:
            raise HTTPException(status_code=422, detail="宽高必须是 32 的倍数，且不低于 352×352")
        return
    if execution_mode == "h3-sa" and steps != 8:
        raise HTTPException(status_code=422, detail="H3 SA 固定使用 8 步 LoRA 采样")
    if execution_mode == "vdn-h3" and not 8 <= steps <= 50:
        raise HTTPException(status_code=422, detail="VDN-H3 步数范围为 8–50")
    if width % 32 or height % 32 or width < 352 or height < 352:
        raise HTTPException(status_code=422, detail="宽高必须是 32 的倍数，且不低于 352×352")
    max_duration = 300 if execution_mode == "h3-sa" else 15
    if not 1 <= duration <= max_duration:
        duration_label = "H3 SA" if execution_mode == "h3-sa" else "VDN-H3" if execution_mode == "vdn-h3" else "H3"
        raise HTTPException(status_code=422, detail=f"{duration_label} 时长范围为 1–{max_duration:g} 秒")
    if execution_mode == "digital-human" and steps != 20:
        raise HTTPException(status_code=422, detail="数字人模式固定使用 20 步")
    if execution_mode != "digital-human" and not 4 <= steps <= 50:
        raise HTTPException(status_code=422, detail="采样步数范围为 4–50")


def validate_sa_parameters(
    *,
    tau: float = 1.3,
    start_percent: float = 0.2,
    end_percent: float = 0.9,
    min_tokens: int = 4096,
    stage2_denoise: float = 0.35,
) -> None:
    values = (tau, start_percent, end_percent, stage2_denoise)
    if not all(math.isfinite(float(value)) for value in values):
        raise HTTPException(status_code=422, detail="H3 SA 参数必须为有限数值")
    if not 0 <= tau <= 4:
        raise HTTPException(status_code=422, detail="H3 SA tau 范围为 0–4")
    if not 0 <= start_percent < end_percent <= 1:
        raise HTTPException(status_code=422, detail="H3 SA 加速起止比例必须满足 0 ≤ start < end ≤ 1")
    if not 0 <= stage2_denoise <= 1:
        raise HTTPException(status_code=422, detail="H3 SA 二阶段 denoise 范围为 0–1")
    if type(min_tokens) is not int or not 0 <= min_tokens <= 1048576:
        raise HTTPException(status_code=422, detail="H3 SA 最小 token 数范围为 0–1048576")


def classify_upload(upload: UploadFile, allow_file: bool = False) -> str:
    content_type = (upload.content_type or "").lower()
    if content_type.startswith("image/"):
        return "image"
    if content_type.startswith("video/"):
        return "video"
    if content_type.startswith("audio/"):
        return "audio"
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}:
        return "image"
    if suffix in {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}:
        return "video"
    if suffix in {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus"}:
        return "audio"
    if allow_file:
        return "file"
    raise HTTPException(status_code=422, detail=f"不支持的素材类型：{upload.filename}")


def remote_output_suffix(response: httpx.Response, media_type: str) -> str:
    disposition = response.headers.get("content-disposition", "")
    if disposition:
        message = Message()
        message["content-disposition"] = disposition
        filename = message.get_filename() or ""
        suffix = Path(filename).suffix.lower()
        if 1 < len(suffix) <= 10 and suffix[1:].isalnum():
            return suffix

    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    known_suffixes = {
        "video/mp4": ".mp4",
        "video/webm": ".webm",
        "video/quicktime": ".mov",
        "video/x-matroska": ".mkv",
        "audio/flac": ".flac",
        "audio/wav": ".wav",
        "audio/x-wav": ".wav",
        "audio/mpeg": ".mp3",
        "audio/mp4": ".m4a",
        "audio/x-m4a": ".m4a",
        "audio/ogg": ".ogg",
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
    }
    if content_type in known_suffixes:
        return known_suffixes[content_type]
    guessed = mimetypes.guess_extension(content_type, strict=False) if content_type else None
    if guessed and 1 < len(guessed) <= 10 and guessed[1:].isalnum():
        return guessed.lower()
    return {"video": ".mp4", "audio": ".flac", "image": ".png"}.get(media_type, ".bin")


def validate_references(
    model_variant: str,
    kinds: list[str],
    execution_mode: str = "native",
) -> None:
    if execution_mode == "upscale":
        if len(kinds) != 1 or kinds[0] not in {"image", "video"}:
            raise HTTPException(status_code=422, detail="超分任务需要上传 1 张图片或 1 段视频")
        return
    if execution_mode == "dual-sampling":
        if model_variant != "ref2va-fp8" or not kinds or any(kind != "image" for kind in kinds):
            raise HTTPException(status_code=422, detail="双采工作流需要至少一张图片参考")
        if len(kinds) > 9:
            raise HTTPException(status_code=422, detail="双采工作流最多支持 9 张图片参考")
        return
    if not kinds:
        raise HTTPException(status_code=422, detail="至少需要一份参考素材")
    if execution_mode == "digital-human":
        if model_variant != "ref2va-fp8" or sorted(kinds) != ["audio", "image"]:
            raise HTTPException(status_code=422, detail="数字人模式需要上传 1 张人物图片和 1 段驱动音频")
        return
    counts = {kind: kinds.count(kind) for kind in ("image", "video", "audio")}
    if model_variant == "fl2va-fp8":
        if any(kind != "image" for kind in kinds) or not 1 <= counts["image"] <= 2:
            raise HTTPException(status_code=422, detail="FL2VA 仅支持 1 张首帧，或首帧/尾帧两张图片")
        return
    if counts["image"] > 9 or counts["video"] > 3 or counts["audio"] > 3:
        raise HTTPException(status_code=422, detail="Ref2VA 最多支持 9 张图片、3 段视频和 3 段音频")


def validate_execution_mode(
    execution_mode: str,
    model_variant: str,
    incognito: bool,
) -> None:
    if execution_mode == "upscale":
        return
    if execution_mode in {"native", "turbo-lora"}:
        if model_variant not in {"fl2va-fp8", "ref2va-fp8"}:
            raise HTTPException(status_code=422, detail="不支持的模型规格")
        return
    if execution_mode == "h3-sa":
        if model_variant not in {"fl2va-fp8", "ref2va-fp8"}:
            raise HTTPException(status_code=422, detail="H3 SA 仅支持 FL2VA FP8 或 Ref2VA FP8")
        return
    if execution_mode == "vdn-h3":
        if model_variant not in {"fl2va-fp8", "ref2va-fp8"}:
            raise HTTPException(status_code=422, detail="VDN-H3 仅支持 FL2VA FP8 或 Ref2VA FP8")
        return
    if execution_mode == "dual-sampling":
        if model_variant != "ref2va-fp8":
            raise HTTPException(status_code=422, detail="双采工作流仅支持 Ref2VA FP8")
        return
    if execution_mode == "digital-human":
        if model_variant != "ref2va-fp8":
            raise HTTPException(status_code=422, detail="数字人模式仅支持 Ref2VA FP8")
        return
    if execution_mode != "h3-nsfw":
        raise HTTPException(status_code=422, detail="不支持的执行方案")
    if not incognito:
        raise HTTPException(status_code=403, detail="H3 NSFW 模式仅限无痕模式")
    if model_variant not in {"fl2va-fp8", "ref2va-fp8"}:
        raise HTTPException(status_code=422, detail="H3 NSFW 模式仅支持 FL2VA FP8 或 Ref2VA FP8")


def validate_upscale_parameters(
    task_type: str,
    category: str,
    scale: int,
) -> None:
    if task_type != "upscale":
        return
    if category not in {"real", "anime", "3d"}:
        raise HTTPException(status_code=422, detail="超分分类必须为 real、anime 或 3d")
    if scale not in {2, 4}:
        raise HTTPException(status_code=422, detail="超分倍率必须为 2 或 4")


def validate_auto_upscale_parameters(
    enabled: bool,
    task_type: str,
    model_variant: str,
    execution_mode: str,
    category: str,
    scale: int,
    provider: str = "comfyui",
) -> None:
    if not enabled:
        return
    if provider != "comfyui":
        raise HTTPException(status_code=422, detail="自动超分需要使用 ComfyUI 节点")
    if task_type != "generation":
        raise HTTPException(status_code=422, detail="当前任务类型不支持生成后自动超分")
    if not category or scale not in {2, 4}:
        raise HTTPException(status_code=422, detail="自动超分参数无效")
    validate_upscale_parameters("upscale", category, scale)


def probe_media(path: Path, max_duration: float | None = 15.1) -> tuple[float, bool]:
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=codec_type,duration",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        payload = json.loads(result.stdout)
        durations = [float(payload.get("format", {}).get("duration") or 0)]
        durations.extend(float(item.get("duration") or 0) for item in payload.get("streams", []))
        duration = max(durations)
        has_audio = any(item.get("codec_type") == "audio" for item in payload.get("streams", []))
    except (OSError, ValueError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        raise HTTPException(status_code=422, detail=f"无法读取媒体时长：{path.name}") from exc
    if duration <= 0:
        raise HTTPException(status_code=422, detail=f"无法读取媒体时长：{path.name}")
    if max_duration is not None and (duration < 1 or duration > max_duration):
        raise HTTPException(status_code=422, detail=f"视频和音频素材时长必须为 1–15 秒：{path.name}")
    return duration, has_audio


def probe_video_fps(path: Path) -> float:
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=r_frame_rate",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        raw = result.stdout.strip()
        if "/" in raw:
            numerator, denominator = raw.split("/", 1)
            fps = float(numerator) / float(denominator)
        else:
            fps = float(raw)
        if math.isfinite(fps) and 1 <= fps <= 120:
            return fps
    except (OSError, ValueError, ZeroDivisionError, subprocess.SubprocessError):
        pass
    return 24.0


async def save_upload(upload: UploadFile, destination: Path) -> int:
    written = 0
    limit = settings.max_upload_mb * 1024 * 1024
    with destination.open("wb") as target:
        while chunk := await upload.read(1024 * 1024):
            written += len(chunk)
            if written > limit:
                destination.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail=f"单个文件不能超过 {settings.max_upload_mb} MB")
            target.write(chunk)
    return written


@app.get("/health")
async def health():
    nodes = manager.nodes_public()
    online = sum(1 for node in nodes if node["healthy"])
    return {
        "status": "ok",
        "engine": "fake" if settings.fake_engine else settings.engine_backend,
        "gpu": settings.gpu_label,
        "queue_depth": manager.queue_depth,
        "nodes": nodes,
        "online_nodes": online,
        "parallel_capacity": manager.parallel_capacity,
        "health_interval_seconds": manager.health_interval,
        "version": APP_VERSION,
        "revision": store.revision,
        "platform": "macos" if sys.platform == "darwin" else "windows" if os.name == "nt" else "linux",
    }


def reload_comfy_nodes() -> None:
    try:
        manager.reconfigure(node_registry.configs(), node_registry.health_interval())
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def runninghub_runtime_values(profile: dict[str, object]) -> dict[str, object]:
    allowed = {
        "workflow_name",
        "runninghub_schema",
        "runninghub_schema_updated_at",
        "account_balance_coins",
        "account_balance_money",
        "account_currency",
        "account_current_tasks",
        "account_api_type",
        "account_error",
    }
    return {key: value for key, value in profile.items() if key in allowed}


async def identify_runninghub_node(config) -> dict[str, object]:
    profile = await asyncio.to_thread(probe_node, config)
    if not isinstance(profile, dict):
        raise HTTPException(status_code=422, detail="RunningHub 工作流参数识别失败")
    if profile.get("workflow_error"):
        raise HTTPException(status_code=422, detail=str(profile["workflow_error"]))
    if not isinstance(profile.get("runninghub_schema"), dict):
        raise HTTPException(status_code=422, detail="RunningHub 工作流未返回参数定义")
    return profile


def prepare_runninghub_request(
    workflow_profile: dict[str, object],
    prompt: str,
    parameters: object,
    manifest: list[dict[str, object]],
) -> tuple[dict[str, object], list[dict[str, object]]]:
    schema = workflow_profile.get("runninghub_schema")
    if not isinstance(schema, dict):
        raise HTTPException(status_code=422, detail="RunningHub 工作流参数定义不可用")
    if not isinstance(parameters, dict):
        raise HTTPException(status_code=422, detail="runninghub_parameters 必须是对象")
    try:
        primary_text_key = str(schema.get("primary_text_key") or "")
        submitted_parameters = dict(parameters)
        if primary_text_key and prompt:
            submitted_parameters[primary_text_key] = prompt
        normalized = normalize_parameters(schema, submitted_parameters)
        assigned_manifest = assign_media_fields(schema, manifest)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return normalized, assigned_manifest




def _local_node_hosts() -> set[str]:
    hosts = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
    try:
        hostname = socket.gethostname().strip().lower()
        if hostname:
            hosts.add(hostname)
        for info in socket.getaddrinfo(hostname, None):
            hosts.add(str(info[4][0]).lower())
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            hosts.add(probe.getsockname()[0].lower())
    except OSError:
        pass
    try:
        import psutil

        for addresses in psutil.net_if_addrs().values():
            for address in addresses:
                if address.family.name in {"AF_INET", "AF_INET6"}:
                    hosts.add(str(address.address).split("%", 1)[0].lower())
    except Exception:
        pass
    return hosts


LOCAL_NODE_HOSTS = _local_node_hosts()


def node_url_is_local(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return False
    return bool(host) and host in LOCAL_NODE_HOSTS


def _configured_external_comfy_root() -> Path | None:
    for base in (settings.comfy_output_dir, settings.comfy_input_dir):
        try:
            candidate = Path(base).parent
            if (candidate / "main.py").is_file() and (candidate / "comfy").is_dir():
                return candidate.resolve()
        except OSError:
            continue
    return None


def _is_builtin_comfy_path(launch_path: str) -> bool:
    cleaned = (launch_path or "").strip()
    if not cleaned:
        return _configured_external_comfy_root() is None
    try:
        resolved = builtin_comfy.resolve_comfy_root(cleaned).resolve()
        resolved.relative_to(builtin_comfy.base_dir.resolve())
        return True
    except (OSError, ValueError):
        return False


def _resolve_target_comfy_root(node_id: str | None = None) -> tuple[str, Path]:
    ext_root = _configured_external_comfy_root()
    if node_id:
        row = node_registry.get(node_id)
        if not row:
            raise HTTPException(status_code=404, detail="推理节点不存在")
        lp = str(row.get("launch_path") or "").strip()
        if not lp and ext_root is not None:
            return str(ext_root), ext_root
        return lp, builtin_comfy.resolve_comfy_root(lp)
    for row in node_registry.list(enabled_only=False):
        if row.get("provider") == "comfyui" and node_url_is_local(str(row.get("url") or "")):
            lp = str(row.get("launch_path") or "").strip()
            if not lp and ext_root is not None:
                return str(ext_root), ext_root
            return lp, builtin_comfy.resolve_comfy_root(lp)
    if ext_root is not None:
        return str(ext_root), ext_root
    return "", builtin_comfy.default_comfy_root


def _can_auto_prepare_node(node_config: Any) -> bool:
    if settings.engine_backend != "comfyui" or settings.fake_engine:
        return False
    provider = str(getattr(node_config, "provider", None) or (node_config.get("provider") if isinstance(node_config, dict) else "comfyui"))
    url = str(getattr(node_config, "url", None) or (node_config.get("url") if isinstance(node_config, dict) else ""))
    if provider != "comfyui" or not node_url_is_local(url):
        return False
    return bool(local_state.general_settings(include_secret=False)["bind_local_comfyui"])


def _prepare_node_for_job(
    node_config: Any,
    job: dict[str, Any],
    progress_cb: Any,
    cancelled_cb: Any,
) -> None:
    if not _can_auto_prepare_node(node_config):
        return
    node_id = str(getattr(node_config, "id", None) or node_config.get("id"))
    node_name = str(getattr(node_config, "name", None) or node_config.get("name") or node_id)
    node_url = str(getattr(node_config, "url", None) or node_config.get("url") or "")
    node_row = node_registry.get(node_id) or {}
    raw_launch_path = str(node_row.get("launch_path") or "").strip()
    ext_root = _configured_external_comfy_root()
    is_builtin = _is_builtin_comfy_path(raw_launch_path)

    already_online = False
    try:
        probe_node(node_config)
        already_online = True
    except Exception:
        already_online = False

    wf_classes: set[str] | None = None
    snap_graph = (job.get("workflow_snapshot") or {}).get("workflow_json")
    if isinstance(snap_graph, dict):
        wf_classes = {
            str(n.get("class_type"))
            for n in snap_graph.values()
            if isinstance(n, dict) and n.get("class_type")
        }

    nodes_changed = False
    if is_builtin and not (already_online and not local_comfy.status(node_id).get("managed")):
        boot = builtin_comfy.ensure_installed(
            raw_launch_path,
            workflow_classes=wf_classes,
            progress_cb=progress_cb,
            cancelled_cb=cancelled_cb,
        )
        effective_launch_path = str(boot["comfy_root"])
        nodes_changed = bool(boot.get("nodes_changed"))
    else:
        effective_launch_path = raw_launch_path or (str(ext_root) if ext_root is not None else "")

    comfy_root = builtin_comfy.resolve_comfy_root(effective_launch_path)
    hw = detect_hardware(settings.data_dir)
    general = local_state.general_settings(include_secret=False)
    if is_builtin or (comfy_root / "main.py").is_file():
        req_models = model_manager.resolve_for_job(
            job,
            effective_vram_mib=int(hw.get("effective_vram_mib") or 24576),
            eros_tier=str(general.get("eros_model_tier") or "auto"),
        )
        if req_models:
            model_manager.ensure_models(
                comfy_root,
                req_models,
                progress_cb=progress_cb,
                cancelled_cb=cancelled_cb,
            )
            if job.get("id") and store.get(str(job["id"])):
                store.update(str(job["id"]), request=job["request"])

    online = False
    try:
        probe_node(node_config)
        online = True
    except Exception:
        online = False

    if online and nodes_changed and local_comfy.status(node_id).get("managed"):
        try:
            local_comfy.stop(node_id)
            online = False
        except ValueError:
            pass

    if not online:
        progress_cb(13, f"正在启动本地 ComfyUI 服务（{node_name}）…")
        local_comfy.start(
            node_id,
            node_name,
            node_url,
            effective_launch_path,
            command_template=general.get("local_comfy_command"),
            extra_args=hw.get("recommended_comfy_args") if is_builtin else None,
        )
        deadline = time.monotonic() + 90.0
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            if cancelled_cb():
                raise InterruptedError("cancelled while waiting for local ComfyUI")
            rt = local_comfy.status(node_id)
            if rt.get("status") == "failed":
                raise RuntimeError(f"本地 ComfyUI 启动失败：{rt.get('last_error') or '请检查运行日志'}")
            try:
                probe_node(node_config)
                online = True
                break
            except Exception as exc:
                last_err = exc
                time.sleep(1.5)
        if not online:
            raise RuntimeError(f"等待本地 ComfyUI 就绪超时：{last_err or node_url}")
        manager.wake_health_check()


if settings.engine_backend == "comfyui" and not settings.fake_engine:
    manager.can_auto_prepare_node = _can_auto_prepare_node
    manager.node_prepare_hook = _prepare_node_for_job


@app.get("/api/v1/comfy/nodes", dependencies=[Depends(authorize)])
async def list_comfy_nodes():
    statuses = {item["id"]: item for item in manager.nodes_public()}
    bind_local = bool(local_state.general_settings(include_secret=False)["bind_local_comfyui"])
    nodes = []
    for row in node_registry.list(enabled_only=False):
        status_data = statuses.get(row["id"], {})
        is_local = node_url_is_local(str(row.get("url") or ""))
        is_builtin = bool(
            is_local
            and row.get("provider") == "comfyui"
            and _is_builtin_comfy_path(str(row.get("launch_path") or ""))
        )
        item = {
            **row,
            **status_data,
            "local": is_local,
            "builtin": is_builtin,
        }
        if bind_local and is_local and row.get("provider") == "comfyui":
            item["takeover"] = True
            item["local_runtime"] = local_comfy.status(row["id"])
            if is_builtin:
                item["builtin_status"] = builtin_comfy.status(str(row.get("launch_path") or ""))
        nodes.append(item)
    return {
        "data": nodes,
        "health_interval_seconds": node_registry.health_interval(),
        "bind_local_comfyui": bind_local,
    }


def _local_comfy_node(node_id: str) -> dict[str, Any]:
    node = node_registry.get(node_id)
    if not node:
        raise HTTPException(status_code=404, detail="推理节点不存在")
    if not local_state.general_settings(include_secret=False)["bind_local_comfyui"]:
        raise HTTPException(status_code=422, detail="实验性功能「绑定本地 ComfyUI 服务」未开启")
    if node.get("provider") != "comfyui":
        raise HTTPException(status_code=422, detail="仅本机 ComfyUI 节点支持本地启动和关闭")
    if not node_url_is_local(str(node.get("url") or "")):
        raise HTTPException(status_code=422, detail="仅本机环境的 ComfyUI 节点支持接管")
    return node


@app.post("/api/v1/comfy/nodes/{node_id}/local-comfy/start", dependencies=[Depends(authorize)])
async def start_local_comfy_node(node_id: str):
    node = _local_comfy_node(node_id)
    raw_launch_path = str(node.get("launch_path") or "")
    extra_args: list[str] | None = None
    if raw_launch_path == "" and (ext_root := _configured_external_comfy_root()) is not None:
        raw_launch_path = str(ext_root)
    elif _is_builtin_comfy_path(raw_launch_path):
        try:
            boot = await asyncio.to_thread(
                builtin_comfy.ensure_installed,
                raw_launch_path,
                progress_cb=lambda _pct, stg: store.system_log(f"[内置 ComfyUI] {stg}"),
            )
            raw_launch_path = str(boot["comfy_root"])
            extra_args = list((boot.get("hardware") or {}).get("recommended_comfy_args") or [])
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"内置 ComfyUI 环境准备失败：{exc}") from exc
    start_kwargs: dict[str, Any] = {
        "command_template": local_state.general_settings().get("local_comfy_command"),
    }
    if extra_args:
        start_kwargs["extra_args"] = extra_args
    try:
        runtime = await asyncio.to_thread(
            local_comfy.start,
            node_id,
            str(node.get("name") or node_id),
            str(node.get("url") or ""),
            raw_launch_path,
            **start_kwargs,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if runtime.get("status") == "running":
        manager.wake_health_check()
    return {"node_id": node_id, "local_runtime": runtime}


@app.get("/api/v1/builtin-comfy/status", dependencies=[Depends(authorize)])
async def get_builtin_comfy_status(node_id: Annotated[str | None, Query(max_length=120)] = None):
    launch_path, _ = _resolve_target_comfy_root(node_id)
    payload = await asyncio.to_thread(builtin_comfy.status, launch_path)
    payload["eros_model_tier"] = local_state.general_settings(include_secret=False)["eros_model_tier"]
    return payload


@app.post("/api/v1/builtin-comfy/prepare", dependencies=[Depends(authorize)])
async def prepare_builtin_comfy(payload: BuiltinComfyPrepareRequest = BuiltinComfyPrepareRequest()):
    launch_path, _ = _resolve_target_comfy_root(payload.node_id)
    try:
        status_payload = await asyncio.to_thread(
            builtin_comfy.ensure_installed,
            launch_path,
            progress_cb=lambda _pct, stg: store.system_log(f"[内置 ComfyUI] {stg}"),
        )
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"内置 ComfyUI 环境准备失败：{exc}") from exc
    if payload.start_service and payload.node_id:
        await start_local_comfy_node(payload.node_id)
        status_payload["local_runtime"] = local_comfy.status(payload.node_id)
    return status_payload


@app.get("/api/v1/models", dependencies=[Depends(authorize)])
async def list_models(
    node_id: Annotated[str | None, Query(max_length=120)] = None,
    incognito_code: Annotated[str | None, Header(alias="X-H3-Incognito-Code")] = None,
):
    _, comfy_root = _resolve_target_comfy_root(node_id)
    incognito = incognito_code_is_valid(incognito_code)
    items = [
        item
        for item in model_manager.status_all(comfy_root)
        if not item.get("incognito") or incognito
    ]
    return {
        "data": items,
        "comfy_root": str(comfy_root),
        "hardware": detect_hardware(settings.data_dir),
        "eros_model_tier": local_state.general_settings(include_secret=False)["eros_model_tier"],
    }


@app.post("/api/v1/models/{model_id}/download", dependencies=[Depends(authorize)])
async def download_model_endpoint(
    model_id: str,
    node_id: Annotated[str | None, Query(max_length=120)] = None,
    incognito_code: Annotated[str | None, Header(alias="X-H3-Incognito-Code")] = None,
):
    model = model_manager.get(model_id)
    if not model:
        raise HTTPException(status_code=404, detail="未知模型 ID")
    if model.get("incognito") and not incognito_code_is_valid(incognito_code):
        raise HTTPException(status_code=403, detail="私密模型仅在无痕模式中可下载")
    _, comfy_root = _resolve_target_comfy_root(node_id)
    try:
        await asyncio.to_thread(
            model_manager.ensure_models,
            comfy_root,
            [model],
            progress_cb=lambda _pct, stg: store.system_log(f"[模型按需下载] {stg}"),
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    matched = next((m for m in model_manager.status_all(comfy_root) if m["id"] == model_id), None)
    return {"downloaded": True, "model": matched}


@app.delete("/api/v1/models/{model_id}", dependencies=[Depends(authorize)])
async def delete_model_endpoint(
    model_id: str,
    node_id: Annotated[str | None, Query(max_length=120)] = None,
):
    _, comfy_root = _resolve_target_comfy_root(node_id)
    try:
        removed = await asyncio.to_thread(model_manager.delete_model, comfy_root, model_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"id": model_id, "deleted": removed}


@app.post("/api/v1/comfy/nodes/{node_id}/local-comfy/stop", dependencies=[Depends(authorize)])
async def stop_local_comfy_node(node_id: str):
    node = _local_comfy_node(node_id)
    try:
        runtime = await asyncio.to_thread(local_comfy.stop, node_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    manager.wake_health_check()
    return {"node_id": node_id, "local_runtime": runtime}


@app.post("/api/v1/comfy/nodes", status_code=201, dependencies=[Depends(authorize)])
async def create_comfy_node(payload: ComfyNodeCreate):
    if payload.provider == "runninghub" and not local_state.general_settings()["runninghub_enabled"]:
        raise HTTPException(status_code=422, detail="RunningHub 端点工作流已关闭")
    node_id = f"node-{secrets.token_hex(4)}"
    try:
        profile: dict[str, object] = {}
        config = node_registry.build_config(
            node_id,
            payload.name,
            payload.url,
            payload.provider,
            payload.api_key,
            payload.workflow_url,
            payload.max_concurrency,
        )
        if payload.provider == "runninghub":
            profile = await identify_runninghub_node(config)
        node = node_registry.create(
            node_id,
            payload.name,
            payload.url,
            payload.provider,
            payload.api_key,
            payload.workflow_url,
            payload.max_concurrency,
            str(profile.get("workflow_name") or ""),
            profile.get("runninghub_schema")
            if isinstance(profile.get("runninghub_schema"), dict)
            else None,
            payload.launch_path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if profile:
        node_registry.update_runtime(node_id, runninghub_runtime_values(profile))
        node = node_registry.get(node_id) or node
    reload_comfy_nodes()
    return node


@app.patch("/api/v1/comfy/nodes/{node_id}", dependencies=[Depends(authorize)])
async def update_comfy_node(node_id: str, payload: ComfyNodeUpdate):
    existing = node_registry.get(node_id)
    if not existing:
        raise HTTPException(status_code=404, detail="推理节点不存在")
    provider = payload.provider or existing["provider"]
    if provider == "runninghub" and not local_state.general_settings()["runninghub_enabled"]:
        raise HTTPException(status_code=422, detail="RunningHub 端点工作流已关闭")
    workflow_url = (
        payload.workflow_url
        if payload.workflow_url is not None
        else existing["workflow_url"]
    )
    max_concurrency = (
        payload.max_concurrency
        if payload.max_concurrency is not None
        else int(existing["max_concurrency"])
    )
    node_url = payload.url.strip() or existing["url"]
    config_changed = any(
        (
            existing["url"] != node_url.rstrip("/"),
            existing["provider"] != provider,
            existing["workflow_url"] != workflow_url,
            int(existing["max_concurrency"]) != max_concurrency,
            bool((payload.api_key or "").strip()),
        )
    )
    if (config_changed or not payload.enabled) and manager.node_in_use(node_id):
        raise HTTPException(status_code=409, detail="节点正在执行任务或存在定向排队任务")
    try:
        current_config = node_registry.config(node_id)
        effective_api_key = payload.api_key
        if (
            provider == existing["provider"]
            and not (payload.api_key or "").strip()
            and current_config
        ):
            effective_api_key = current_config.api_key
        profile: dict[str, object] = {}
        config = node_registry.build_config(
            node_id,
            payload.name,
            node_url,
            provider,
            effective_api_key or "",
            workflow_url,
            max_concurrency,
        )
        if provider == "runninghub":
            profile = await identify_runninghub_node(config)
        node = node_registry.update(
            node_id,
            payload.name,
            node_url,
            payload.enabled,
            provider,
            payload.api_key,
            workflow_url,
            max_concurrency,
            str(profile.get("workflow_name") or ""),
            profile.get("runninghub_schema")
            if isinstance(profile.get("runninghub_schema"), dict)
            else None,
            payload.launch_path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    runtime_values = runninghub_runtime_values(profile)
    if provider != "runninghub":
        runtime_values = {
            "workflow_name": "",
            "runninghub_schema": None,
            "account_balance_coins": None,
            "account_balance_money": None,
            "account_currency": "",
            "account_current_tasks": None,
            "account_api_type": "",
            "account_error": "",
            "last_call_consumed_coins": None,
            "last_call_consumed_money": None,
            "last_call_cost_at": "",
            "last_call_job_id": "",
        }
    if runtime_values:
        node_registry.update_runtime(node_id, runtime_values)
        node = node_registry.get(node_id) or node
    if (
        existing["url"] != node_url.rstrip("/")
        or existing["provider"] != provider
        or bool((payload.api_key or "").strip())
    ):
        workflow_registry.invalidate_node_sync(node_id)
    reload_comfy_nodes()
    return node


@app.delete("/api/v1/comfy/nodes/{node_id}", dependencies=[Depends(authorize)])
async def delete_comfy_node(node_id: str):
    existing = node_registry.get(node_id)
    if not existing:
        raise HTTPException(status_code=404, detail="推理节点不存在")
    if manager.node_in_use(node_id):
        raise HTTPException(status_code=409, detail="节点正在执行任务或存在定向排队任务")
    runtime = local_comfy.status(node_id)
    if runtime.get("managed") and runtime.get("status") in {"running", "starting", "failed"}:
        try:
            await asyncio.to_thread(local_comfy.stop, node_id)
        except ValueError:
            pass
    local_comfy.forget(node_id)
    workflow_registry.invalidate_node_sync(node_id)
    node_registry.delete(node_id)
    reload_comfy_nodes()
    return {"deleted": True}


@app.patch("/api/v1/comfy/settings", dependencies=[Depends(authorize)])
async def update_comfy_settings(payload: ComfySettingsUpdate):
    seconds = node_registry.set_health_interval(payload.health_interval_seconds)
    reload_comfy_nodes()
    return {"health_interval_seconds": seconds}


def workflow_response(workflow_id: str, *, include_graph: bool = True) -> dict[str, Any] | None:
    workflow = workflow_registry.get(workflow_id)
    if not workflow:
        return None
    sync_rows = workflow_registry.sync_rows(workflow_id)
    nodes = manager.nodes_public()
    workflow["sync"] = sync_rows
    workflow["available_node_ids"] = eligible_node_ids(workflow, nodes, sync_rows)
    if not include_graph:
        workflow.pop("workflow_json", None)
    return workflow


def incognito_code_is_valid(code: str | None) -> bool:
    return bool(settings.incognito_code and code) and secrets.compare_digest(code, settings.incognito_code)


def require_workflow_access(workflow: dict[str, Any], incognito_code: str | None) -> None:
    if workflow.get("incognito_only") and not incognito_code_is_valid(incognito_code):
        raise HTTPException(status_code=404, detail="工作流不存在")


def validate_workflow_targets(node_ids: list[str]) -> list[str]:
    if not isinstance(node_ids, list):
        raise ValueError("目标节点必须为数组")
    normalized = [str(node_id).strip() for node_id in node_ids]
    if not normalized or len(normalized) > 32:
        raise ValueError("至少选择一个 ComfyUI 节点，最多选择 32 个")
    if len(set(normalized)) != len(normalized):
        raise ValueError("ComfyUI 节点不能重复")
    for node_id in normalized:
        config = node_registry.config(node_id)
        public_node = node_registry.get(node_id)
        if not config or not public_node or not public_node.get("enabled") or config.provider != "comfyui":
            raise ValueError(f"目标节点不存在、已停用或不是 ComfyUI 节点：{node_id}")
    return normalized


async def synchronize_workflow(workflow_id: str, node_ids: list[str], *, confirm: bool = False) -> list[dict[str, Any]]:
    async def synchronize_one(node_id: str) -> dict[str, Any]:
        config = node_registry.config(node_id)
        if not config or config.provider != "comfyui":
            return workflow_registry.set_sync(
                workflow_id,
                node_id,
                status="failed",
                error="目标 ComfyUI 节点不存在或已删除",
            )
        return await asyncio.to_thread(
            workflow_registry.synchronize,
            workflow_id,
            config,
            confirm=confirm,
        )
    return list(await asyncio.gather(*(synchronize_one(node_id) for node_id in node_ids)))


def require_workflow_owner(workflow: dict[str, Any], owner_user_id: str) -> None:
    wf_owner = str(workflow.get("owner_user_id") or "").strip()
    if workflow.get("source") == "custom" and wf_owner != "" and wf_owner != owner_user_id:
        raise HTTPException(status_code=404, detail="工作流不存在")


@app.get("/api/v1/workflows", dependencies=[Depends(authorize)])
async def list_workflows(
    incognito_code: Annotated[str | None, Header(alias="X-H3-Incognito-Code")] = None,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    incognito = incognito_code_is_valid(incognito_code)
    data = []
    for workflow in workflow_registry.list(owner_user_id=owner_id):
        if workflow.get("incognito_only") and not incognito:
            continue
        response = workflow_response(workflow["id"], include_graph=False)
        if response:
            data.append(response)
    return {"data": data}


@app.post("/api/v1/workflows", status_code=201, dependencies=[Depends(authorize)])
async def create_workflow(
    payload: WorkflowConfigCreate,
    incognito_code: Annotated[str | None, Header(alias="X-H3-Incognito-Code")] = None,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    if incognito_code and not incognito_code_is_valid(incognito_code):
        raise HTTPException(status_code=403, detail="无痕模式授权已失效")
    incognito_only = incognito_code_is_valid(incognito_code)
    try:
        config = validate_workflow_config(
            name=payload.name,
            workflow_json=payload.workflow_json,
            field_mappings=payload.field_mappings,
            reference_mappings=payload.reference_mappings,
            static_inputs=payload.static_inputs,
            result_node_id=payload.result_node_id,
            media_type=payload.media_type,
            description=payload.description,
        )
        target_node_ids = validate_workflow_targets(payload.target_node_ids)
        created = workflow_registry.create(
            config,
            target_node_ids,
            payload.visible_in_composer,
            incognito_only=incognito_only,
            owner_user_id=owner_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await synchronize_workflow(created["id"], target_node_ids)
    return workflow_response(created["id"])


@app.get("/api/v1/workflows/{workflow_id}", dependencies=[Depends(authorize)])
async def get_workflow(
    workflow_id: str,
    incognito_code: Annotated[str | None, Header(alias="X-H3-Incognito-Code")] = None,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    workflow = workflow_registry.get(workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail="工作流不存在")
    require_workflow_owner(workflow, owner_id)
    require_workflow_access(workflow, incognito_code)
    result = workflow_response(workflow_id)
    if not result:
        raise HTTPException(status_code=404, detail="工作流不存在")
    return result


@app.patch("/api/v1/workflows/{workflow_id}", dependencies=[Depends(authorize)])
async def update_workflow(
    workflow_id: str,
    payload: WorkflowConfigUpdate,
    incognito_code: Annotated[str | None, Header(alias="X-H3-Incognito-Code")] = None,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    existing = workflow_registry.get(workflow_id)
    if not existing:
        raise HTTPException(status_code=404, detail="工作流不存在")
    require_workflow_owner(existing, owner_id)
    require_workflow_access(existing, incognito_code)
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    if existing["source"] == "preset":
        if set(changes) != {"visible_in_composer"}:
            raise HTTPException(status_code=409, detail="内置预设仅允许修改生成区显示状态")
        result = workflow_registry.set_preset_visibility(workflow_id, bool(changes["visible_in_composer"]))
        if not result:
            raise HTTPException(status_code=404, detail="内置预设不存在")
        return workflow_response(workflow_id)

    values = {
        "name": existing["name"],
        "description": existing.get("description", ""),
        "workflow_json": existing["workflow_json"],
        "field_mappings": existing["field_mappings"],
        "reference_mappings": existing["reference_mappings"],
        "static_inputs": existing["static_inputs"],
        "result_node_id": existing["result_node_id"],
        "media_type": existing["media_type"],
    }
    values.update({key: value for key, value in changes.items() if key in values})
    visible = bool(changes.get("visible_in_composer", existing["visible_in_composer"]))
    target_ids_raw = changes.get("target_node_ids", existing["target_node_ids"])
    try:
        config = validate_workflow_config(**values)
        target_node_ids = validate_workflow_targets(target_ids_raw)
        old_target_ids = list(existing["target_node_ids"])
        updated = workflow_registry.update(workflow_id, config, target_node_ids, visible)
        if not updated:
            raise HTTPException(status_code=404, detail="工作流不存在")
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    await synchronize_workflow(workflow_id, target_node_ids)
    cleanup_errors = []
    for node_id in sorted(set(old_target_ids) - set(target_node_ids)):
        config = node_registry.config(node_id)
        if not config:
            cleanup_errors.append({"node_id": node_id, "error": "节点已删除，远端副本未清理"})
            continue
        error = await asyncio.to_thread(workflow_registry.remove_remote_copy, workflow_id, config)
        if error:
            cleanup_errors.append({"node_id": node_id, "error": error})
    result = workflow_response(workflow_id)
    if result is not None:
        result["remote_cleanup_errors"] = cleanup_errors
    return result


@app.delete("/api/v1/workflows/{workflow_id}", dependencies=[Depends(authorize)])
async def delete_workflow(
    workflow_id: str,
    incognito_code: Annotated[str | None, Header(alias="X-H3-Incognito-Code")] = None,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    existing = workflow_registry.get(workflow_id)
    if not existing:
        raise HTTPException(status_code=404, detail="工作流不存在")
    require_workflow_owner(existing, owner_id)
    require_workflow_access(existing, incognito_code)
    if existing["source"] != "custom":
        raise HTTPException(status_code=409, detail="内置预设不能删除")
    cleanup_errors = []
    for node_id in existing["target_node_ids"]:
        config = node_registry.config(node_id)
        if not config:
            cleanup_errors.append({"node_id": node_id, "error": "节点已删除，远端副本未清理"})
            continue
        error = await asyncio.to_thread(workflow_registry.remove_remote_copy, workflow_id, config)
        if error:
            cleanup_errors.append({"node_id": node_id, "error": error})
    try:
        workflow_registry.delete(workflow_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"deleted": True, "remote_cleanup_errors": cleanup_errors}


@app.post("/api/v1/workflows/{workflow_id}/sync", dependencies=[Depends(authorize)])
async def sync_workflow(
    workflow_id: str,
    payload: WorkflowSyncRequest = WorkflowSyncRequest(),
    incognito_code: Annotated[str | None, Header(alias="X-H3-Incognito-Code")] = None,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    workflow = workflow_registry.get(workflow_id)
    if not workflow:
        raise HTTPException(status_code=404, detail="工作流不存在")
    require_workflow_owner(workflow, owner_id)
    require_workflow_access(workflow, incognito_code)
    if workflow["source"] != "custom":
        raise HTTPException(status_code=409, detail="内置预设无需同步")
    selected = payload.node_ids if payload.node_ids is not None else workflow["target_node_ids"]
    if not selected:
        raise HTTPException(status_code=422, detail="工作流没有配置目标 ComfyUI 节点")
    if len(set(selected)) != len(selected):
        raise HTTPException(status_code=422, detail="目标 ComfyUI 节点不能重复")
    if not set(selected).issubset(set(workflow["target_node_ids"])):
        raise HTTPException(status_code=422, detail="只能同步到工作流已配置的目标节点")
    results = await synchronize_workflow(workflow_id, selected, confirm=payload.manual_confirm)
    return {"data": results, "workflow": workflow_response(workflow_id, include_graph=False)}


@app.get("/api/v1/settings/general", dependencies=[Depends(authorize)])
async def get_general_settings():
    result = local_state.general_settings()
    result["health_interval_seconds"] = node_registry.health_interval()
    return result


@app.patch("/api/v1/settings/general", dependencies=[Depends(authorize)])
async def update_general_settings(payload: GeneralSettingsUpdate):
    try:
        result = local_state.update_general_settings(**payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    manager.exclude_runninghub_auto = result["exclude_runninghub_auto"]
    return {**result, "health_interval_seconds": node_registry.health_interval()}


@app.get("/api/v1/settings/ai", dependencies=[Depends(authorize)])
async def get_ai_settings():
    return local_state.ai_config()


@app.patch("/api/v1/settings/ai", dependencies=[Depends(authorize)])
async def update_ai_settings(payload: AISettingsUpdate):
    try:
        return local_state.update_ai_config(
            enabled=payload.enabled,
            base_url=payload.base_url,
            model=payload.model,
            api_key=payload.api_key,
            clear_api_key=payload.clear_api_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/v1/accounts/session", dependencies=[Depends(authorize)])
async def get_account_session(request: Request = None):
    user = resolve_request_user(request)
    all_users = account_store.list_users()
    return {
        "authenticated": bool(user),
        "user": user,
        "account_count": len(all_users),
    }


def _account_session_response(
    user: dict[str, Any], token: str, *, remember: bool, status_code: int = 200
) -> JSONResponse:
    max_age = 30 * 24 * 3600 if remember else 24 * 3600
    response = JSONResponse(
        status_code=status_code,
        content={
            "authenticated": True,
            "user": user,
            "token": token,
        },
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response


@app.post("/api/v1/accounts/register", status_code=201, dependencies=[Depends(authorize)])
async def register_account(payload: AccountAuthRequest, request: Request = None):
    client_kind = "android" if (request and request.headers.get("x-h3-client") == "android") else "web"
    try:
        user, token = account_store.register(
            payload.username,
            payload.password,
            remember=payload.remember,
            client_kind=client_kind,
            device_name=payload.device_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _account_session_response(user, token, remember=payload.remember, status_code=201)


@app.post("/api/v1/accounts/login", dependencies=[Depends(authorize)])
async def login_account(payload: AccountAuthRequest, request: Request = None):
    client_kind = "android" if (request and request.headers.get("x-h3-client") == "android") else "web"
    try:
        user, token = account_store.login(
            payload.username,
            payload.password,
            remember=payload.remember,
            client_kind=client_kind,
            device_name=payload.device_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    return _account_session_response(user, token, remember=payload.remember, status_code=201)


@app.post("/api/v1/accounts/logout", dependencies=[Depends(authorize)])
async def logout_account(request: Request = None):
    account_store.logout(_extract_user_session_token(request))
    response = JSONResponse(content={"authenticated": False, "user": None})
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return response


def peer_bearer_token(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    prefix = "Bearer "
    return authorization[len(prefix) :].strip() if authorization.startswith(prefix) else ""


def authenticate_peer_request(request: Request, allow_disabled: bool = False) -> dict[str, Any]:
    peer = local_state.authenticate_peer(peer_bearer_token(request))
    if not peer:
        raise HTTPException(status_code=401, detail="互联设备授权无效")
    if not allow_disabled and not local_state.sharing_enabled:
        raise HTTPException(status_code=403, detail="本机互联功能未开启")
    return peer


def peer_status_payload() -> dict[str, Any]:
    revision, events = local_state.events_since(0)
    endpoints = discover_network_endpoints(settings.port)
    addresses = endpoints["addresses"]
    return {
        "device_id": local_state.device_id,
        "machine_name": local_state.machine_name,
        "sharing_enabled": local_state.sharing_enabled,
        "pairing_code": local_state.pairing_code(),
        "pairing_expires_in": 30 - int(time.time()) % 30,
        "addresses": addresses,
        "lan_addresses": endpoints["lan_addresses"],
        "tailscale_addresses": endpoints["tailscale_addresses"],
        "magic_dns_url": endpoints["magic_dns_url"],
        "address": addresses[0],
        "peers": local_state.peers(),
        "nearby_peers": discovery_service.nearby_peers(),
        "revision": revision,
        "events": events[-20:],
    }


def _safe_local_data_path(raw_path: str) -> Path | None:
    try:
        path = Path(raw_path).resolve()
        path.relative_to(settings.data_dir.resolve())
        return path
    except (OSError, ValueError):
        return None


def _protected_asset_metadata(peer_device_id: str | None = None) -> list[dict[str, Any]]:
    records = local_state.plain_remote_records("job_snapshot_meta", peer_device_id)
    values: list[dict[str, Any]] = []
    for record in records:
        value = record.get("value")
        if not isinstance(value, dict) or not value.get("job_id"):
            continue
        values.append({**value, "_meta_record_id": record["record_id"]})
    return values


def restore_peer_records(peer_device_id: str, records_key: str = "") -> None:
    for metadata in _protected_asset_metadata(peer_device_id):
        key_id = str(metadata.get("key_id") or "")
        if not key_id:
            continue
        unlocked_key = local_state.unlocked_peer_key(peer_device_id, key_id)
        if not unlocked_key and records_key:
            try:
                if secrets.compare_digest(local_state.records_key_id(records_key), key_id):
                    unlocked_key = records_key
            except ValueError:
                unlocked_key = None
        if not unlocked_key:
            peer = local_state.peer(peer_device_id, include_secrets=True)
            peer_key = str((peer or {}).get("records_key") or "")
            try:
                if peer_key and secrets.compare_digest(local_state.records_key_id(peer_key), key_id):
                    unlocked_key = peer_key
            except ValueError:
                unlocked_key = None
        if not unlocked_key:
            continue

        snapshot_record_id = str(
            metadata.get("snapshot_record_id")
            or f"job-snapshot:{peer_device_id}:{metadata['job_id']}"
        )
        try:
            snapshot = local_state.read_peer_encrypted_record(
                snapshot_record_id,
                peer_device_id,
                unlocked_key,
            )
        except (InvalidTag, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(snapshot, dict) or not snapshot.get("id"):
            continue
        if metadata.get("asset_deleted"):
            retained_files = []
            for item in snapshot.get("_protected_files", []) or []:
                if item.get("kind") in {"result", "sidecar"}:
                    encrypted_path = _safe_local_data_path(str(item.get("encrypted_path") or ""))
                    if encrypted_path:
                        encrypted_path.unlink(missing_ok=True)
                    continue
                retained_files.append(item)
            snapshot["_protected_files"] = retained_files
            snapshot["result_path"] = None
            snapshot["result_url"] = None
            snapshot["asset_deleted"] = True
            snapshot["asset_deleted_at"] = metadata.get("asset_deleted_at") or utc_now()
        if store.get(str(snapshot["id"])):
            for item in snapshot.get("_protected_files", []) or []:
                encrypted_path = _safe_local_data_path(str(item.get("encrypted_path") or ""))
                if encrypted_path:
                    encrypted_path.unlink(missing_ok=True)
            local_state.delete_remote_record(snapshot_record_id)
            local_state.delete_remote_record(str(metadata["_meta_record_id"]))
            continue
        restored = store.restore_protected_job(
            snapshot,
            lambda payload, nonce: local_state.decrypt_peer_bytes(
                payload, nonce, peer_device_id, unlocked_key
            ),
        )
        local_state.delete_remote_record(snapshot_record_id)
        local_state.delete_remote_record(str(metadata["_meta_record_id"]))
        if (
            restored.get("request", {}).get("remote_proxy")
            and restored.get("status") not in TERMINAL_STATES
        ):
            schedule_proxy_poll(str(restored["id"]))


async def protect_peer_state(peer_device_id: str) -> None:
    peer = local_state.peer(peer_device_id, include_secrets=True)
    peer_jobs = store.jobs_for_peer(peer_device_id)
    for job in peer_jobs:
        job_id = str(job.get("id") or "")
        if not job_id or job.get("status") in TERMINAL_STATES:
            continue
        if job.get("request", {}).get("remote_proxy"):
            task = proxy_poll_tasks.get(job_id)
            if task and not task.done():
                task.cancel()
            continue
        manager.cancel(job_id)

    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        pending = [
            job
            for job in store.jobs_for_peer(peer_device_id)
            if job.get("status") not in TERMINAL_STATES
            and not job.get("request", {}).get("remote_proxy")
        ]
        if not pending:
            break
        await asyncio.sleep(0.1)

    pending_ids = {
        str(job.get("id") or "")
        for job in store.jobs_for_peer(peer_device_id)
        if job.get("status") not in TERMINAL_STATES
        and not job.get("request", {}).get("remote_proxy")
    }
    if pending_ids:
        for job_id in sorted(pending_ids):
            store.update(
                job_id,
                status="cancelled",
                stage="互联已断开，任务已取消",
                progress=0,
                cancel_requested=True,
            )

    delete = local_state.remote_disconnect_policy() == "delete"
    records_key = str((peer or {}).get("records_key") or "")
    if delete or not records_key:
        store.protect_peer_jobs(peer_device_id, delete=True)
        local_state.delete_remote_records(peer_device_id)
        return

    key_id = local_state.records_key_id(records_key)
    local_state.encrypt_remote_records(peer_device_id)
    snapshots = store.protect_peer_jobs(
        peer_device_id,
        delete=False,
        encrypt_bytes=lambda payload: local_state.encrypt_peer_bytes(
            payload, peer_device_id, records_key
        ),
    )
    for snapshot in snapshots:
        snapshot_record_id = f"job-snapshot:{peer_device_id}:{snapshot['id']}"
        protected_files = snapshot.get("_protected_files", []) or []
        result_files = [
            dict(item)
            for item in protected_files
            if item.get("kind") in {"result", "sidecar"}
        ]
        result_file = next(
            (item for item in result_files if item.get("kind") == "result"),
            None,
        )
        media_type = str(snapshot.get("request", {}).get("media_type") or "file")
        original_path = str((result_file or {}).get("original_path") or "")
        local_state.put_peer_encrypted_record(
            record_id=snapshot_record_id,
            peer_device_id=peer_device_id,
            record_type="job_snapshot",
            value=snapshot,
            records_key=records_key,
        )
        local_state.put_remote_record(
            record_id=f"job-snapshot-meta:{peer_device_id}:{snapshot['id']}",
            peer_device_id=peer_device_id,
            record_type="job_snapshot_meta",
            value={
                "job_id": str(snapshot["id"]),
                "snapshot_record_id": snapshot_record_id,
                "title": str(snapshot.get("title") or snapshot["id"]),
                "owner_device_id": peer_device_id,
                "owner_name": str((peer or {}).get("name") or peer_device_id),
                "created_at": str(snapshot.get("created_at") or utc_now()),
                "media_type": media_type,
                "file_name": Path(original_path).name if original_path else "",
                "key_id": key_id,
                "result_files": result_files,
                "asset_deleted": bool(snapshot.get("asset_deleted")),
            },
            encrypted=False,
        )


@app.get("/api/v1/peering/status", dependencies=[Depends(authorize)])
async def get_peering_status(since: Annotated[int, Query(ge=0)] = 0):
    revision, events = local_state.events_since(since)
    payload = peer_status_payload()
    payload["revision"] = revision
    payload["events"] = events
    return payload


@app.patch("/api/v1/peering/settings", dependencies=[Depends(authorize)])
async def update_peering_settings(payload: PeeringSettingsUpdate):
    try:
        local_state.update_desktop_settings(
            machine_name=payload.machine_name,
            sharing_enabled=payload.enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return peer_status_payload()


@app.get("/api/v1/peering/discover")
async def discover_peer_endpoint(request: Request):
    client_host = request.client.host if request.client else None
    if client_host and not is_private_or_tailscale_client(client_host):
        raise HTTPException(status_code=403, detail="仅允许局域网或 Tailscale 设备发现")
    token = _extract_peer_client_token(request)
    paired_peer = local_state.authenticate_peer(token) if token else None
    endpoints = await asyncio.to_thread(discover_network_endpoints, settings.port)
    sharing = bool(local_state.sharing_enabled)
    return {
        "service": "minimax-h3-studio",
        "version": APP_VERSION,
        "device_id": local_state.device_id,
        "machine_name": local_state.machine_name,
        "sharing_enabled": sharing,
        "paired": bool(paired_peer) and sharing,
        "paired_device_id": str(paired_peer["device_id"]) if (paired_peer and sharing) else "",
        "addresses": endpoints["addresses"] if sharing else [],
        "lan_addresses": endpoints["lan_addresses"] if sharing else [],
        "tailscale_addresses": endpoints["tailscale_addresses"] if sharing else [],
    }


@app.get("/api/v1/peering/nearby", dependencies=[Depends(authorize)])
async def list_nearby_peers():
    await asyncio.to_thread(discovery_service.probe_now)
    return {"data": discovery_service.nearby_peers()}


@app.post("/api/v1/peering/pair-client")
async def pair_client_device(payload: PeerClientPairRequest, request: Request = None):
    client_ip = (request.client.host if request and request.client else "") or "local"
    if client_ip != "local" and not is_private_or_tailscale_client(client_ip):
        raise HTTPException(status_code=403, detail="仅允许局域网或 Tailscale 设备配对")
    if not local_state.sharing_enabled:
        raise HTTPException(status_code=403, detail="远端设备未开启互联功能")
    if not pairing_limiter.check_allowed(client_ip):
        raise HTTPException(status_code=429, detail="配对尝试过于频繁，请稍后再试")
    if not local_state.verify_pairing_code(payload.code):
        pairing_limiter.record_failure(client_ip)
        raise HTTPException(status_code=401, detail="本机互联密钥已失效")
    if payload.device_id == local_state.device_id:
        raise HTTPException(status_code=422, detail="不能与本机自身进行互联配对")
    if not pairing_limiter.try_consume_code(payload.code):
        raise HTTPException(status_code=401, detail="本机互联密钥已失效")
    pairing_limiter.clear_failures(client_ip)
    access_token = secrets.token_urlsafe(32)
    try:
        local_state.upsert_peer(
            device_id=payload.device_id,
            name=payload.device_name,
            base_url="",
            access_token="",
            inbound_token=access_token,
            peer_kind="client",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    endpoints = await asyncio.to_thread(discover_network_endpoints, settings.port)
    body = {
        "paired": True,
        "device_id": local_state.device_id,
        "machine_name": local_state.machine_name,
        "access_token": access_token,
        "address": endpoints["addresses"][0],
        "addresses": endpoints["addresses"],
        "lan_addresses": endpoints["lan_addresses"],
        "tailscale_addresses": endpoints["tailscale_addresses"],
    }
    response = JSONResponse(content=body)
    response.set_cookie(
        key=PEER_CLIENT_COOKIE_NAME,
        value=access_token,
        max_age=30 * 24 * 3600,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response


def _normalize_optional_urls(candidates: list[Any], exclude: str = "") -> list[str]:
    normalized: list[str] = []
    for raw in candidates:
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            url = normalize_peer_url(raw)
        except ValueError:
            continue
        if url != exclude and url not in normalized:
            normalized.append(url)
    return normalized


@app.post("/api/v1/peering/connect", dependencies=[Depends(authorize)])
async def connect_peer(payload: PeerConnectRequest):
    if not local_state.sharing_enabled:
        raise HTTPException(status_code=403, detail="请先开启本机互联功能")
    try:
        address = await asyncio.to_thread(normalize_peer_url, payload.address)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    local_callback_url = await asyncio.to_thread(routable_local_url_for_peer, address, settings.port)
    local_endpoints = await asyncio.to_thread(discover_network_endpoints, settings.port)
    callback_token = secrets.token_urlsafe(32)
    body = {
        "device_id": local_state.device_id,
        "device_name": local_state.machine_name,
        "address": local_callback_url,
        "addresses": local_endpoints["addresses"],
        "code": payload.code,
        "callback_token": callback_token,
        "records_key": local_state.get_setting("remote_records_key"),
    }
    try:
        timeout = httpx.Timeout(15, connect=5)
        async with httpx.AsyncClient(base_url=address, timeout=timeout, trust_env=False) as client:
            response = await client.post("/api/v1/peering/pair", json=body)
            if response.status_code >= 400:
                try:
                    detail = response.json().get("detail")
                except (ValueError, AttributeError):
                    detail = None
                raise HTTPException(
                    status_code=429 if response.status_code == 429 else 422,
                    detail=detail or "远端设备拒绝了互联请求",
                )
            result = response.json()
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"无法连接远端设备：{exc}") from exc
    remote_device_id = str(result.get("device_id") or "")
    if remote_device_id == local_state.device_id:
        raise HTTPException(status_code=422, detail="不能与本机自身进行互联配对")
    try:
        # Preserve `address` (the URL proven reachable over LAN or Tailscale) as primary base_url!
        remote_alt_urls = await asyncio.to_thread(
            _normalize_optional_urls,
            [*(result.get("addresses") or []), result.get("address")],
            address,
        )
        remote_records_key = str(result["records_key"])
        restore_peer_records(remote_device_id, remote_records_key)
        peer = local_state.upsert_peer(
            device_id=remote_device_id,
            name=str(result.get("machine_name") or "H3 Studio"),
            base_url=address,
            access_token=str(result["access_token"]),
            inbound_token=callback_token,
            records_key=remote_records_key,
            peer_kind="studio",
            alternate_urls=remote_alt_urls,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="远端设备返回的互联信息无效") from exc
    return {"connected": True, "peer": peer, "status": peer_status_payload()}


@app.post("/api/v1/peering/pair")
async def pair_peer(payload: PeerPairRequest, request: Request = None):
    client_ip = (request.client.host if request and request.client else "") or "local"
    if not local_state.sharing_enabled:
        raise HTTPException(status_code=403, detail="远端设备未开启互联功能")
    if not pairing_limiter.check_allowed(client_ip):
        raise HTTPException(status_code=429, detail="配对尝试过于频繁，请稍后再试")
    if not local_state.verify_pairing_code(payload.code):
        pairing_limiter.record_failure(client_ip)
        raise HTTPException(status_code=401, detail="本机互联密钥已失效")
    if payload.device_id == local_state.device_id:
        raise HTTPException(status_code=422, detail="不能与本机自身进行互联配对")
    try:
        address = await asyncio.to_thread(normalize_peer_url, payload.address)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not pairing_limiter.try_consume_code(payload.code):
        raise HTTPException(status_code=401, detail="本机互联密钥已失效")
    pairing_limiter.clear_failures(client_ip)

    parsed_callback = urlparse(address)
    callback_port = parsed_callback.port or (443 if parsed_callback.scheme == "https" else 80)
    candidate_raw = list(payload.addresses or [])
    if is_usable_advertised_ipv4(client_ip):
        observed_url = f"{parsed_callback.scheme}://{client_ip}:{callback_port}"
        # Prefer observed socket IP (e.g. Tailscale 100.x.y.z) if initiator advertised a different subnet IP
        if observed_url != address:
            candidate_raw.insert(0, address)
            address = observed_url

    alt_urls = await asyncio.to_thread(_normalize_optional_urls, candidate_raw, address)
    access_token = secrets.token_urlsafe(32)
    restore_peer_records(payload.device_id, payload.records_key)
    try:
        local_state.upsert_peer(
            device_id=payload.device_id,
            name=payload.device_name,
            base_url=address,
            access_token=payload.callback_token,
            inbound_token=access_token,
            records_key=payload.records_key,
            peer_kind="studio",
            alternate_urls=alt_urls,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    local_endpoints = await asyncio.to_thread(discover_network_endpoints, settings.port)
    reply_address = await asyncio.to_thread(routable_local_url_for_peer, address, settings.port)
    return {
        "device_id": local_state.device_id,
        "machine_name": local_state.machine_name,
        "address": reply_address,
        "addresses": local_endpoints["addresses"],
        "access_token": access_token,
        "records_key": local_state.get_setting("remote_records_key"),
    }


@app.delete("/api/v1/peering/peers/{device_id}", dependencies=[Depends(authorize)])
async def revoke_peer(device_id: str):
    peer = local_state.peer(device_id, include_secrets=True)
    if not peer:
        raise HTTPException(status_code=404, detail="互联设备不存在")
    remote_revoked = False
    if peer.get("peer_kind", "studio") == "studio" and peer.get("base_url"):
        for candidate_url in _peer_candidate_urls(peer):
            try:
                timeout = httpx.Timeout(10, connect=4)
                async with httpx.AsyncClient(base_url=candidate_url, timeout=timeout, trust_env=False) as client:
                    response = await client.post(
                        "/api/v1/peering/revoke",
                        headers={"Authorization": f"Bearer {peer['access_token']}"},
                    )
                    remote_revoked = response.is_success
                    if remote_revoked:
                        break
            except httpx.HTTPError:
                remote_revoked = False
    await protect_peer_state(device_id)
    local_state.delete_peer(device_id)
    return {"revoked": True, "remote_revoked": remote_revoked, "status": peer_status_payload()}


@app.post("/api/v1/peering/revoke")
async def revoke_peer_from_remote(request: Request):
    peer = authenticate_peer_request(request, allow_disabled=True)
    await protect_peer_state(peer["device_id"])
    local_state.delete_peer(peer["device_id"])
    return {"revoked": True}


def public_peer_asset(job: dict[str, Any], owner_name: str, owner_id: str) -> dict[str, Any]:
    job["owner_name"] = owner_name
    job["owner_device_id"] = owner_id
    job["source"] = {"device_id": owner_id, "name": owner_name}
    return job


def public_local_job(item: dict[str, Any]) -> dict[str, Any]:
    item["owner_name"] = local_state.machine_name
    item["owner_device_id"] = local_state.device_id
    item["peer_asset"] = False
    item["source"] = {"device_id": local_state.device_id, "name": local_state.machine_name}
    return item


def normalize_folder_id(folder_id: str | None, owner_user_id: str = "") -> str | None:
    value = str(folder_id or "").strip()
    if not value or value == UNFILED_FOLDER_ID:
        return None
    if not local_state.asset_folder(value, owner_user_id=owner_user_id):
        raise HTTPException(status_code=404, detail="素材文件夹不存在")
    return value


def local_job_is_owned(job: dict[str, Any]) -> bool:
    request_data = job.get("request", {})
    if request_data.get("remote_proxy"):
        return False
    owner_device_id = str(
        job.get("owner_device_id")
        or request_data.get("proxy_source_device_id")
        or local_state.device_id
    )
    return owner_device_id == local_state.device_id


def local_folder_is_owned(folder_id: str, owner_user_id: str = "") -> bool:
    return bool(local_state.asset_folder(folder_id, owner_user_id=owner_user_id))


def job_folder_name(folder_id: str | None) -> str:
    return str((local_state.asset_folder(folder_id or "") or {}).get("name") or "") if folder_id else ""


def prepare_job_output_name(job: dict[str, Any]) -> dict[str, Any]:
    job["folder_name"] = job_folder_name(job.get("folder_id"))
    job["output_stem"] = output_file_stem(job)
    return job


def rename_job_output(job: dict[str, Any], name: str) -> dict[str, Any]:
    clean_name = name.strip()
    if not clean_name:
        raise HTTPException(status_code=422, detail="文件名不能为空")
    safe_stem = re.sub(r"[^\w\-.\u0080-\uffff]+", "_", clean_name, flags=re.UNICODE).strip("._")
    if not safe_stem:
        raise HTTPException(status_code=422, detail="文件名无有效字符")
    old_path = Path(str(job.get("result_path") or ""))
    if not old_path.is_file():
        raise HTTPException(status_code=410, detail="生成产物不存在")
    new_path = old_path.with_name(f"{safe_stem}{old_path.suffix.lower()}")
    preview_path = old_path.with_name(f"{old_path.stem}.preview.jpg")
    new_preview_path = new_path.with_name(f"{new_path.stem}.preview.jpg")
    if new_path != old_path and new_path.exists():
        raise HTTPException(status_code=409, detail="同名文件已存在")
    old_path.rename(new_path)
    sidecar = old_path.with_suffix(".json")
    if sidecar.is_file():
        sidecar.rename(new_path.with_suffix(".json"))
    if preview_path.is_file():
        preview_path.rename(new_preview_path)
    return store.update(
        str(job["id"]),
        title=clean_name,
        output_stem=safe_stem,
        result_path=str(new_path),
        preview_path=str(new_preview_path) if new_preview_path.is_file() else None,
        preview_url=f"/api/v1/generations/{job['id']}/preview" if new_preview_path.is_file() else None,
        event_message="生成文件名已更新",
    )


def folder_filter_value(folder_id: str | None, owner_user_id: str = "") -> str | None:
    value = str(folder_id or "").strip()
    if not value or value == "all":
        return None
    if value == UNFILED_FOLDER_ID:
        return UNFILED_FOLDER_ID
    if value == ROOT_FOLDER_ID:
        return ROOT_FOLDER_ID
    if value == PEER_LIBRARY_FOLDER_ID:
        return PEER_LIBRARY_FOLDER_ID
    return normalize_folder_id(value, owner_user_id=owner_user_id)


def public_remote_job(item: dict[str, Any]) -> dict[str, Any]:
    item.pop("folder_id", None)
    item.pop("result_path", None)
    item.pop("input_paths", None)
    item.pop("preview_path", None)
    item.pop("preview_url", None)
    return item


@app.get("/api/v1/asset-folders", dependencies=[Depends(authorize)])
async def list_asset_folders(request: Request = None):
    owner_id = resolve_owner_user_id(request)
    counts = store.folder_counts(owner_user_id=owner_id)
    folders = [
        {**folder, "count": counts.get(str(folder["id"]), 0)}
        for folder in local_state.asset_folders(owner_user_id=owner_id)
    ]
    return {
        "data": folders,
        "unfiled": {"id": UNFILED_FOLDER_ID, "name": "未分组", "count": counts.get(None, 0)},
        "total": sum(counts.values()),
    }


@app.post("/api/v1/asset-folders", status_code=201, dependencies=[Depends(authorize)])
async def create_asset_folder(payload: AssetFolderCreate, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    try:
        return local_state.create_asset_folder(payload.name, owner_user_id=owner_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.patch("/api/v1/asset-folders/{folder_id}", dependencies=[Depends(authorize)])
async def rename_asset_folder(folder_id: str, payload: AssetFolderUpdate, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    try:
        return local_state.rename_asset_folder(folder_id, payload.name, owner_user_id=owner_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="素材文件夹不存在") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/v1/asset-folders/move", dependencies=[Depends(authorize)])
async def move_asset_folder_items(payload: AssetFolderMove, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    folder_id = normalize_folder_id(payload.folder_id, owner_user_id=owner_id)
    jobs: list[dict[str, Any]] = []
    for job_id in payload.job_ids:
        if job_id.startswith("peer::"):
            raise HTTPException(status_code=403, detail="远端素材保持只读")
        job = store.get(job_id)
        if (
            not job
            or not job_belongs_to_owner(job, owner_id)
            or job.get("request", {}).get("incognito")
            or job.get("request", {}).get("remote_proxy")
        ):
            raise HTTPException(status_code=404, detail="本机素材不存在")
        jobs.append(job)
    for job in jobs:
        store.update(job["id"], folder_id=folder_id, event_message="素材文件夹已更新")
    return {"moved": [job["id"] for job in jobs], "folder_id": folder_id}


@app.delete("/api/v1/asset-folders/{folder_id}", dependencies=[Depends(authorize)])
async def delete_asset_folder(folder_id: str, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    if not local_folder_is_owned(folder_id, owner_user_id=owner_id):
        raise HTTPException(status_code=404, detail="素材文件夹不存在")
    jobs = store.jobs_in_folder(folder_id, owner_user_id=owner_id)
    if any(not local_job_is_owned(job) for job in jobs):
        raise HTTPException(status_code=403, detail="文件夹包含非本机创建的素材，无法删除")
    active = [job["id"] for job in jobs if job.get("status") not in TERMINAL_STATES]
    if active:
        raise HTTPException(
            status_code=409,
            detail="文件夹包含进行中任务，请先取消或等待任务结束",
        )
    for job in jobs:
        await delete_generation(job["id"], request=request)
    # Detach any other account's private jobs that referenced a shared public folder
    for hidden_job in store.jobs_in_folder(folder_id, owner_user_id=None):
        if not job_belongs_to_owner(hidden_job, owner_id):
            store.update(hidden_job["id"], folder_id=None)
    local_state.delete_asset_folder(folder_id, owner_user_id=owner_id)
    return {"id": folder_id, "status": "deleted", "deleted_jobs": [job["id"] for job in jobs]}


def proxy_remote_job_id(job: dict[str, Any]) -> str:
    request_data = job.get("request") or {}
    return str(
        job.get("proxy_remote_job_id")
        or request_data.get("proxy_remote_job_id")
        or ""
    )


def peer_proxy_relationships(peer_device_id: str) -> tuple[dict[str, str], set[str]]:
    local_proxy_jobs: dict[str, str] = {}
    local_execution_ids: set[str] = set()
    for job in store.jobs_for_peer(peer_device_id):
        request_data = job.get("request") or {}
        if request_data.get("remote_proxy") and job.get("proxy_peer_id") == peer_device_id:
            remote_id = proxy_remote_job_id(job)
            if remote_id:
                local_proxy_jobs[remote_id] = str(job.get("id") or "")
        if request_data.get("proxy_source_device_id") == peer_device_id:
            local_execution_ids.add(str(job.get("id") or ""))
    return local_proxy_jobs, local_execution_ids


def peer_job_is_duplicate(
    item: dict[str, Any],
    local_proxy_jobs: dict[str, str],
    local_execution_ids: set[str],
) -> bool:
    remote_id = str(item.get("id") or "")
    if remote_id and remote_id in local_proxy_jobs:
        return True
    request_data = item.get("request") or {}
    return bool(
        (item.get("remote_proxy") or request_data.get("remote_proxy"))
        and proxy_remote_job_id(item) in local_execution_ids
    )


def public_remote_node(node: dict[str, Any], peer: dict[str, Any]) -> dict[str, Any]:
    opaque_node_id = str(node.get("proxy_node_id") or local_state.opaque_node_id(str(node.get("name") or "node")))
    return {
        "id": f"peer::{peer['device_id']}::{opaque_node_id}",
        "name": str(node.get("name") or "远程节点"),
        "healthy": bool(node.get("healthy")),
        "busy": bool(node.get("busy")),
        "capacity": int(node.get("capacity") or 1),
        "running_count": int(node.get("running_count") or 0),
        "queue_depth": int(node.get("queue_depth") or 0),
        "owner_name": peer.get("name") or peer.get("device_id"),
        "owner_device_id": peer.get("device_id"),
        "remote_proxy": True,
        "proxy_node_id": str(node.get("proxy_node_id") or ""),
        "source": {
            "device_id": peer.get("device_id"),
            "name": peer.get("name") or peer.get("device_id"),
        },
    }


def exported_proxy_nodes() -> list[dict[str, Any]]:
    return [
        {
            "name": node.get("name"),
            "healthy": node.get("healthy"),
            "busy": node.get("busy"),
            "capacity": node.get("capacity"),
            "running_count": node.get("running_count"),
            "queue_depth": node.get("queue_depth"),
            "proxy_node_id": local_state.opaque_node_id(
                str(node.get("id") or node.get("name") or "node")
            ),
        }
        for node in manager.nodes_public()
    ]


def parse_remote_node_id(node_id: str) -> tuple[str, str] | None:
    parts = node_id.split("::", 2)
    if len(parts) != 3 or parts[0] != "peer" or not parts[1] or not parts[2]:
        return None
    return parts[1], parts[2]


def resolve_remote_node(peer_device_id: str, opaque_id: str) -> str | None:
    peer = local_state.peer(peer_device_id, include_secrets=True)
    if not peer:
        return None
    for node in manager.nodes_public():
        if local_state.opaque_node_id(str(node.get("id") or node.get("name") or "node")) == opaque_id:
            return str(node.get("id"))
    return None


def _job_shareable_to_peer(job: dict[str, Any], peer_device_id: str = "") -> bool:
    if not job or job.get("request", {}).get("incognito"):
        return False
    if peer_device_id and job.get("request", {}).get("proxy_source_device_id") == peer_device_id:
        return True
    return str(job.get("owner_user_id") or "") == ""


@app.get("/api/v1/peering/export/assets")
async def export_peer_assets(
    request: Request,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
    query: Annotated[str | None, Query(max_length=200)] = None,
):
    authenticate_peer_request(request)
    items, total, revision = store.list_with_revision(
        page, page_size, status="completed", query=query, scope="normal", owner_user_id=""
    )
    items = [public_remote_job(item) for item in items]
    return {"data": items, "page": page, "page_size": page_size, "total": total, "pages": max(1, math.ceil(total / page_size)), "store_revision": revision}


@app.get("/api/v1/peering/export/generations")
async def export_peer_generations(
    request: Request,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    query: Annotated[str | None, Query(max_length=200)] = None,
):
    authenticate_peer_request(request)
    items, total, revision = store.list_with_revision(
        page, page_size, status=status_filter, query=query, scope="normal", owner_user_id=""
    )
    items = [public_remote_job(item) for item in items]
    return {
        "data": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": max(1, math.ceil(total / page_size)),
        "store_revision": revision,
    }


@app.get("/api/v1/peering/export/generations/{job_id}")
async def export_peer_generation(request: Request, job_id: str):
    peer = authenticate_peer_request(request)
    job = store.get(job_id)
    if not job or not _job_shareable_to_peer(job, str(peer["device_id"])):
        raise HTTPException(status_code=404, detail="共享任务不存在")
    local_state.mark_seen(peer["device_id"])
    return public_peer_asset(public_remote_job(store.public(job_id) or {}), local_state.machine_name, local_state.device_id)


@app.get("/api/v1/peering/export/generations/{job_id}/result")
async def export_peer_generation_result(request: Request, job_id: str):
    return await export_peer_asset_result(request, job_id)


@app.get("/api/v1/peering/export/nodes")
async def export_peer_nodes(request: Request):
    authenticate_peer_request(request)
    return {"data": exported_proxy_nodes(), "revision": manager.revision}


@app.get("/api/v1/peering/export/logs")
async def export_peer_logs(request: Request, limit: Annotated[int, Query(ge=1, le=500)] = 100):
    peer = authenticate_peer_request(request)
    logs = store.logs(limit, owner_user_id="")
    for item in logs:
        item["owner_name"] = local_state.machine_name
        item["owner_device_id"] = local_state.device_id
        item["remote"] = False
    local_owner = {"device_id": local_state.device_id, "name": local_state.machine_name}
    queue = []
    for item in manager.queue_snapshot(owner_user_id=""):
        assigned = item.get("assigned_node") or {}
        item["assigned_node"] = {
            "name": str(assigned.get("name") or "推理节点"),
            "healthy": bool(assigned.get("healthy", True)),
            "busy": True,
            "owner_name": local_state.machine_name,
            "owner_device_id": local_state.device_id,
        }
        queue.append(item)
    return {
        "data": logs,
        "queue": queue,
        "nodes": [public_remote_node(node, local_owner) for node in manager.nodes_public()],
        "revision": f"{store.revision}:{manager.revision}",
        "conversation_revision": str(store.revision),
        "source": {"device_id": local_state.device_id, "name": local_state.machine_name},
        "peer_device_id": peer["device_id"],
    }


@app.get("/api/v1/peering/export/events")
async def export_peer_events(
    request: Request,
    since: Annotated[int, Query(ge=0)] = 0,
):
    authenticate_peer_request(request)
    submitted_token = peer_bearer_token(request)
    store_cursor = event_store_cursor(request.headers.get("last-event-id", ""), since)

    async def events() -> AsyncIterator[str]:
        nonlocal store_cursor
        last_revision = ""
        idle_ticks = 0
        yield "retry: 3000\n\n"
        while not await request.is_disconnected():
            if not local_state.sharing_enabled or not local_state.authenticate_peer(submitted_token):
                return
            payload = local_event_snapshot(store_cursor, owner_user_id="")
            payload["nodes"] = exported_proxy_nodes()
            revision = str(payload["revision"])
            if revision != last_revision:
                yield (
                    f"id: {revision}\n"
                    "event: snapshot\n"
                    f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                )
                store_cursor = int(payload["store_revision"])
                last_revision = revision
                idle_ticks = 0
            else:
                idle_ticks += 1
                if idle_ticks >= 15:
                    yield ": keep-alive\n\n"
                    idle_ticks = 0
            await asyncio.sleep(1)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/v1/peering/proxy/generations")
async def proxy_generation_from_peer(request: Request):
    peer = authenticate_peer_request(request)
    proxy_node_id = request.headers.get("x-h3-proxy-node", "").strip()
    if not proxy_node_id:
        raise HTTPException(status_code=422, detail="远程代理节点标识缺失")
    target_node = next(
        (
            str(node.get("id"))
            for node in manager.nodes_public()
            if secrets.compare_digest(
                local_state.opaque_node_id(str(node.get("id") or node.get("name") or "node")),
                proxy_node_id,
            )
        ),
        None,
    )
    if not target_node:
        raise HTTPException(status_code=404, detail="远程代理节点不存在")
    form = await request.form()
    data: dict[str, str] = {}
    files: list[tuple[str, tuple[str, bytes, str]]] = []
    for key, value in form.multi_items():
        if isinstance(value, UploadFile):
            content = await value.read()
            files.append(
                (
                    key,
                    (
                        value.filename or "reference",
                        content,
                        value.content_type or "application/octet-stream",
                    ),
                )
            )
        else:
            data[key] = str(value)
    proxy_records_key = data.pop("proxy_records_key", "")
    if proxy_records_key:
        try:
            local_state.update_peer_records_key(peer["device_id"], proxy_records_key)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    data["comfy_node"] = target_node
    data["proxy_source_device_id"] = peer["device_id"]
    headers: dict[str, str] = {"x-h3-internal-proxy-secret": _INTERNAL_PROXY_SECRET}
    if settings.api_key:
        headers["authorization"] = f"Bearer {settings.api_key}"
    if request.headers.get("x-h3-incognito-code"):
        headers["x-h3-incognito-code"] = request.headers["x-h3-incognito-code"]
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://local", trust_env=False) as client:
        response = await client.post(
            "/api/v1/generations",
            data=data,
            files=files,
            headers=headers,
        )
    return Response(content=response.content, status_code=response.status_code, media_type=response.headers.get("content-type"))


@app.post("/api/v1/peering/proxy/generations/{job_id}/cancel")
async def cancel_proxy_generation_from_peer(request: Request, job_id: str):
    peer = authenticate_peer_request(request)
    job = store.get(job_id)
    if not job or job.get("request", {}).get("incognito"):
        raise HTTPException(status_code=404, detail="共享任务不存在")
    if job.get("request", {}).get("proxy_source_device_id") != peer["device_id"]:
        raise HTTPException(status_code=403, detail="无权操作该共享任务")
    if not manager.cancel(job_id):
        raise HTTPException(status_code=409, detail="任务已结束，无法取消")
    return store.public(job_id, manager.queue_position(job_id))


@app.delete("/api/v1/peering/proxy/generations/{job_id}")
async def delete_proxy_generation_from_peer(request: Request, job_id: str):
    peer = authenticate_peer_request(request)
    job = store.get(job_id)
    if not job or job.get("request", {}).get("incognito"):
        raise HTTPException(status_code=404, detail="共享任务不存在")
    if job.get("request", {}).get("proxy_source_device_id") != peer["device_id"]:
        raise HTTPException(status_code=403, detail="无权删除该共享任务")
    if job.get("status") not in TERMINAL_STATES:
        raise HTTPException(status_code=409, detail="请先取消任务，任务结束后再删除")
    manager.remove(job_id)
    store.delete(job_id)
    return {"id": job_id, "status": "deleted"}


@app.get("/api/v1/peering/export/assets/{job_id}")
async def export_peer_asset(request: Request, job_id: str):
    peer = authenticate_peer_request(request)
    job = store.get(job_id)
    if not job or job.get("status") != "completed" or not _job_shareable_to_peer(job, str(peer["device_id"])):
        raise HTTPException(status_code=404, detail="共享素材不存在")
    local_state.mark_seen(peer["device_id"])
    return public_peer_asset(public_remote_job(store.public(job_id) or {}), local_state.machine_name, local_state.device_id)


def _range_file_response(
    request: Request | None,
    path: Path,
    *,
    media_type: str,
    filename: str,
):
    range_header = (request.headers.get("range") if request else None) or ""
    if not range_header.startswith("bytes="):
        return FileResponse(
            path,
            media_type=media_type,
            filename=filename,
            headers={"Accept-Ranges": "bytes"},
        )
    file_size = path.stat().st_size
    spec = range_header[len("bytes=") :].split(",", 1)[0].strip()
    if "-" not in spec or file_size <= 0:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
    start_s, end_s = spec.split("-", 1)
    try:
        if start_s == "":
            suffix_len = int(end_s)
            if suffix_len <= 0:
                raise ValueError
            start = max(0, file_size - suffix_len)
            end = file_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else file_size - 1
            end = min(end, file_size - 1)
    except ValueError:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
    if start < 0 or start >= file_size or start > end:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})

    length = end - start + 1

    def _iter_slice():
        remaining = length
        with path.open("rb") as handle:
            handle.seek(start)
            while remaining > 0:
                chunk = handle.read(min(262144, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(
        _iter_slice(),
        status_code=206,
        media_type=media_type,
        headers={
            "Accept-Ranges": "bytes",
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(length),
        },
    )


@app.get("/api/v1/peering/export/assets/{job_id}/result")
async def export_peer_asset_result(request: Request, job_id: str):
    peer = authenticate_peer_request(request)
    job = store.get(job_id)
    if not job or job.get("status") != "completed" or not _job_shareable_to_peer(job, str(peer["device_id"])):
        raise HTTPException(status_code=404, detail="共享素材不存在")
    path = Path(job.get("result_path") or "")
    if not path.is_file():
        raise HTTPException(status_code=410, detail="共享产物已不存在")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return _range_file_response(request, path, media_type=media_type, filename=path.name)


@app.get("/api/v1/peering/export/assets/{job_id}/preview")
async def export_peer_asset_preview(request: Request, job_id: str):
    peer = authenticate_peer_request(request)
    job = store.get(job_id)
    if not job or job.get("status") != "completed" or not _job_shareable_to_peer(job, str(peer["device_id"])):
        raise HTTPException(status_code=404, detail="共享素材不存在")
    preview = Path(str(job.get("preview_path") or ""))
    result = Path(str(job.get("result_path") or ""))
    if not preview.is_file() and result.is_file():
        preview = create_video_preview(result) or Path("")
        if preview.is_file():
            store.update(job_id, preview_path=str(preview), preview_url=f"/api/v1/generations/{job_id}/preview")
    if not preview.is_file():
        raise HTTPException(status_code=410, detail="视频封面不存在")
    return FileResponse(
        preview,
        media_type="image/jpeg",
        filename=preview.name,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@app.get("/api/v1/peering/export/assets/{job_id}/references/{index}")
async def export_peer_asset_reference(request: Request, job_id: str, index: int):
    peer = authenticate_peer_request(request)
    job = store.get(job_id)
    if not job or not _job_shareable_to_peer(job, str(peer["device_id"])):
        raise HTTPException(status_code=404, detail="共享素材不存在")
    input_paths = job.get("input_paths", [])
    references = job.get("request", {}).get("references", [])
    if index < 0 or index >= len(input_paths) or index >= len(references):
        raise HTTPException(status_code=404, detail="参考素材不存在")
    path = Path(input_paths[index]).resolve()
    upload_root = (settings.uploads_dir / job_id).resolve()
    try:
        path.relative_to(upload_root)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="参考素材不存在") from exc
    if not path.is_file():
        raise HTTPException(status_code=410, detail="参考素材已不存在")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, filename=path.name)


def decorate_remote_asset(item: dict[str, Any], peer: dict[str, Any]) -> dict[str, Any]:
    source_job_id = str(item.get("id") or "")
    peer_id = str(peer["device_id"])
    item["source_job_id"] = source_job_id
    item["id"] = f"peer::{peer_id}::{source_job_id}"
    item["peer_asset"] = True
    item["owner_name"] = peer.get("name") or peer_id
    item["owner_device_id"] = peer_id
    item["detail_url"] = f"/api/v1/peering/library/{peer_id}/assets/{source_job_id}"
    item["result_url"] = f"/api/v1/peering/library/{peer_id}/assets/{source_job_id}/result"
    if item.get("status") == "completed" and str(item.get("request", {}).get("media_type") or "video") == "video":
        item["preview_url"] = f"/api/v1/peering/library/{peer_id}/assets/{source_job_id}/preview"
    for index, reference in enumerate(item.get("request", {}).get("references", [])):
        reference["url"] = (
            f"/api/v1/peering/library/{peer_id}/assets/{source_job_id}/references/{index}"
        )
    return item


def _peer_candidate_urls(peer: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    primary = str(peer.get("base_url") or "").strip()
    if primary:
        urls.append(primary)
    for alt in peer.get("alternate_urls") or []:
        if isinstance(alt, str) and alt.strip() and alt.strip() not in urls:
            urls.append(alt.strip())
    return urls


async def proxy_peer_response(peer: dict[str, Any], path: str, request: Request | None = None):
    req_headers: dict[str, str] = {"Authorization": f"Bearer {peer['access_token']}"}
    if request is not None:
        for hdr in ("range", "if-range"):
            val = request.headers.get(hdr)
            if val:
                req_headers[hdr] = val

    candidates = _peer_candidate_urls(peer)
    if not candidates:
        raise HTTPException(status_code=502, detail="远端设备地址不可用")

    last_exc: Exception | None = None
    client: httpx.AsyncClient | None = None
    response: httpx.Response | None = None
    for base_url in candidates:
        candidate_client = httpx.AsyncClient(
            base_url=base_url,
            headers=req_headers,
            timeout=httpx.Timeout(60, connect=6),
            trust_env=False,
        )
        try:
            candidate_resp = await candidate_client.send(
                candidate_client.build_request("GET", path), stream=True
            )
            if candidate_resp.status_code >= 400:
                detail = (await candidate_resp.aread()).decode("utf-8", errors="replace")[:500]
                await candidate_resp.aclose()
                await candidate_client.aclose()
                raise HTTPException(status_code=candidate_resp.status_code, detail=detail or "远端素材不可用")
            client = candidate_client
            response = candidate_resp
            break
        except HTTPException:
            raise
        except httpx.HTTPError as exc:
            last_exc = exc
            await candidate_client.aclose()
            continue

    if client is None or response is None:
        raise HTTPException(status_code=502, detail=f"无法读取远端素材：{last_exc}") from last_exc

    async def stream():
        try:
            async for chunk in response.aiter_bytes():
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()

    headers = {}
    for key in (
        "content-disposition",
        "content-length",
        "content-range",
        "accept-ranges",
        "cache-control",
        "etag",
    ):
        if response.headers.get(key):
            headers[key] = response.headers[key]
    return StreamingResponse(
        stream(),
        status_code=response.status_code,
        media_type=response.headers.get("content-type"),
        headers=headers,
    )


@app.get("/api/v1/peering/library", dependencies=[Depends(authorize)])
async def list_shared_library(
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    query: Annotated[str | None, Query(max_length=200)] = None,
    folder_id: Annotated[str | None, Query(max_length=100)] = None,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    resolved_folder_id = folder_filter_value(folder_id, owner_user_id=owner_id)
    local_items: list[dict[str, Any]] = []
    local_total = 0
    local_revision = store.revision
    if resolved_folder_id != PEER_LIBRARY_FOLDER_ID:
        local_folder_id = UNFILED_FOLDER_ID if resolved_folder_id == ROOT_FOLDER_ID else resolved_folder_id
        local_items, local_total, local_revision = store.list_with_revision(
            page,
            page_size,
            status=status_filter,
            query=query,
            scope="normal",
            folder_id=local_folder_id,
            owner_user_id=owner_id,
        )
        for item in local_items:
            public_local_job(item)

    remote_items: list[dict[str, Any]] = []
    remote_total = 0
    remote_pages = 1
    peer_errors: list[dict[str, str]] = []
    if (
        resolved_folder_id in {None, PEER_LIBRARY_FOLDER_ID}
        and local_state.sharing_enabled
        and status_filter in {None, "", "completed"}
    ):
        for peer in local_state.peers(include_secrets=True, studio_only=True):
            try:
                payload = await peer_json(
                    peer,
                    "/api/v1/peering/export/assets",
                    {"page": page, "page_size": page_size, "query": query or ""},
                )
                local_proxy_jobs, local_execution_ids = peer_proxy_relationships(
                    peer["device_id"]
                )
                remote_data = list(payload.get("data", []))
                visible_remote_data = [
                    item
                    for item in remote_data
                    if not peer_job_is_duplicate(
                        item, local_proxy_jobs, local_execution_ids
                    )
                ]
                remote_total += max(
                    0,
                    int(payload.get("total") or 0)
                    - (len(remote_data) - len(visible_remote_data)),
                )
                remote_pages = max(remote_pages, int(payload.get("pages") or 1))
                remote_items.extend(
                    decorate_remote_asset(item, peer) for item in visible_remote_data
                )
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                peer_errors.append({"device_id": peer["device_id"], "name": peer["name"], "error": str(exc)})

    items = sorted(
        [*local_items, *remote_items],
        key=lambda item: item.get("created_at") or "",
        reverse=True,
    )
    return {
        "data": items,
        "page": page,
        "page_size": page_size,
        "total": local_total + remote_total,
        "pages": max(1, math.ceil(local_total / page_size), remote_pages),
        "store_revision": local_revision,
        "peer_errors": peer_errors,
    }


async def peer_json(peer: dict[str, Any], path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    candidates = _peer_candidate_urls(peer)
    if not candidates:
        raise ValueError("远端设备地址不可用")
    timeout = httpx.Timeout(20, connect=5)
    last_exc: Exception | None = None
    for base_url in candidates:
        try:
            async with httpx.AsyncClient(
                base_url=base_url,
                headers={"Authorization": f"Bearer {peer['access_token']}"},
                timeout=timeout,
                trust_env=False,
            ) as client:
                response = await client.get(path, params=params or {})
                response.raise_for_status()
                payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("远端返回数据格式无效")
            return payload
        except httpx.HTTPStatusError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            last_exc = exc
            continue
    if last_exc:
        raise last_exc
    raise ValueError("无法连接远端设备")


def event_store_cursor(last_event_id: str, since: int) -> int:
    try:
        return int(last_event_id.split(":", 1)[0]) if last_event_id else since
    except ValueError:
        return since


def local_event_snapshot(store_cursor: int, *, owner_user_id: str | None = None) -> dict[str, Any]:
    delta = store.changes_since(store_cursor, owner_user_id=owner_user_id)
    for job in delta["jobs"]:
        position = manager.queue_position(job["id"])
        if position is not None and job["status"] == "queued":
            job["queue_position"] = position
    return {
        "revision": f"{delta['revision']}:{manager.revision}",
        "store_revision": delta["revision"],
        "jobs": delta["jobs"],
        "deleted_job_ids": delta["deleted_job_ids"],
        "reset_required": delta["reset_required"],
        "logs": store.logs(100, owner_user_id=owner_user_id),
        "queue": manager.queue_snapshot(owner_user_id=owner_user_id),
        "nodes": manager.nodes_public(),
    }


def decorate_peer_event_snapshot(payload: dict[str, Any], peer: dict[str, Any]) -> dict[str, Any]:
    peer_id = str(peer["device_id"])
    proxy_jobs, local_execution_ids = peer_proxy_relationships(peer_id)
    duplicate_peer_job_ids = {
        str(item.get("id") or "")
        for item in [*payload.get("jobs", []), *payload.get("queue", [])]
        if peer_job_is_duplicate(item, proxy_jobs, local_execution_ids)
    }
    jobs = []
    for item in payload.get("jobs", []):
        if not peer_job_is_duplicate(item, proxy_jobs, local_execution_ids):
            jobs.append(decorate_remote_asset(deepcopy(item), peer))
    queue = []
    for item in payload.get("queue", []):
        if not peer_job_is_duplicate(item, proxy_jobs, local_execution_ids):
            queue.append(decorate_remote_asset(deepcopy(item), peer))
    logs = []
    for item in payload.get("logs", []):
        log = deepcopy(item)
        remote_job_id = str(log.get("job_id") or "")
        if remote_job_id in duplicate_peer_job_ids:
            continue
        if remote_job_id:
            log["job_id"] = proxy_jobs.get(
                remote_job_id, f"peer::{peer_id}::{remote_job_id}"
            )
        log.update(
            owner_name=peer.get("name") or peer_id,
            owner_device_id=peer_id,
            remote=True,
        )
        logs.append(log)
    deleted_job_ids = [
        f"peer::{peer_id}::{job_id}"
        for job_id in payload.get("deleted_job_ids", [])
        if str(job_id) not in proxy_jobs
    ]
    return {
        "peer_device_id": peer_id,
        "peer_name": peer.get("name") or peer_id,
        "revision": str(payload.get("revision") or ""),
        "store_revision": int(payload.get("store_revision") or 0),
        "jobs": jobs,
        "deleted_job_ids": deleted_job_ids,
        "reset_required": bool(payload.get("reset_required")),
        "logs": logs,
        "queue": queue,
        "nodes": [
            public_remote_node(deepcopy(node), peer)
            for node in payload.get("nodes", [])
        ],
    }


async def relay_peer_events(
    peer: dict[str, Any],
    event_queue: asyncio.Queue[tuple[str, dict[str, Any]]],
    stop_event: asyncio.Event,
) -> None:
    last_event_id = ""
    candidates = _peer_candidate_urls(peer)
    url_index = 0
    while not stop_event.is_set():
        if not candidates:
            return
        base_url = candidates[url_index % len(candidates)]
        headers = {"Authorization": f"Bearer {peer['access_token']}"}
        if last_event_id:
            headers["Last-Event-ID"] = last_event_id
        try:
            timeout = httpx.Timeout(connect=5, read=None, write=10, pool=5)
            async with httpx.AsyncClient(
                base_url=base_url,
                headers=headers,
                timeout=timeout,
                trust_env=False,
            ) as client:
                async with client.stream("GET", "/api/v1/peering/export/events") as response:
                    response.raise_for_status()
                    event_type = "message"
                    event_id = ""
                    data_lines: list[str] = []
                    async for line in response.aiter_lines():
                        if stop_event.is_set():
                            return
                        if not line:
                            if event_type == "snapshot" and data_lines:
                                payload = json.loads("\n".join(data_lines))
                                await event_queue.put(
                                    ("peer_snapshot", decorate_peer_event_snapshot(payload, peer))
                                )
                                if event_id:
                                    last_event_id = event_id
                            event_type = "message"
                            event_id = ""
                            data_lines = []
                            continue
                        if line.startswith("event:"):
                            event_type = line[6:].strip()
                        elif line.startswith("id:"):
                            event_id = line[3:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
        except (httpx.HTTPError, json.JSONDecodeError, TypeError, ValueError):
            url_index += 1
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=3)
            except TimeoutError:
                pass


def peer_error(peer: dict[str, Any], exc: Exception) -> dict[str, str]:
    return {
        "device_id": str(peer.get("device_id") or ""),
        "name": str(peer.get("name") or ""),
        "error": str(exc),
    }


@app.get("/api/v1/peering/nodes", dependencies=[Depends(authorize)])
async def list_shared_nodes():
    local_nodes = []
    for item in manager.nodes_public():
        local_nodes.append({
            **item,
            "owner_name": local_state.machine_name,
            "owner_device_id": local_state.device_id,
            "remote_proxy": False,
            "source": {"device_id": local_state.device_id, "name": local_state.machine_name},
        })
    remote_nodes: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    if local_state.sharing_enabled:
        for peer in local_state.peers(include_secrets=True, studio_only=True):
            try:
                payload = await peer_json(peer, "/api/v1/peering/export/nodes")
                remote_nodes.extend(public_remote_node(node, peer) for node in payload.get("data", []))
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                errors.append(peer_error(peer, exc))
    return {"data": [*local_nodes, *remote_nodes], "peer_errors": errors}


@app.get("/api/v1/peering/conversations", dependencies=[Depends(authorize)])
async def list_shared_conversations(
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    query: Annotated[str | None, Query(max_length=200)] = None,
    device_ids: Annotated[str | None, Query(max_length=2000)] = None,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    requested_devices = {value.strip() for value in (device_ids or "").split(",") if value.strip()}
    local_id = local_state.device_id
    include_local = not requested_devices or local_id in requested_devices
    local_items: list[dict[str, Any]] = []
    local_total = 0
    local_revision = store.revision
    if include_local:
        local_items, local_total, local_revision = store.list_with_revision(
            1, 100, status=status_filter, query=query, scope="normal", owner_user_id=owner_id
        )
        for item in local_items:
            public_local_job(item)

    remote_items: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    remote_revisions: list[str] = []
    peers = (
        local_state.peers(include_secrets=True, studio_only=True)
        if local_state.sharing_enabled
        else []
    )
    for peer in peers:
        if requested_devices and peer["device_id"] not in requested_devices:
            continue
        try:
            payload = await peer_json(
                peer,
                "/api/v1/peering/export/generations",
                {"page": 1, "page_size": 100, "status": status_filter or "", "query": query or ""},
            )
            remote_revisions.append(
                f"{peer['device_id']}:{int(payload.get('store_revision') or 0)}"
            )
            local_proxy_jobs, local_execution_ids = peer_proxy_relationships(
                peer["device_id"]
            )
            for item in payload.get("data", []):
                if peer_job_is_duplicate(
                    item, local_proxy_jobs, local_execution_ids
                ):
                    continue
                decorated = decorate_remote_asset(item, peer)
                remote_items.append(decorated)
                local_state.put_remote_record(
                    record_id=f"job:{peer['device_id']}:{item.get('id')}",
                    peer_device_id=peer["device_id"],
                    record_type="job",
                    value=decorated,
                    encrypted=False,
                )
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            errors.append(peer_error(peer, exc))

    all_items = sorted([*local_items, *remote_items], key=lambda item: item.get("created_at") or "", reverse=True)
    total = len(all_items)
    start = (page - 1) * page_size
    return {
        "data": all_items[start : start + page_size],
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": max(1, math.ceil(total / page_size)),
        "store_revision": local_revision,
        "conversation_revision": "|".join([f"{local_id}:{local_revision}", *sorted(remote_revisions)]),
        "peer_errors": errors,
        "devices": [
            {"device_id": local_id, "name": local_state.machine_name, "local": True},
            *[{"device_id": peer["device_id"], "name": peer["name"], "local": False} for peer in peers],
        ],
    }


@app.get("/api/v1/peering/runtime", dependencies=[Depends(authorize)])
async def shared_runtime(
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    local_logs = store.logs(limit, owner_user_id=owner_id)
    for item in local_logs:
        item.update({"owner_name": local_state.machine_name, "owner_device_id": local_state.device_id, "remote": False})
    nodes_payload = await list_shared_nodes()
    logs = list(local_logs)
    errors = list(nodes_payload.get("peer_errors", []))
    conversation_revisions = [f"{local_state.device_id}:{store.revision}"]
    if local_state.sharing_enabled:
        for peer in local_state.peers(include_secrets=True, studio_only=True):
            try:
                payload = await peer_json(peer, "/api/v1/peering/export/logs", {"limit": limit})
                for item in payload.get("data", []):
                    item.update({"owner_name": peer["name"], "owner_device_id": peer["device_id"], "remote": True})
                logs.extend(payload.get("data", []))
                conversation_revisions.append(
                    f"{peer['device_id']}:{int(payload.get('conversation_revision') or payload.get('store_revision') or 0)}"
                )
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                errors.append(peer_error(peer, exc))
    logs.sort(key=lambda item: item.get("timestamp") or "", reverse=True)
    return {
        "logs": logs[:limit],
        "queue": manager.queue_snapshot(owner_user_id=owner_id),
        "nodes": nodes_payload.get("data", []),
        "peer_errors": errors,
        "revision": f"{store.revision}:{manager.revision}",
        "conversation_revision": "|".join(sorted(conversation_revisions)),
    }


def _require_active_peer_for_library(peer_id: str, owner_user_id: str = "") -> dict[str, Any]:
    if not local_state.sharing_enabled:
        raise HTTPException(status_code=403, detail="本机互联功能未开启")
    peer = local_state.peer(peer_id, include_secrets=True)
    if not peer or peer.get("peer_kind", "studio") != "studio":
        raise HTTPException(status_code=404, detail="互联设备不存在")
    return peer


@app.get("/api/v1/peering/library/{peer_id}/assets/{job_id}", dependencies=[Depends(authorize)])
async def get_shared_asset(peer_id: str, job_id: str, request: Request = None):
    peer = _require_active_peer_for_library(peer_id, resolve_owner_user_id(request))
    try:
        payload = await peer_json(peer, f"/api/v1/peering/export/assets/{job_id}")
        return decorate_remote_asset(payload, peer)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=exc.response.status_code, detail="远端素材不存在") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"无法读取远端素材：{exc}") from exc


@app.get("/api/v1/peering/library/{peer_id}/assets/{job_id}/result", dependencies=[Depends(authorize)])
async def get_shared_asset_result(peer_id: str, job_id: str, request: Request = None):
    peer = _require_active_peer_for_library(peer_id, resolve_owner_user_id(request))
    return await proxy_peer_response(peer, f"/api/v1/peering/export/assets/{job_id}/result", request=request)


@app.get("/api/v1/peering/library/{peer_id}/assets/{job_id}/preview", dependencies=[Depends(authorize)])
async def get_shared_asset_preview(peer_id: str, job_id: str, request: Request = None):
    peer = _require_active_peer_for_library(peer_id, resolve_owner_user_id(request))
    return await proxy_peer_response(peer, f"/api/v1/peering/export/assets/{job_id}/preview", request=request)


@app.get("/api/v1/peering/library/{peer_id}/assets/{job_id}/references/{index}", dependencies=[Depends(authorize)])
async def get_shared_asset_reference(peer_id: str, job_id: str, index: int, request: Request = None):
    peer = _require_active_peer_for_library(peer_id, resolve_owner_user_id(request))
    return await proxy_peer_response(peer, f"/api/v1/peering/export/assets/{job_id}/references/{index}", request=request)


@app.post("/api/v1/incognito/authorize", dependencies=[Depends(authorize)])
async def authorize_incognito(payload: IncognitoAuthRequest):
    if not incognito_code_is_valid(payload.code):
        raise HTTPException(status_code=403, detail="授权码不正确")
    return {"authorized": True}


@app.get("/api/v1/generations", dependencies=[Depends(authorize)])
async def list_generations(
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    status_filter: Annotated[
        Literal["queued", "running", "completed", "failed", "cancelled"] | None,
        Query(alias="status"),
    ] = None,
    query: Annotated[str | None, Query(max_length=200)] = None,
    include_incognito: Annotated[bool, Query()] = False,
    scope: Annotated[Literal["normal", "incognito", "all"] | None, Query()] = None,
    folder_id: Annotated[str | None, Query(max_length=100)] = None,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    resolved_folder_id = folder_filter_value(folder_id, owner_user_id=owner_id) if scope != "incognito" else None
    if scope == "incognito" and folder_id:
        raise HTTPException(status_code=422, detail="无痕任务不支持文件夹")
    items, total, snapshot_revision = store.list_with_revision(
        page,
        page_size,
        status_filter,
        query,
        include_incognito=include_incognito,
        scope=scope,
        folder_id=resolved_folder_id,
        owner_user_id=owner_id,
    )
    for item in items:
        position = manager.queue_position(item["id"])
        if position is not None and item["status"] == "queued":
            item["queue_position"] = position
    return {
        "data": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": max(1, math.ceil(total / page_size)),
        "store_revision": snapshot_revision,
    }


def validate_custom_reference_mappings(workflow: dict[str, Any], kinds: list[str]) -> None:
    counts: dict[str, int] = {}
    for kind in kinds:
        counts[kind] = counts.get(kind, 0) + 1
    for kind, count in counts.items():
        limit = REFERENCE_LIMITS.get(kind)
        if limit and count > limit:
            raise HTTPException(
                status_code=422,
                detail=f"{kind} 参考素材最多添加 {limit} 份",
            )
    mappings = {
        (str(item["type"]), int(item["index"])): item
        for item in workflow.get("reference_mappings") or []
    }
    # A slot family accepts any number of files, so extra references are fine.
    slot_kinds = {
        str(item["type"])
        for item in workflow.get("reference_mappings") or []
        if item.get("slot")
    }
    for kind, index in mappings:
        if index <= counts.get(kind, 0):
            continue
        binding = mappings[(kind, index)]
        if not binding.get("required", True):
            continue
        # Slot bindings cover the whole family; one file of that kind is
        # enough even when the binding index is greater than one.
        if binding.get("slot") and counts.get(kind, 0) >= 1:
            continue
        message = (
            f"请添加至少 1 个 {kind} 参考素材"
            if binding.get("slot")
            else f"请上传第 {index} 个 {kind} 参考素材"
        )
        raise HTTPException(status_code=422, detail=message)
    for kind, count in counts.items():
        for index in range(1, count + 1):
            if (kind, index) in mappings or kind in slot_kinds:
                continue
            raise HTTPException(status_code=422, detail=f"工作流没有配置第 {index} 个 {kind} 参考素材映射")


@app.post("/api/v1/generations", status_code=202, dependencies=[Depends(authorize)])
async def create_generation(
    prompt: Annotated[str, Form(description="Generation prompt or primary workflow text input.")] = "",
    reference_manifest: Annotated[
        str, Form(description="Ordered image, video, and audio reference manifest.")
    ] = "[]",
    references: Annotated[
        list[UploadFile], File(description="Reference files in manifest order.")
    ] = [],
    model_variant: Annotated[ModelVariant, Form()] = "fl2va-fp8",
    execution_mode: Annotated[ExecutionMode, Form()] = "native",
    task_type: Annotated[TaskType, Form()] = "generation",
    upscale_category: Annotated[UpscaleCategory, Form()] = "real",
    upscale_scale: Annotated[UpscaleScale, Form()] = 2,
    auto_upscale: Annotated[bool, Form()] = False,
    auto_upscale_category: Annotated[UpscaleCategory, Form()] = "real",
    auto_upscale_scale: Annotated[UpscaleScale, Form()] = 2,
    width: Annotated[int, Form()] = 832,
    height: Annotated[int, Form()] = 480,
    ratio: Annotated[str, Form(max_length=20)] = "16:9",
    megapixels: Annotated[float, Form(gt=0, le=16)] = 0.4,
    duration: Annotated[float, Form()] = 5,
    steps: Annotated[int, Form()] = 10,
    sa_tau: Annotated[float, Form(ge=0, le=4)] = 1.3,
    sa_start_percent: Annotated[float, Form(ge=0, le=1)] = 0.2,
    sa_end_percent: Annotated[float, Form(ge=0, le=1)] = 0.9,
    sa_min_tokens: Annotated[int, Form(ge=0, le=1048576)] = 4096,
    sa_int8_qk: Annotated[bool, Form()] = True,
    sa_int8_pv: Annotated[bool, Form()] = True,
    sa_sink_conditioning: Annotated[Literal["exact_kv", "exact_kv_and_rows", "off"], Form()] = "exact_kv_and_rows",
    sa_morton: Annotated[bool, Form()] = False,
    sa_morton_curve: Annotated[Literal["3d", "2d_frame"], Form()] = "2d_frame",
    sa_dense_blocks: Annotated[str, Form(max_length=256)] = "0",
    sa_stage2_denoise: Annotated[float, Form(ge=0, le=1)] = 0.35,
    seed: Annotated[str | None, Form()] = None,
    lyrics: Annotated[str, Form(max_length=12000)] = "",
    title: Annotated[str | None, Form(max_length=120)] = None,
    workflow_id: Annotated[str | None, Form(max_length=100)] = None,
    comfy_node: Annotated[str, Form(max_length=200)] = "auto",
    runninghub_parameters: Annotated[
        str, Form(description="JSON object keyed by RunningHub schema field keys.")
    ] = "{}",
    folder_id: Annotated[str | None, Form(max_length=100)] = None,
    incognito: Annotated[bool, Form()] = False,
    incognito_code: Annotated[str | None, Header(alias="X-H3-Incognito-Code")] = None,
    proxy_source_device_id: Annotated[str | None, Form()] = None,
    request: Request = None,
):
    current_user = resolve_request_user(request)
    owner_id = str(current_user["id"]) if current_user else ""
    owner_username = str(current_user["username"]) if current_user else ""
    internal_proxy_secret = request.headers.get("x-h3-internal-proxy-secret", "") if request else ""
    if proxy_source_device_id and not secrets.compare_digest(internal_proxy_secret, _INTERNAL_PROXY_SECRET):
        proxy_source_device_id = None
    prompt = prompt.strip()
    selected_workflow = workflow_registry.get(workflow_id) if workflow_id else None
    if workflow_id and not selected_workflow:
        raise HTTPException(status_code=404, detail="工作流不存在")
    if selected_workflow:
        require_workflow_owner(selected_workflow, owner_id)
    if selected_workflow and selected_workflow.get("incognito_only") and (
        not incognito or not incognito_code_is_valid(incognito_code)
    ):
        raise HTTPException(status_code=403, detail="该工作流仅在私密模式中可用")
    is_custom_workflow = bool(selected_workflow and selected_workflow["source"] == "custom")
    workflow_snapshot: dict[str, Any] | None = None
    workflow_node_ids: list[str] | None = None
    if selected_workflow and selected_workflow["source"] == "preset":
        model_variant = selected_workflow["model_variant"]
        execution_mode = selected_workflow["execution_mode"]
        task_type = selected_workflow["task_type"]
        workflow_snapshot = {
            "id": selected_workflow["id"],
            "name": selected_workflow["name"],
            "source": "preset",
            "version": selected_workflow["version"],
            "workflow_json": deepcopy(selected_workflow["workflow_json"]),
            "media_type": selected_workflow["media_type"],
        }
    elif is_custom_workflow:
        if task_type == "upscale":
            raise HTTPException(status_code=422, detail="自定义工作流不能用于超分任务")
        if auto_upscale:
            raise HTTPException(status_code=422, detail="自定义工作流暂不支持自动超分")
        if not selected_workflow["target_node_ids"]:
            raise HTTPException(status_code=422, detail="自定义工作流没有配置目标 ComfyUI 节点")
        sync_ready_ids = {
            item["node_id"]
            for item in workflow_registry.sync_rows(workflow_id or "")
            if item["status"] == "synced"
        }
        configured_node_ids = set(selected_workflow["target_node_ids"])
        workflow_node_ids = sorted(configured_node_ids & sync_ready_ids)
        if comfy_node == "auto":
            healthy_ids = set(
                eligible_node_ids(
                    selected_workflow,
                    manager.nodes_public(),
                    workflow_registry.sync_rows(workflow_id or ""),
                )
            )
            workflow_node_ids = sorted(healthy_ids)
            if not workflow_node_ids:
                raise HTTPException(status_code=422, detail="工作流没有已同步且在线的 ComfyUI 节点")
        elif comfy_node not in workflow_node_ids:
            raise HTTPException(status_code=422, detail="所选节点尚未确认该工作流副本")
        workflow_snapshot = {
            "id": selected_workflow["id"],
            "name": selected_workflow["name"],
            "source": "custom",
            "incognito_only": bool(selected_workflow.get("incognito_only")),
            "version": selected_workflow["version"],
            "workflow_json": deepcopy(selected_workflow["workflow_json"]),
            "field_mappings": deepcopy(selected_workflow["field_mappings"]),
            "reference_mappings": deepcopy(selected_workflow["reference_mappings"]),
            "static_inputs": deepcopy(selected_workflow["static_inputs"]),
            "result_node_id": selected_workflow["result_node_id"],
            "media_type": selected_workflow["media_type"],
        }
        execution_mode = "native"
        model_variant = "fl2va-fp8"
        task_type = "generation"
    elif not selected_workflow:
        selected_workflow = workflow_registry.preset_for(model_variant, execution_mode, task_type, steps=steps)
        if selected_workflow:
            workflow_id = selected_workflow["id"]
            workflow_snapshot = {
                "id": selected_workflow["id"],
                "name": selected_workflow["name"],
                "source": "preset",
                "incognito_only": bool(selected_workflow.get("incognito_only")),
                "version": selected_workflow["version"],
                "workflow_json": deepcopy(selected_workflow["workflow_json"]),
                "media_type": selected_workflow["media_type"],
            }

    normalized_folder_id = normalize_folder_id(folder_id, owner_user_id=owner_id)
    if incognito and normalized_folder_id:
        raise HTTPException(status_code=422, detail="无痕任务不支持文件夹")
    if len(prompt) > 12000:
        raise HTTPException(status_code=422, detail="提示词不能超过 12000 个字符")
    validate_upscale_parameters(task_type, upscale_category, upscale_scale)
    if incognito and not incognito_code_is_valid(incognito_code):
        raise HTTPException(status_code=403, detail="无痕模式授权已失效")
    remote_target = parse_remote_node_id(comfy_node)
    if remote_target:
        if not local_state.sharing_enabled:
            raise HTTPException(status_code=403, detail="本机互联功能未开启")
        if incognito:
            raise HTTPException(status_code=422, detail="无痕模式任务不支持提交到远程互联节点")
        if is_custom_workflow:
            raise HTTPException(status_code=422, detail="自定义 ComfyUI 工作流不能提交到互联代理节点")
        return await submit_proxy_generation(
            prompt=prompt,
            reference_manifest=reference_manifest,
            references=references,
            model_variant=model_variant,
            execution_mode=execution_mode,
            task_type=task_type,
            upscale_category=upscale_category,
            upscale_scale=upscale_scale,
            auto_upscale=auto_upscale,
            auto_upscale_category=auto_upscale_category,
            auto_upscale_scale=auto_upscale_scale,
            width=width,
            height=height,
            ratio=ratio,
            megapixels=megapixels,
            duration=duration,
            steps=steps,
            sa_tau=sa_tau,
            sa_start_percent=sa_start_percent,
            sa_end_percent=sa_end_percent,
            sa_min_tokens=sa_min_tokens,
            sa_int8_qk=sa_int8_qk,
            sa_int8_pv=sa_int8_pv,
            sa_sink_conditioning=sa_sink_conditioning,
            sa_morton=sa_morton,
            sa_morton_curve=sa_morton_curve,
            sa_dense_blocks=sa_dense_blocks,
            sa_stage2_denoise=sa_stage2_denoise,
            seed=seed,
            lyrics=lyrics,
            title=title,
            workflow_id=workflow_id,
            comfy_node=comfy_node,
            runninghub_parameters=runninghub_parameters,
            incognito=incognito,
            incognito_code=incognito_code,
            peer_device_id=remote_target[0],
            proxy_node_id=remote_target[1],
            proxy_source_device_id=proxy_source_device_id,
            folder_id=normalized_folder_id,
            owner_user_id=owner_id,
            owner_username=owner_username,
        )
    if auto_upscale and comfy_node == "auto":
        comfy_candidate = next(
            (
                node["id"]
                for node in manager.nodes_public()
                if node.get("provider") == "comfyui" and node.get("healthy")
            ),
            None,
        )
        if not comfy_candidate:
            raise HTTPException(status_code=422, detail="自动超分没有可用的 ComfyUI 节点")
        comfy_node = comfy_candidate
    if comfy_node == "auto" and not manager.node_ids:
        raise HTTPException(status_code=422, detail="当前没有可用推理节点，请添加推理节点")
    if not manager.accepts_node(comfy_node):
        raise HTTPException(status_code=422, detail="指定的推理节点不存在")
    workflow_profile = manager.workflow_profile(comfy_node)
    if manager.node_provider(comfy_node) == "runninghub" and not workflow_profile:
        raise HTTPException(status_code=422, detail="RunningHub 工作流参数定义不可用")
    is_runninghub = bool(
        workflow_profile and workflow_profile.get("provider") == "runninghub"
    )
    if is_custom_workflow and is_runninghub:
        raise HTTPException(status_code=422, detail="自定义 ComfyUI 工作流需要 ComfyUI 节点")
    if is_custom_workflow and comfy_node != "auto" and comfy_node not in (workflow_node_ids or []):
        raise HTTPException(status_code=422, detail="指定节点尚未同步该自定义工作流")
    if is_runninghub and task_type == "upscale":
        raise HTTPException(status_code=422, detail="超分任务需要使用 ComfyUI 节点")
    if is_runninghub and comfy_node == "auto" and manager.exclude_runninghub_auto:
        raise HTTPException(status_code=422, detail="自动调度已排除 RunningHub 节点，请手动选择 RunningHub 节点")
    validate_auto_upscale_parameters(
        auto_upscale,
        task_type,
        model_variant,
        execution_mode,
        auto_upscale_category,
        auto_upscale_scale,
        "runninghub" if is_runninghub else "comfyui",
    )
    if not is_runninghub and not is_custom_workflow:
        minimum_prompt_length = 0 if task_type == "upscale" else 8
        if len(prompt) < minimum_prompt_length:
            raise HTTPException(
                status_code=422,
                detail=f"提示词至少需要 {minimum_prompt_length} 个字符",
            )
        effective_execution_mode = "upscale" if task_type == "upscale" else execution_mode
        validate_execution_mode(effective_execution_mode, model_variant, incognito)
        validate_generation(width, height, duration, steps, effective_execution_mode)
        if execution_mode == "h3-sa":
            validate_sa_parameters(
                tau=sa_tau,
                start_percent=sa_start_percent,
                end_percent=sa_end_percent,
                min_tokens=sa_min_tokens,
                stage2_denoise=sa_stage2_denoise,
            )
    elif is_custom_workflow:
        field_mappings = workflow_snapshot.get("field_mappings") or {}
        if "prompt" in field_mappings and len(prompt) < 8:
            raise HTTPException(status_code=422, detail="提示词至少需要 8 个字符")
        if "lyrics" in field_mappings and len(lyrics) > 12000:
            raise HTTPException(status_code=422, detail="歌词不能超过 12000 个字符")
        if any(field in field_mappings for field in ("width", "height")) and (width <= 0 or height <= 0):
            raise HTTPException(status_code=422, detail="宽度和高度必须大于 0")
        if {"duration", "num_frames"} & set(field_mappings) and duration <= 0:
            raise HTTPException(status_code=422, detail="时长必须大于 0")
        if "steps" in field_mappings and steps < 1:
            raise HTTPException(status_code=422, detail="步数必须大于 0")

    try:
        seed_raw = (seed or "").strip()
        seed_value = int(seed_raw) if seed_raw else secrets.randbelow(2**31)
        manifest = json.loads(reference_manifest)
        dynamic_parameters = json.loads(runninghub_parameters)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="参数格式不正确") from exc
    if not 0 <= seed_value < 2**31:
        raise HTTPException(status_code=422, detail="随机种子超出范围")
    if not isinstance(manifest, list):
        raise HTTPException(status_code=422, detail="reference_manifest 必须是数组")

    uploads = references
    if len(uploads) != len(manifest):
        raise HTTPException(status_code=422, detail="素材数量与 reference_manifest 不一致")

    if any(not isinstance(item, dict) for item in manifest):
        raise HTTPException(status_code=422, detail="reference_manifest 的每一项必须是对象")
    manifest_kinds = [item.get("type") for item in manifest]
    kinds = [
        "file"
        if is_runninghub and expected_kind == "file"
        else classify_upload(upload, allow_file=is_runninghub)
        for upload, expected_kind in zip(uploads, manifest_kinds, strict=True)
    ]
    if kinds != manifest_kinds:
        raise HTTPException(status_code=422, detail="素材顺序或类型与 reference_manifest 不一致")
    if selected_workflow and selected_workflow["id"] == "preset-upscale-image" and kinds != ["image"]:
        raise HTTPException(status_code=422, detail="图片超分预设需要一张图片")
    if selected_workflow and selected_workflow["id"] == "preset-upscale-video" and kinds != ["video"]:
        raise HTTPException(status_code=422, detail="视频超分预设需要一段视频")
    if is_runninghub:
        if not isinstance(dynamic_parameters, dict):
            raise HTTPException(status_code=422, detail="runninghub_parameters 必须是对象")
        dynamic_parameters, manifest = prepare_runninghub_request(
            workflow_profile or {}, prompt, dynamic_parameters, manifest
        )
    else:
        if is_custom_workflow:
            validate_custom_reference_mappings(workflow_snapshot or {}, kinds)
        else:
            validate_references(
                model_variant,
                kinds,
                "upscale" if task_type == "upscale" else execution_mode,
            )

    job_id = secrets.token_hex(8)
    upload_dir = settings.uploads_dir / job_id
    upload_dir.mkdir(parents=True)
    input_paths = []
    public_manifest = []
    try:
        for index, (upload, kind) in enumerate(zip(uploads, kinds, strict=True), start=1):
            suffix = Path(upload.filename or "").suffix.lower()[:10]
            destination = upload_dir / f"{index:02d}_{kind}{suffix}"
            size = await save_upload(upload, destination)
            item: dict[str, object] = {
                "type": kind,
                "name": upload.filename,
                "size": size,
            }
            field_key = str(manifest[index - 1].get("field_key") or "")
            if field_key:
                item["field_key"] = field_key
            if not is_runninghub and not is_custom_workflow and task_type != "upscale" and model_variant == "fl2va-fp8":
                item["role"] = "first_frame" if index == 1 else "last_frame"
            if kind in {"video", "audio"}:
                media_duration, has_audio = probe_media(
                    destination,
                    None if is_runninghub or is_custom_workflow or task_type == "upscale" else 15.1,
                )
                item["duration"] = round(media_duration, 3)
                if kind == "video":
                    item["has_audio"] = has_audio
                    if task_type == "upscale":
                        item["source_fps"] = round(probe_video_fps(destination), 6)
            input_paths.append(str(destination))
            public_manifest.append(item)
    except Exception:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise

    if not is_runninghub and execution_mode == "digital-human":
        audio_reference = next(item for item in public_manifest if item["type"] == "audio")
        duration = float(audio_reference["duration"])
        validate_generation(width, height, duration, steps, execution_mode)

    created_at = utc_now()
    schema = (
        workflow_profile.get("runninghub_schema")
        if is_runninghub and workflow_profile
        else None
    )
    media_type = (
        output_media_type(schema)
        if isinstance(schema, dict)
        else selected_workflow["media_type"]
        if is_custom_workflow and selected_workflow
        else str(public_manifest[0]["type"])
        if task_type == "upscale"
        else "video"
    )
    workflow_name = str(
        workflow_profile.get("workflow_name") or "RunningHub"
        if is_runninghub and workflow_profile
        else selected_workflow["name"] if selected_workflow else ""
    )
    upscale_title = (
        f"{ {'real': '真人', 'anime': '动画', '3d': '3D'}.get(upscale_category, '超分') } · {upscale_scale}x 超分"
        if task_type == "upscale"
        else ""
    )
    job = {
        "id": job_id,
        "title": (title or (prompt.splitlines()[0] if prompt else workflow_name or upscale_title))[:120],
        "folder_id": normalized_folder_id,
        "owner_user_id": owner_id,
        "owner_username": owner_username,
        "status": "queued",
        "stage": "等待推理节点执行",
        "progress": 0,
        "created_at": created_at,
        "updated_at": created_at,
        "cancel_requested": False,
        **({"workflow_snapshot": workflow_snapshot} if workflow_snapshot else {}),
        "request": {
            "prompt": prompt,
            "lyrics": lyrics.strip() if is_custom_workflow else "",
            **({"workflow_id": workflow_id, "workflow_name": workflow_name} if workflow_id else {}),
            **({"workflow_node_ids": workflow_node_ids} if workflow_node_ids is not None else {}),
            "model_variant": model_variant,
            "execution_mode": execution_mode,
            "task_type": task_type,
            "upscale_category": upscale_category,
            "upscale_scale": upscale_scale,
            "auto_upscale": auto_upscale,
            "auto_upscale_category": auto_upscale_category,
            "auto_upscale_scale": auto_upscale_scale,
            "width": width,
            "height": height,
            "ratio": ratio,
            "megapixels": megapixels,
            "duration": duration,
            "num_frames": align_frames(duration),
            "steps": steps,
            "sa_tau": sa_tau,
            "sa_start_percent": sa_start_percent,
            "sa_end_percent": sa_end_percent,
            "sa_min_tokens": sa_min_tokens,
            "sa_int8_qk": sa_int8_qk,
            "sa_int8_pv": sa_int8_pv,
            "sa_sink_conditioning": sa_sink_conditioning,
            "sa_morton": sa_morton,
            "sa_morton_curve": sa_morton_curve,
            "sa_dense_blocks": sa_dense_blocks,
            "sa_stage2_denoise": sa_stage2_denoise,
            "seed": seed_value,
            "references": public_manifest,
            "media_type": media_type,
            **(
                {
                    "source_fps": public_manifest[0].get("source_fps", 24.0),
                    "has_audio": bool(public_manifest[0].get("has_audio")),
                }
                if task_type == "upscale" and public_manifest[0]["type"] == "video"
                else {}
            ),
            "comfy_node": comfy_node,
            "incognito": incognito,
            **(
                {
                    "proxy_source_device_id": proxy_source_device_id,
                    "remote_proxy_requested": True,
                }
                if proxy_source_device_id
                else {}
            ),
            **(
                {
                    "provider": "runninghub",
                    "runninghub_resource_id": workflow_profile.get("workflow_id"),
                    "runninghub_resource_type": workflow_profile.get(
                        "runninghub_resource_type"
                    ),
                    "runninghub_workflow_name": workflow_name,
                    "runninghub_schema": schema,
                    "runninghub_parameters": dynamic_parameters,
                }
                if is_runninghub and workflow_profile
                else {}
            ),
        },
        "input_paths": input_paths,
    }
    prepare_job_output_name(job)
    store.create(job)
    manager.submit(job_id)
    response = store.public(job_id, manager.queue_position(job_id))
    response["status_url"] = f"/api/v1/generations/{job_id}"
    return response


async def submit_proxy_generation(
    *,
    prompt: str,
    reference_manifest: str,
    references: list[UploadFile],
    model_variant: str,
    execution_mode: str,
    task_type: str,
    upscale_category: str,
    upscale_scale: int,
    auto_upscale: bool,
    auto_upscale_category: str,
    auto_upscale_scale: int,
    width: int,
    height: int,
    ratio: str,
    megapixels: float,
    duration: float,
    steps: int,
    sa_tau: float,
    sa_start_percent: float,
    sa_end_percent: float,
    sa_min_tokens: int,
    sa_int8_qk: bool,
    sa_int8_pv: bool,
    sa_sink_conditioning: str,
    sa_morton: bool,
    sa_morton_curve: str,
    sa_dense_blocks: str,
    sa_stage2_denoise: float,
    seed: str | None,
    lyrics: str,
    title: str | None,
    workflow_id: str | None,
    comfy_node: str,
    runninghub_parameters: str,
    incognito: bool,
    incognito_code: str | None,
    peer_device_id: str,
    proxy_node_id: str,
    proxy_source_device_id: str | None,
    folder_id: str | None,
    owner_user_id: str = "",
    owner_username: str = "",
) -> dict[str, Any]:
    if not local_state.sharing_enabled:
        raise HTTPException(status_code=403, detail="本机互联功能未开启")
    peer = local_state.peer(peer_device_id, include_secrets=True)
    if not peer or peer.get("peer_kind", "studio") != "studio":
        raise HTTPException(status_code=404, detail="互联设备不存在")
    proxy_node_name = ""
    try:
        nodes_payload = await peer_json(peer, "/api/v1/peering/export/nodes")
        proxy_node_name = str(
            next(
                (
                    node.get("name")
                    for node in nodes_payload.get("data", [])
                    if secrets.compare_digest(str(node.get("proxy_node_id") or ""), proxy_node_id)
                ),
                "",
            )
            or ""
        )
    except (httpx.HTTPError, ValueError, TypeError):
        pass
    data = {
        "prompt": prompt,
        "reference_manifest": reference_manifest,
        "model_variant": model_variant,
        "execution_mode": execution_mode,
        "task_type": task_type,
        "upscale_category": upscale_category,
        "upscale_scale": str(upscale_scale),
        "auto_upscale": "true" if auto_upscale else "false",
        "auto_upscale_category": auto_upscale_category,
        "auto_upscale_scale": str(auto_upscale_scale),
        "width": str(width),
        "height": str(height),
        "ratio": ratio,
        "megapixels": str(megapixels),
        "duration": str(duration),
        "steps": str(steps),
        "sa_tau": str(sa_tau),
        "sa_start_percent": str(sa_start_percent),
        "sa_end_percent": str(sa_end_percent),
        "sa_min_tokens": str(sa_min_tokens),
        "sa_int8_qk": "true" if sa_int8_qk else "false",
        "sa_int8_pv": "true" if sa_int8_pv else "false",
        "sa_sink_conditioning": sa_sink_conditioning,
        "sa_morton": "true" if sa_morton else "false",
        "sa_morton_curve": sa_morton_curve,
        "sa_dense_blocks": sa_dense_blocks,
        "sa_stage2_denoise": str(sa_stage2_denoise),
        "seed": seed or "",
        "lyrics": lyrics,
        "title": title or "",
        **({"workflow_id": workflow_id} if workflow_id else {}),
        "comfy_node": "auto",
        "runninghub_parameters": runninghub_parameters,
        "incognito": "true" if incognito else "false",
        "proxy_source_device_id": proxy_source_device_id or "",
        "proxy_records_key": local_state.get_setting("remote_records_key"),
    }
    files: list[tuple[str, tuple[str, bytes, str]]] = []
    raw_uploads: list[tuple[str, bytes, str]] = []
    for upload in references:
        content = await upload.read()
        fname = upload.filename or "reference"
        ctype = upload.content_type or "application/octet-stream"
        raw_uploads.append((fname, content, ctype))
        files.append(("references", (fname, content, ctype)))
    headers = {
        "Authorization": f"Bearer {peer['access_token']}",
        "X-H3-Proxy-Node": proxy_node_id,
    }
    if incognito_code:
        headers["X-H3-Incognito-Code"] = incognito_code
    remote = None
    last_exc: Exception | None = None
    for candidate_url in _peer_candidate_urls(peer):
        try:
            timeout = httpx.Timeout(60, connect=10)
            async with httpx.AsyncClient(base_url=candidate_url, timeout=timeout, trust_env=False) as client:
                response = await client.post(
                    "/api/v1/peering/proxy/generations",
                    data=data,
                    files=files,
                    headers=headers,
                )
                if response.status_code >= 400:
                    detail = response.text[:500]
                    try:
                        detail = str(response.json().get("detail") or detail)
                    except ValueError:
                        pass
                    raise HTTPException(status_code=response.status_code, detail=detail)
                remote = response.json()
                break
        except HTTPException:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            last_exc = exc
            continue
    if remote is None:
        raise HTTPException(status_code=502, detail=f"远程代理提交失败：{last_exc}") from last_exc

    local_id = f"proxy-{secrets.token_hex(8)}"
    local_input_paths: list[str] = []
    if raw_uploads:
        local_upload_dir = settings.uploads_dir / local_id
        local_upload_dir.mkdir(parents=True, exist_ok=True)
        for idx, (fname, content, _ctype) in enumerate(raw_uploads, start=1):
            suffix = Path(fname).suffix.lower()[:10]
            dest = local_upload_dir / f"{idx:02d}_ref{suffix}"
            dest.write_bytes(content)
            local_input_paths.append(str(dest))

    now = utc_now()
    request_data = deepcopy(remote.get("request") or {})
    for idx, ref in enumerate(request_data.get("references") or []):
        if isinstance(ref, dict):
            ref["url"] = f"/api/v1/generations/{local_id}/references/{idx}"
    request_data.update(
        {
            "comfy_node": comfy_node,
            "remote_proxy": True,
            "proxy_peer_id": peer_device_id,
            "proxy_remote_job_id": str(remote.get("id") or ""),
            "proxy_node_id": proxy_node_id,
            "proxy_node_name": str(remote.get("assigned_node", {}).get("name") or proxy_node_name),
        }
    )
    assigned_node = {
        "name": request_data["proxy_node_name"] or "远程代理节点",
        "owner_name": peer.get("name") or peer_device_id,
        "owner_device_id": peer_device_id,
        "remote_proxy": True,
    }
    job = {
        "id": local_id,
        "title": remote.get("title") or title or prompt[:120],
        "folder_id": folder_id,
        "owner_user_id": owner_user_id,
        "owner_username": owner_username,
        "status": remote.get("status") or "queued",
        "stage": "已提交远程代理节点",
        "progress": int(remote.get("progress") or 0),
        "created_at": remote.get("created_at") or now,
        "updated_at": remote.get("updated_at") or now,
        "cancel_requested": False,
        "request": request_data,
        "input_paths": local_input_paths,
        "proxy_peer_id": peer_device_id,
        "proxy_remote_job_id": str(remote.get("id") or ""),
        "proxy_remote_result_url": str(remote.get("result_url") or ""),
        "owner_name": peer.get("name") or peer_device_id,
        "owner_device_id": peer_device_id,
        "assigned_node": assigned_node,
    }
    prepare_job_output_name(job)
    store.create(job)
    schedule_proxy_poll(local_id)
    result = store.public(local_id)
    result["owner_name"] = peer.get("name") or peer_device_id
    result["owner_device_id"] = peer_device_id
    result["remote_proxy"] = True
    result["result_url"] = f"/api/v1/generations/{local_id}/result"
    return result


async def sync_proxy_generation(job_id: str) -> dict[str, Any] | None:
    local_job = store.get(job_id)
    if not local_job or not local_job.get("request", {}).get("remote_proxy"):
        return local_job
    peer = local_state.peer(str(local_job.get("proxy_peer_id") or ""), include_secrets=True)
    remote_id = str(local_job.get("proxy_remote_job_id") or "")
    if not peer or not remote_id:
        return local_job
    remote = await peer_json(peer, f"/api/v1/peering/export/generations/{remote_id}")
    changes: dict[str, Any] = {
        "status": remote.get("status", local_job.get("status")),
        "stage": remote.get("stage", local_job.get("stage")),
        "progress": remote.get("progress", local_job.get("progress", 0)),
        "assigned_node": {
            "name": local_job.get("request", {}).get("proxy_node_name") or "远程代理节点",
            "owner_name": peer.get("name") or local_job.get("proxy_peer_id"),
            "owner_device_id": local_job.get("proxy_peer_id"),
            "remote_proxy": True,
        },
    }
    for key in ("started_at", "completed_at", "error"):
        if remote.get(key) is not None:
            changes[key] = remote[key]
    if remote.get("status") == "completed":
        changes["proxy_remote_result_url"] = remote.get("result_url") or local_job.get("proxy_remote_result_url")
        changes["result_url"] = f"/api/v1/generations/{job_id}/result"
    return store.update(job_id, **changes)


async def poll_proxy_generation(job_id: str) -> None:
    try:
        while True:
            job = store.get(job_id)
            if not job or job.get("status") in TERMINAL_STATES:
                return
            try:
                synced = await sync_proxy_generation(job_id)
                if not synced or synced.get("status") in TERMINAL_STATES:
                    return
            except (httpx.HTTPError, ValueError, TypeError, KeyError):
                pass
            await asyncio.sleep(max(2.0, settings.comfy_poll_seconds))
    finally:
        proxy_poll_tasks.pop(job_id, None)


def schedule_proxy_poll(job_id: str) -> None:
    existing = proxy_poll_tasks.get(job_id)
    if existing and not existing.done():
        return
    proxy_poll_tasks[job_id] = asyncio.create_task(poll_proxy_generation(job_id))


@app.get("/api/v1/generations/{job_id}", dependencies=[Depends(authorize)])
async def get_generation(job_id: str, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    local_job = store.get(job_id)
    if not local_job or not job_belongs_to_owner(local_job, owner_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    if local_job.get("request", {}).get("remote_proxy"):
        try:
            await sync_proxy_generation(job_id)
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            pass
    job = store.public(job_id, manager.queue_position(job_id))
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


@app.patch("/api/v1/generations/{job_id}", dependencies=[Depends(authorize)])
async def update_generation(
    job_id: str,
    patch: GenerationPatch,
    incognito_code: Annotated[str | None, Header(alias="X-H3-Incognito-Code")] = None,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    job = store.get(job_id)
    if not job or not job_belongs_to_owner(job, owner_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    values = patch.model_dump(exclude_none=True)
    if not values:
        return store.public(job_id, manager.queue_position(job_id))
    if job["status"] != "queued" and set(values) != {"title"}:
        raise HTTPException(status_code=409, detail="只有排队中的任务可以修改生成参数")

    title = values.pop("title", None)
    request_data = dict(job["request"])
    request_data.update(values)
    workflow_snapshot = job.get("workflow_snapshot") or {}
    is_custom_workflow = workflow_snapshot.get("source") == "custom"
    request_data.setdefault("model_variant", "fl2va-fp8")
    request_data.setdefault("execution_mode", "native")
    request_data.setdefault("comfy_node", "auto")
    if not manager.accepts_node(request_data["comfy_node"]):
        raise HTTPException(status_code=422, detail="指定的推理节点不存在")
    workflow_profile = manager.workflow_profile(request_data["comfy_node"])
    if (
        manager.node_provider(request_data["comfy_node"]) == "runninghub"
        and not workflow_profile
    ):
        raise HTTPException(status_code=422, detail="RunningHub 工作流参数定义不可用")
    is_runninghub = bool(
        workflow_profile and workflow_profile.get("provider") == "runninghub"
    )
    if is_custom_workflow and is_runninghub:
        raise HTTPException(status_code=422, detail="自定义 ComfyUI 工作流需要 ComfyUI 节点")
    if is_custom_workflow and request_data["comfy_node"] != "auto" and request_data["comfy_node"] not in request_data.get("workflow_node_ids", []):
        raise HTTPException(status_code=422, detail="指定节点未包含在原工作流快照的目标节点中")
    if request_data.get("provider") == "runninghub" and not is_runninghub:
        raise HTTPException(status_code=422, detail="请选择与原任务工作流匹配的 RunningHub 节点")
    if is_runninghub and workflow_profile:
        references = request_data.get("references", [])
        manifest = [
            {
                "type": item.get("type"),
                "field_key": item.get("field_key", ""),
            }
            for item in references
        ]
        parameters, assigned_manifest = prepare_runninghub_request(
            workflow_profile,
            str(request_data.get("prompt") or "").strip(),
            request_data.get("runninghub_parameters"),
            manifest,
        )
        for reference, assigned in zip(references, assigned_manifest, strict=True):
            reference["field_key"] = assigned["field_key"]
        schema = workflow_profile["runninghub_schema"]
        request_data.update(
            provider="runninghub",
            runninghub_resource_id=workflow_profile["workflow_id"],
            runninghub_resource_type=workflow_profile["runninghub_resource_type"],
            runninghub_workflow_name=workflow_profile["workflow_name"],
            runninghub_schema=schema,
            runninghub_parameters=parameters,
            media_type=output_media_type(schema),
        )
    elif is_custom_workflow:
        references = request_data.get("references", [])
        validate_custom_reference_mappings(workflow_snapshot, [item.get("type") for item in references])
        field_mappings = workflow_snapshot.get("field_mappings") or {}
        if "prompt" in field_mappings and len(str(request_data.get("prompt") or "").strip()) < 8:
            raise HTTPException(status_code=422, detail="提示词至少需要 8 个字符")
        if {"duration", "num_frames"} & set(field_mappings):
            request_data["num_frames"] = align_frames(float(request_data.get("duration") or 5))
    else:
        request_data.pop("provider", None)
        task_type = request_data.get("task_type", "generation")
        validate_upscale_parameters(
            task_type,
            str(request_data.get("upscale_category") or "real"),
            int(request_data.get("upscale_scale") or 2),
        )
        validate_auto_upscale_parameters(
            bool(request_data.get("auto_upscale")),
            task_type,
            str(request_data.get("model_variant") or "fl2va-fp8"),
            str(request_data.get("execution_mode") or "native"),
            str(request_data.get("auto_upscale_category") or "real"),
            int(request_data.get("auto_upscale_scale") or 2),
            "comfyui",
        )
        minimum_prompt_length = 0 if task_type == "upscale" else 8
        if len(request_data.get("prompt", "").strip()) < minimum_prompt_length:
            raise HTTPException(
                status_code=422,
                detail=f"提示词至少需要 {minimum_prompt_length} 个字符",
            )
        effective_execution_mode = "upscale" if task_type == "upscale" else request_data["execution_mode"]
        validate_execution_mode(
            effective_execution_mode,
            request_data["model_variant"],
            bool(request_data.get("incognito")),
        )
        if request_data["execution_mode"] == "h3-nsfw" and not secrets.compare_digest(
            incognito_code or "",
            settings.incognito_code,
        ):
            raise HTTPException(status_code=403, detail="无痕模式授权已失效")
        validate_references(
            request_data["model_variant"],
            [item["type"] for item in request_data.get("references", [])],
            effective_execution_mode,
        )
        if request_data["execution_mode"] == "digital-human":
            audio_reference = next(
                item for item in request_data["references"] if item["type"] == "audio"
            )
            request_data["duration"] = float(audio_reference["duration"])
        validate_generation(
            request_data["width"],
            request_data["height"],
            request_data["duration"],
            request_data["steps"],
            effective_execution_mode,
        )
        if request_data["execution_mode"] == "h3-sa":
            validate_sa_parameters(
                tau=float(request_data.get("sa_tau", 1.3)),
                start_percent=float(request_data.get("sa_start_percent", 0.2)),
                end_percent=float(request_data.get("sa_end_percent", 0.9)),
                min_tokens=int(request_data.get("sa_min_tokens", 4096)),
                stage2_denoise=float(request_data.get("sa_stage2_denoise", 0.35)),
            )
        request_data["media_type"] = (
            request_data["references"][0]["type"]
            if task_type == "upscale" and request_data.get("references")
            else "video"
        )
        request_data["num_frames"] = align_frames(request_data["duration"])
    changes: dict[str, object] = {"request": request_data, "event_message": "任务参数已修改"}
    if title is not None:
        changes["title"] = title.strip() or job.get("title", "")
    store.update(job_id, **changes)
    return store.public(job_id, manager.queue_position(job_id))


@app.post("/api/v1/generations/{job_id}/cancel", status_code=202, dependencies=[Depends(authorize)])
async def cancel_generation(job_id: str, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    job = store.get(job_id)
    if not job or not job_belongs_to_owner(job, owner_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    if job.get("request", {}).get("remote_proxy"):
        peer = local_state.peer(str(job.get("proxy_peer_id") or ""), include_secrets=True)
        remote_id = str(job.get("proxy_remote_job_id") or "")
        if not peer or not remote_id:
            raise HTTPException(status_code=410, detail="远程代理记录已不存在")
        remote = None
        last_exc: Exception | None = None
        for candidate_url in _peer_candidate_urls(peer):
            try:
                timeout = httpx.Timeout(15, connect=5)
                async with httpx.AsyncClient(
                    base_url=candidate_url,
                    headers={"Authorization": f"Bearer {peer['access_token']}"},
                    timeout=timeout,
                    trust_env=False,
                ) as client:
                    response = await client.post(f"/api/v1/peering/proxy/generations/{remote_id}/cancel")
                    if response.status_code >= 400:
                        raise HTTPException(status_code=response.status_code, detail="远程任务无法取消")
                    remote = response.json()
                    break
            except HTTPException:
                raise
            except (httpx.HTTPError, ValueError) as exc:
                last_exc = exc
                continue
        if remote is None:
            raise HTTPException(status_code=502, detail=f"远程任务取消失败：{last_exc}") from last_exc
        store.update(
            job_id,
            status=remote.get("status", "cancelled"),
            stage=remote.get("stage", "正在取消"),
            progress=remote.get("progress", 0),
            cancel_requested=True,
        )
        schedule_proxy_poll(job_id)
        return store.public(job_id)
    if not manager.cancel(job_id):
        raise HTTPException(status_code=409, detail="任务已结束，无法取消")
    return store.public(job_id, manager.queue_position(job_id))


@app.post(
    "/api/v1/generations/{job_id}/regenerate",
    status_code=202,
    dependencies=[Depends(authorize)],
)
async def regenerate_generation(
    job_id: str,
    payload: RegenerateRequest,
    incognito_code: Annotated[str | None, Header(alias="X-H3-Incognito-Code")] = None,
    request: Request = None,
):
    current_user = resolve_request_user(request)
    owner_id = str(current_user["id"]) if current_user else ""
    owner_username = str(current_user["username"]) if current_user else ""
    source_job = store.get(job_id)
    if not source_job or not job_belongs_to_owner(source_job, owner_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    if source_job["status"] not in TERMINAL_STATES:
        raise HTTPException(status_code=409, detail="任务结束后才能重新生成")
    folder_id = normalize_folder_id(payload.folder_id, owner_user_id=owner_id)

    request_data = deepcopy(source_job.get("request", {}))
    workflow_snapshot = deepcopy(source_job.get("workflow_snapshot") or {})
    is_custom_workflow = workflow_snapshot.get("source") == "custom"
    model_variant = request_data.get("model_variant", "fl2va-fp8")
    execution_mode = request_data.get("execution_mode", "native")
    comfy_node = request_data.get("comfy_node", "auto")
    incognito = bool(request_data.get("incognito"))
    private_workflow = bool(
        workflow_snapshot.get("incognito_only")
        or request_data.get("workflow_id") in {"preset-ref2va-nsfw", "preset-fl2va-nsfw"}
        or execution_mode == "h3-nsfw"
    )
    if private_workflow and not incognito:
        raise HTTPException(status_code=403, detail="该工作流仅能在私密模式中重新生成")
    if incognito and not incognito_code_is_valid(incognito_code):
        raise HTTPException(status_code=403, detail="无痕模式授权已失效")
    if incognito and folder_id:
        raise HTTPException(status_code=422, detail="无痕任务不支持文件夹")
    if not manager.accepts_node(comfy_node):
        raise HTTPException(status_code=422, detail="原任务指定的推理节点不存在")
    workflow_profile = manager.workflow_profile(comfy_node)
    references = request_data.get("references", [])
    if request_data.get("provider") == "runninghub":
        if not workflow_profile or workflow_profile.get("provider") != "runninghub":
            raise HTTPException(status_code=422, detail="原任务的 RunningHub 工作流当前不可用")
        if str(workflow_profile.get("workflow_id") or "") != str(
            request_data.get("runninghub_resource_id") or ""
        ):
            raise HTTPException(status_code=422, detail="原任务绑定的 RunningHub 工作流已变更")
        manifest = [
            {
                "type": item.get("type"),
                "field_key": item.get("field_key", ""),
            }
            for item in references
        ]
        parameters, assigned_manifest = prepare_runninghub_request(
            workflow_profile,
            str(request_data.get("prompt") or "").strip(),
            request_data.get("runninghub_parameters"),
            manifest,
        )
        for reference, assigned in zip(references, assigned_manifest, strict=True):
            reference["field_key"] = assigned["field_key"]
        schema = workflow_profile["runninghub_schema"]
        request_data.update(
            runninghub_resource_type=workflow_profile["runninghub_resource_type"],
            runninghub_workflow_name=workflow_profile["workflow_name"],
            runninghub_schema=schema,
            runninghub_parameters=parameters,
            media_type=output_media_type(schema),
        )
    elif is_custom_workflow:
        if manager.node_provider(comfy_node) == "runninghub":
            raise HTTPException(status_code=422, detail="原任务指定节点的类型已变更")
        if comfy_node != "auto" and comfy_node not in request_data.get("workflow_node_ids", []):
            raise HTTPException(status_code=422, detail="原任务目标节点不在工作流快照中")
        validate_custom_reference_mappings(
            workflow_snapshot,
            [str(item.get("type") or "") for item in references],
        )
    else:
        if manager.node_provider(comfy_node) == "runninghub":
            raise HTTPException(status_code=422, detail="原任务指定节点的类型已变更")
        validate_upscale_parameters(
            str(request_data.get("task_type") or "generation"),
            str(request_data.get("upscale_category") or "real"),
            int(request_data.get("upscale_scale") or 2),
        )
        validate_auto_upscale_parameters(
            bool(request_data.get("auto_upscale")),
            str(request_data.get("task_type") or "generation"),
            model_variant,
            execution_mode,
            str(request_data.get("auto_upscale_category") or "real"),
            int(request_data.get("auto_upscale_scale") or 2),
            "comfyui",
        )
        effective_execution_mode = "upscale" if request_data.get("task_type") == "upscale" else execution_mode
        validate_execution_mode(effective_execution_mode, model_variant, incognito)
        validate_generation(
            request_data.get("width", 832),
            request_data.get("height", 480),
            request_data.get("duration", 5),
            request_data.get("steps", 10),
            effective_execution_mode,
        )
        if execution_mode == "h3-sa":
            validate_sa_parameters(
                tau=float(request_data.get("sa_tau", 1.3)),
                start_percent=float(request_data.get("sa_start_percent", 0.2)),
                end_percent=float(request_data.get("sa_end_percent", 0.9)),
                min_tokens=int(request_data.get("sa_min_tokens", 4096)),
                stage2_denoise=float(request_data.get("sa_stage2_denoise", 0.35)),
            )
        validate_references(
            model_variant,
            [item.get("type") for item in references],
            effective_execution_mode,
        )
        request_data["media_type"] = (
            references[0].get("type")
            if request_data.get("task_type") == "upscale" and references
            else "video"
        )

    source_paths = source_job.get("input_paths", [])
    if len(source_paths) != len(references):
        raise HTTPException(status_code=410, detail="原任务参考文件不完整")
    new_job_id = secrets.token_hex(8)
    upload_dir = settings.uploads_dir / new_job_id
    cloned_paths: list[str] = []
    try:
        if source_paths:
            upload_dir.mkdir(parents=True)
        source_root = (settings.uploads_dir / job_id).resolve()
        for source_path in source_paths:
            source = Path(source_path).resolve()
            try:
                source.relative_to(source_root)
            except ValueError as exc:
                raise HTTPException(status_code=410, detail="原任务参考文件路径无效") from exc
            if not source.is_file():
                raise HTTPException(status_code=410, detail="原任务参考文件已不存在")
            destination = upload_dir / source.name
            shutil.copy2(source, destination)
            cloned_paths.append(str(destination))
    except Exception:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise

    for reference in references:
        reference.pop("url", None)
    if request_data.get("provider") != "runninghub":
        request_data["num_frames"] = align_frames(request_data.get("duration", 5))
    created_at = utc_now()
    regenerated_job = {
        "id": new_job_id,
        "title": source_job.get("title") or request_data.get("prompt", "")[:120],
        "folder_id": folder_id,
        "owner_user_id": owner_id,
        "owner_username": owner_username,
        "status": "queued",
        "stage": "等待推理节点执行",
        "progress": 0,
        "created_at": created_at,
        "updated_at": created_at,
        "cancel_requested": False,
        **({"workflow_snapshot": workflow_snapshot} if workflow_snapshot else {}),
        "request": request_data,
        "input_paths": cloned_paths,
    }
    prepare_job_output_name(regenerated_job)
    store.create(regenerated_job)
    manager.submit(new_job_id)
    response = store.public(new_job_id, manager.queue_position(new_job_id))
    response["status_url"] = f"/api/v1/generations/{new_job_id}"
    return response


@app.delete("/api/v1/generations/{job_id}", dependencies=[Depends(authorize)])
async def delete_generation(job_id: str, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    job = store.get(job_id)
    if not job or not job_belongs_to_owner(job, owner_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    if job["status"] not in TERMINAL_STATES:
        raise HTTPException(status_code=409, detail="请先取消任务，任务结束后再删除")
    if job.get("request", {}).get("remote_proxy"):
        peer = local_state.peer(str(job.get("proxy_peer_id") or ""), include_secrets=True)
        remote_id = proxy_remote_job_id(job)
        if not peer or not remote_id:
            raise HTTPException(status_code=410, detail="远程代理记录已不存在")
        last_exc: Exception | None = None
        deleted_remotely = False
        for candidate_url in _peer_candidate_urls(peer):
            try:
                timeout = httpx.Timeout(15, connect=5)
                async with httpx.AsyncClient(
                    base_url=candidate_url,
                    headers={"Authorization": f"Bearer {peer['access_token']}"},
                    timeout=timeout,
                    trust_env=False,
                ) as client:
                    response = await client.delete(
                        f"/api/v1/peering/proxy/generations/{remote_id}"
                    )
                if response.status_code not in {200, 404}:
                    detail = response.text[:500]
                    try:
                        detail = str(response.json().get("detail") or detail)
                    except ValueError:
                        pass
                    raise HTTPException(status_code=response.status_code, detail=detail)
                deleted_remotely = True
                break
            except HTTPException:
                raise
            except httpx.HTTPError as exc:
                last_exc = exc
                continue
        if not deleted_remotely:
            raise HTTPException(status_code=502, detail=f"远程任务删除失败：{last_exc}") from last_exc
    manager.remove(job_id)
    store.delete(job_id)
    return {"id": job_id, "status": "deleted"}


def _asset_media_type(value: str, file_name: str) -> tuple[str, str]:
    category = value if value in {"video", "audio", "image", "file"} else "file"
    guessed = mimetypes.guess_type(file_name)[0] or "application/octet-stream"
    if category == "file":
        if guessed.startswith("video/"):
            category = "video"
        elif guessed.startswith("audio/"):
            category = "audio"
        elif guessed.startswith("image/"):
            category = "image"
    return category, guessed


def _local_asset_entry(job: dict[str, Any]) -> dict[str, Any]:
    request_data = job.get("request", {})
    result_path = Path(str(job.get("result_path") or ""))
    file_name = result_path.name if job.get("result_path") else ""
    media_type, mime_type = _asset_media_type(
        str(request_data.get("media_type") or "file"), file_name
    )
    owner_device_id = str(
        job.get("owner_device_id")
        or request_data.get("proxy_source_device_id")
        or local_state.device_id
    )
    owner_name = str(job.get("owner_name") or "")
    if not owner_name and owner_device_id != local_state.device_id:
        owner_name = str((local_state.peer(owner_device_id) or {}).get("name") or owner_device_id)
    if not owner_name:
        owner_name = local_state.machine_name
    available = bool(job.get("result_path") and result_path.is_file())
    preview_path = Path(str(job.get("preview_path") or ""))
    _, cache_bytes = store.job_storage_sizes(job)
    quoted_id = quote(str(job["id"]), safe="")
    return {
        "id": f"job::{job['id']}",
        "job_id": str(job["id"]),
        "name": str(job.get("title") or request_data.get("prompt") or job["id"]),
        "file_name": file_name,
        "media_type": media_type,
        "mime_type": mime_type,
        "owner_name": owner_name,
        "owner_device_id": owner_device_id,
        "owner_user_id": str(job.get("owner_user_id") or ""),
        "owner_username": str(job.get("owner_username") or ""),
        "created_at": str(job.get("created_at") or ""),
        "result_url": f"/api/v1/generations/{quoted_id}/result" if available else "",
        "preview_url": f"/api/v1/generations/{quoted_id}/preview" if preview_path.is_file() else "",
        "encrypted": False,
        "locked": False,
        "asset_deleted": bool(job.get("asset_deleted")) or not available,
        "folder_id": job.get("folder_id"),
        "size": result_path.stat().st_size if available else 0,
        "cache_size": cache_bytes,
        "can_delete": local_job_is_owned(job),
    }


def _protected_asset_entry(metadata: dict[str, Any]) -> dict[str, Any]:
    peer_device_id = str(metadata.get("owner_device_id") or "")
    job_id = str(metadata.get("job_id") or "")
    key_id = str(metadata.get("key_id") or "")
    file_name = str(metadata.get("file_name") or "")
    media_type, mime_type = _asset_media_type(
        str(metadata.get("media_type") or "file"), file_name
    )
    locked = not bool(local_state.unlocked_peer_key(peer_device_id, key_id))
    deleted = bool(metadata.get("asset_deleted"))
    result_size = 0
    for item in metadata.get("result_files", []) or []:
        if item.get("kind") != "result":
            continue
        path = _safe_local_data_path(str(item.get("encrypted_path") or ""))
        if path and path.is_file():
            result_size += path.stat().st_size
    return {
        "id": f"protected::{peer_device_id}::{job_id}",
        "job_id": job_id,
        "name": str(metadata.get("title") or file_name or job_id),
        "file_name": file_name,
        "media_type": media_type,
        "mime_type": mime_type,
        "owner_name": str(metadata.get("owner_name") or peer_device_id),
        "owner_device_id": peer_device_id,
        "created_at": str(metadata.get("created_at") or ""),
        "preview_url": (
            f"/api/v1/assets/local/protected/{quote(peer_device_id, safe='')}/{quote(job_id, safe='')}/result"
            if not locked and not deleted
            else ""
        ),
        "encrypted": True,
        "locked": locked,
        "asset_deleted": deleted,
        "key_id": key_id,
        "size": result_size,
        "can_delete": False,
    }


def _find_protected_asset(peer_device_id: str, job_id: str) -> dict[str, Any] | None:
    return next(
        (
            item
            for item in _protected_asset_metadata(peer_device_id)
            if secrets.compare_digest(str(item.get("job_id") or ""), job_id)
        ),
        None,
    )


@app.get("/api/v1/assets/local", dependencies=[Depends(authorize)])
async def list_local_assets(
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 24,
    folder_id: Annotated[str | None, Query(max_length=100)] = None,
    request: Request = None,
):
    owner_id = resolve_owner_user_id(request)
    resolved_folder_id = folder_filter_value(folder_id, owner_user_id=owner_id)
    local_folder_id = (
        UNFILED_FOLDER_ID
        if resolved_folder_id in {None, ROOT_FOLDER_ID}
        else resolved_folder_id
    )
    items = [
        entry
        for job in store.local_asset_jobs(owner_user_id=owner_id)
        if not local_folder_id or (
            not job.get("folder_id")
            if local_folder_id == UNFILED_FOLDER_ID
            else job.get("folder_id") == local_folder_id
        )
        if not (entry := _local_asset_entry(job))["asset_deleted"]
    ]
    if resolved_folder_id in {None, ROOT_FOLDER_ID, UNFILED_FOLDER_ID}:
        items.extend(
            entry
            for item in _protected_asset_metadata()
            if not (entry := _protected_asset_entry(item))["asset_deleted"]
        )
    items.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    total = len(items)
    start = (page - 1) * page_size
    total_size = sum(int(item.get("size") or 0) for item in items)
    all_local_items = [
        entry
        for job in store.local_asset_jobs(owner_user_id=owner_id)
        if not (entry := _local_asset_entry(job))["asset_deleted"]
    ]
    all_local_items.extend(
        entry
        for item in _protected_asset_metadata()
        if not (entry := _protected_asset_entry(item))["asset_deleted"]
    )
    return {
        "data": items[start : start + page_size],
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": max(1, math.ceil(total / page_size)),
        "folder_id": resolved_folder_id or ROOT_FOLDER_ID,
        "total_size": total_size,
        "library_total": len(all_local_items),
        "library_total_size": sum(int(item.get("size") or 0) for item in all_local_items),
    }


def _build_storage_summary_payload(actor: dict[str, Any] | None) -> dict[str, Any]:
    users = account_store.list_users()
    breakdown = store.storage_breakdown(users)
    for bucket in breakdown:
        uid = str(bucket["user_id"])
        bucket["is_current_user"] = bool(actor and actor["id"] == uid) or (actor is None and uid == "")
        bucket["requires_password"] = not account_store.verify_purge_authorization(
            target_user_id=uid,
            actor_user=actor,
            password="",
        )
    total_output = sum(int(b["output_bytes"]) for b in breakdown)
    total_cache = sum(int(b["cache_bytes"]) for b in breakdown)
    return {
        "users": breakdown,
        "total_output_bytes": total_output,
        "total_cache_bytes": total_cache,
        "total_bytes": total_output + total_cache,
        "current_user": actor,
    }


@app.get("/api/v1/assets/storage-summary", dependencies=[Depends(authorize)])
async def get_storage_summary(request: Request = None):
    actor = resolve_request_user(request)
    return _build_storage_summary_payload(actor)


@app.post("/api/v1/assets/users/purge", dependencies=[Depends(authorize)])
async def purge_user_storage_endpoint(payload: UserStoragePurgeRequest, request: Request = None):
    actor = resolve_request_user(request)
    target_uid = payload.user_id.strip()
    if not account_store.verify_purge_authorization(
        target_user_id=target_uid,
        actor_user=actor,
        password=payload.password,
    ):
        raise HTTPException(status_code=403, detail="清理该账户产物需要输入该账户或管理员密码")
    try:
        result = store.purge_user_storage(target_uid, scope=payload.scope)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        **result,
        "summary": _build_storage_summary_payload(actor),
    }


def old_video_asset_candidates(owner_user_id: str = "") -> list[dict[str, Any]]:
    cutoff = datetime.now(UTC) - timedelta(days=30)
    candidates: list[dict[str, Any]] = []
    for job in store.local_asset_jobs(owner_user_id=owner_user_id):
        if not local_job_is_owned(job):
            continue
        if str(job.get("request", {}).get("media_type") or "") != "video":
            continue
        try:
            created_at = datetime.fromisoformat(str(job.get("created_at") or ""))
        except ValueError:
            continue
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        if created_at > cutoff:
            continue
        result_path = Path(str(job.get("result_path") or ""))
        if not result_path.is_file():
            continue
        candidates.append(
            {
                "asset_id": f"job::{job['id']}",
                "job_id": str(job["id"]),
                "name": str(job.get("title") or result_path.name),
                "file_name": result_path.name,
                "size": result_path.stat().st_size,
                "created_at": str(job.get("created_at") or ""),
                "folder_id": job.get("folder_id"),
            }
        )
    return sorted(candidates, key=lambda item: item.get("created_at") or "")


@app.get("/api/v1/assets/local/clear-old-video/preview", dependencies=[Depends(authorize)])
async def preview_old_video_assets(request: Request = None):
    items = old_video_asset_candidates(resolve_owner_user_id(request))
    return {
        "items": items,
        "count": len(items),
        "total_size": sum(int(item.get("size") or 0) for item in items),
        "cutoff_days": 30,
    }


@app.post("/api/v1/assets/local/clear-old-video", dependencies=[Depends(authorize)])
async def clear_old_video_assets(request: Request = None):
    candidates = old_video_asset_candidates(resolve_owner_user_id(request))
    deleted: list[str] = []
    for item in candidates:
        if store.delete_artifacts(item["job_id"]):
            deleted.append(item["asset_id"])
    return {
        "deleted": deleted,
        "count": len(deleted),
        "total_size": sum(
            int(item.get("size") or 0)
            for item in candidates
            if item["asset_id"] in deleted
        ),
        "cutoff_days": 30,
    }


@app.post("/api/v1/assets/local/delete", dependencies=[Depends(authorize)])
async def delete_local_assets(payload: LocalAssetsDeleteRequest, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    deleted: list[str] = []
    rejected: list[str] = []
    for asset_id in dict.fromkeys(payload.asset_ids):
        if asset_id.startswith("job::"):
            job_id = asset_id.removeprefix("job::")
            job = store.get(job_id) if job_id else None
            if (
                job
                and job_belongs_to_owner(job, owner_id)
                and local_job_is_owned(job)
                and store.delete_artifacts(job_id)
            ):
                deleted.append(asset_id)
            else:
                rejected.append(asset_id)
            continue
        if asset_id.startswith("protected::"):
            rejected.append(asset_id)
            continue
        rejected.append(asset_id)
    return {"deleted": deleted, "rejected": rejected}


@app.post("/api/v1/assets/local/unlock", dependencies=[Depends(authorize)])
async def unlock_local_peer_assets(payload: PeerAssetUnlockRequest):
    metadata = _protected_asset_metadata(payload.owner_device_id)
    try:
        key_id = local_state.records_key_id(payload.records_key)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    matches = [item for item in metadata if secrets.compare_digest(str(item.get("key_id") or ""), key_id)]
    if not matches:
        raise HTTPException(status_code=422, detail="远程记录密钥不匹配")
    verified = False
    for item in matches:
        snapshot_record_id = str(
            item.get("snapshot_record_id")
            or f"job-snapshot:{payload.owner_device_id}:{item['job_id']}"
        )
        try:
            snapshot = local_state.read_peer_encrypted_record(
                snapshot_record_id,
                payload.owner_device_id,
                payload.records_key,
            )
            if isinstance(snapshot, dict):
                verified = True
                break
        except (InvalidTag, UnicodeDecodeError, ValueError):
            continue
    if not verified:
        raise HTTPException(status_code=422, detail="远程记录密钥不匹配")
    local_state.cache_unlocked_peer_key(
        payload.owner_device_id, key_id, payload.records_key
    )
    return {"unlocked": len(matches), "owner_device_id": payload.owner_device_id, "key_id": key_id}


@app.get(
    "/api/v1/assets/local/protected/{peer_device_id}/{job_id}/result",
    dependencies=[Depends(authorize)],
)
async def get_protected_local_asset(peer_device_id: str, job_id: str):
    metadata = _find_protected_asset(peer_device_id, job_id)
    if not metadata:
        raise HTTPException(status_code=404, detail="加密素材不存在")
    if metadata.get("asset_deleted"):
        raise HTTPException(status_code=410, detail="该资产已删除")
    key_id = str(metadata.get("key_id") or "")
    records_key = local_state.unlocked_peer_key(peer_device_id, key_id)
    if not records_key:
        raise HTTPException(status_code=423, detail="文件被加密，请先输入所属设备密钥")
    result_file = next(
        (
            item
            for item in metadata.get("result_files", []) or []
            if item.get("kind") == "result"
        ),
        None,
    )
    if not result_file:
        raise HTTPException(status_code=410, detail="该资产已删除")
    encrypted_path = _safe_local_data_path(str(result_file.get("encrypted_path") or ""))
    if not encrypted_path or not encrypted_path.is_file():
        raise HTTPException(status_code=410, detail="加密产物文件已不存在")
    packed = encrypted_path.read_bytes()
    if not packed.startswith(b"H3E1") or len(packed) < 17:
        raise HTTPException(status_code=500, detail="加密产物格式无效")
    try:
        content = local_state.decrypt_peer_bytes(
            packed[16:], packed[4:16], peer_device_id, records_key
        )
    except InvalidTag as exc:
        local_state.clear_unlocked_peer_key(peer_device_id)
        raise HTTPException(status_code=423, detail="所属设备密钥已失效") from exc
    file_name = str(metadata.get("file_name") or result_file.get("original_path") or "")
    _, mime_type = _asset_media_type(str(metadata.get("media_type") or "file"), file_name)
    return Response(content=content, media_type=mime_type)


@app.post("/api/v1/assets/delete-artifacts", dependencies=[Depends(authorize)])
async def delete_asset_artifacts(payload: AssetArtifactsDeleteRequest, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    deleted: list[str] = []
    rejected: list[str] = []
    for job_id in payload.job_ids:
        job = store.get(job_id) if not job_id.startswith("peer::") else None
        if not job or not job_belongs_to_owner(job, owner_id):
            rejected.append(job_id)
            continue
        if store.delete_artifacts(job_id):
            deleted.append(job_id)
    return {"deleted": deleted, "rejected": rejected}


@app.get("/api/v1/generations/{job_id}/result", dependencies=[Depends(authorize)])
async def get_result(job_id: str, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    job = store.get(job_id)
    if not job or not job_belongs_to_owner(job, owner_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    if job["status"] != "completed":
        raise HTTPException(status_code=409, detail="任务尚未完成")
    if job.get("request", {}).get("remote_proxy") and not job.get("result_path"):
        peer = local_state.peer(str(job.get("proxy_peer_id") or ""), include_secrets=True)
        remote_id = str(job.get("proxy_remote_job_id") or "")
        if not peer or not remote_id:
            raise HTTPException(status_code=410, detail="远程代理记录已不存在")
        if local_state.backup_outputs_enabled():
            output_dir = settings.outputs_dir
            output_dir.mkdir(parents=True, exist_ok=True)
            last_exc: Exception | None = None
            downloaded = False
            for candidate_url in _peer_candidate_urls(peer):
                try:
                    async with httpx.AsyncClient(base_url=candidate_url, timeout=httpx.Timeout(120, connect=10), trust_env=False) as client:
                        response = await client.get(
                            f"/api/v1/peering/export/generations/{remote_id}/result",
                            headers={"Authorization": f"Bearer {peer['access_token']}"},
                        )
                        response.raise_for_status()
                    output_path = prepare_output_path(
                        output_dir,
                        job,
                        remote_output_suffix(response, str(job.get("request", {}).get("media_type") or "file")),
                    )
                    output_path.write_bytes(response.content)
                    store.update(job_id, result_path=str(output_path), result_url=f"/api/v1/generations/{job_id}/result")
                    job = store.get(job_id) or job
                    downloaded = True
                    break
                except (httpx.HTTPError, OSError) as exc:
                    last_exc = exc
                    continue
            if not downloaded:
                raise HTTPException(status_code=502, detail=f"远程产物下载失败：{last_exc}") from last_exc
        else:
            return await proxy_peer_response(
                peer, f"/api/v1/peering/export/generations/{remote_id}/result", request=request
            )
    path = Path(job["result_path"])
    if not path.exists():
        raise HTTPException(status_code=410, detail="结果文件已不存在")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return _range_file_response(request, path, media_type=media_type, filename=path.name)


@app.get("/api/v1/generations/{job_id}/preview", dependencies=[Depends(authorize)])
async def get_generation_preview(job_id: str, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    job = store.get(job_id)
    if not job or not job_belongs_to_owner(job, owner_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    preview = Path(str(job.get("preview_path") or ""))
    result = Path(str(job.get("result_path") or ""))
    if not preview.is_file() and result.is_file():
        preview = create_video_preview(result) or Path("")
        if preview.is_file():
            store.update(job_id, preview_path=str(preview), preview_url=f"/api/v1/generations/{job_id}/preview")
    if not preview.is_file():
        raise HTTPException(status_code=410, detail="视频封面不存在")
    return FileResponse(
        preview,
        media_type="image/jpeg",
        filename=preview.name,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@app.patch("/api/v1/generations/{job_id}/name", dependencies=[Depends(authorize)])
async def rename_generation(job_id: str, payload: GenerationRename, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    job = store.get(job_id)
    if not job or not job_belongs_to_owner(job, owner_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    if job.get("status") != "completed" or not job.get("result_path"):
        raise HTTPException(status_code=409, detail="仅已完成且存在产物的任务支持重命名")
    return store.public(rename_job_output(job, payload.name)["id"])


@app.get("/api/v1/generations/{job_id}/references/{index}", dependencies=[Depends(authorize)])
async def get_reference(job_id: str, index: int, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    job = store.get(job_id)
    if not job or not job_belongs_to_owner(job, owner_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    input_paths = job.get("input_paths", [])
    references = job.get("request", {}).get("references", [])
    if index < 0 or index >= len(input_paths) or index >= len(references):
        raise HTTPException(status_code=404, detail="参考素材不存在")
    path = Path(input_paths[index]).resolve()
    upload_root = (settings.uploads_dir / job_id).resolve()
    try:
        path.relative_to(upload_root)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="参考素材不存在") from exc
    if not path.is_file():
        raise HTTPException(status_code=410, detail="参考素材已不存在")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, filename=path.name)


@app.get("/api/v1/logs", dependencies=[Depends(authorize)])
async def get_logs(limit: Annotated[int, Query(ge=1, le=500)] = 100, request: Request = None):
    owner_id = resolve_owner_user_id(request)
    return {
        "data": store.logs(limit, owner_user_id=owner_id),
        "queue": manager.queue_snapshot(owner_user_id=owner_id),
        "nodes": manager.nodes_public(),
        "revision": f"{store.revision}:{manager.revision}",
    }


@app.get("/api/v1/events", dependencies=[Depends(authorize)])
async def stream_events(
    request: Request,
    since: Annotated[int, Query(ge=0)] = 0,
):
    store_cursor = event_store_cursor(request.headers.get("last-event-id", ""), since)

    async def events() -> AsyncIterator[str]:
        nonlocal store_cursor
        last_revision = ""
        idle_ticks = 0
        peer_tasks: dict[str, asyncio.Task[None]] = {}
        peer_events: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
        stop_event = asyncio.Event()
        yield "retry: 3000\n\n"
        try:
            while not await request.is_disconnected():
                owner_id = resolve_owner_user_id(request)
                peers = {
                    str(peer["device_id"]): peer
                    for peer in local_state.peers(include_secrets=True, studio_only=True)
                    if local_state.sharing_enabled
                }
                for peer_id in list(peer_tasks):
                    if peer_id in peers:
                        continue
                    peer_tasks.pop(peer_id).cancel()
                    await peer_events.put(
                        ("peer_removed", {"peer_device_id": peer_id})
                    )
                for peer_id, peer in peers.items():
                    if peer_id not in peer_tasks or peer_tasks[peer_id].done():
                        peer_tasks[peer_id] = asyncio.create_task(
                            relay_peer_events(peer, peer_events, stop_event)
                        )

                peering_revision, _ = local_state.events_since(0)
                pairing_period = int(time.time() // 30) if local_state.sharing_enabled else 0
                payload = local_event_snapshot(store_cursor, owner_user_id=owner_id)
                revision = (
                    f"{payload['revision']}:{peering_revision}:{pairing_period}:{owner_id}"
                )
                if revision != last_revision:
                    payload["revision"] = revision
                    payload["peering_status"] = peer_status_payload()
                    yield (
                        f"id: {revision}\n"
                        "event: snapshot\n"
                        f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    )
                    store_cursor = int(payload["store_revision"])
                    last_revision = revision
                    idle_ticks = 0

                remote_event_sent = False
                while not peer_events.empty():
                    event_type, remote_payload = peer_events.get_nowait()
                    yield (
                        f"event: {event_type}\n"
                        f"data: {json.dumps(remote_payload, ensure_ascii=False)}\n\n"
                    )
                    remote_event_sent = True
                if remote_event_sent:
                    idle_ticks = 0
                elif revision == last_revision:
                    idle_ticks += 1
                    if idle_ticks >= 15:
                        yield ": keep-alive\n\n"
                        idle_ticks = 0
                await asyncio.sleep(1)
        finally:
            stop_event.set()
            tasks = list(peer_tasks.values())
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def openai_chat_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=422, detail="Base URL 必须是有效的 HTTP(S) 地址")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def openai_stream_response(
    url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_message: str,
    temperature: float,
) -> StreamingResponse:
    async def stream() -> AsyncIterator[str]:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        request_body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "temperature": temperature,
            "stream": True,
        }
        try:
            timeout = httpx.Timeout(180, connect=20)
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
                async with client.stream("POST", url, headers=headers, json=request_body) as response:
                    if not response.is_success:
                        detail = (await response.aread()).decode("utf-8", errors="replace")[:800]
                        message = f"上游 AI 服务返回 {response.status_code}: {detail}"
                        yield f"event: error\ndata: {json.dumps({'message': message}, ensure_ascii=False)}\n\n"
                        return
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if not raw or raw == "[DONE]":
                            continue
                        try:
                            chunk = json.loads(raw)
                            choice = (chunk.get("choices") or [{}])[0]
                            text = (choice.get("delta") or {}).get("content")
                            if text is None:
                                text = (choice.get("message") or {}).get("content")
                            if text:
                                yield f"event: delta\ndata: {json.dumps({'text': text}, ensure_ascii=False)}\n\n"
                        except (json.JSONDecodeError, TypeError, AttributeError):
                            continue
            yield "event: done\ndata: {}\n\n"
        except httpx.HTTPError as exc:
            message = f"无法连接 AI 服务：{exc}"
            yield f"event: error\ndata: {json.dumps({'message': message}, ensure_ascii=False)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.post("/api/v1/prompts/optimize", dependencies=[Depends(authorize)])
async def optimize_prompt(payload: OptimizePromptRequest):
    if payload.duration > 15 and payload.execution_mode != "h3-sa":
        raise HTTPException(status_code=422, detail="提示词优化的 H3 时长范围为 1–15 秒")
    if payload.execution_mode == "native" and payload.duration > 15:
        raise HTTPException(status_code=422, detail="普通 H3 提示词优化的时长范围为 1–15 秒")
    url = openai_chat_url(payload.base_url)
    stored_ai = local_state.ai_config(include_secret=True)
    api_key = str(stored_ai.get("api_key") or "")
    labels = []
    if payload.model_variant == "fl2va-fp8":
        for index, item in enumerate(payload.references[:2], start=1):
            if item.get("type") != "image":
                continue
            role = "首帧" if index == 1 else "尾帧"
            labels.append(f"<Picture {index}>（{role}）：{item.get('name') or '参考图片'}")
        system_prompt = FL2VA_SYSTEM_PROMPT
    else:
        counts = {"image": 0, "video": 0, "audio": 0}
        prefixes = {"image": "Picture", "video": "Video", "audio": "Audio"}
        for item in payload.references:
            kind = item.get("type", "")
            if kind not in counts:
                continue
            counts[kind] += 1
            labels.append(
                f"<{prefixes[kind]} {counts[kind]}>：{item.get('name') or '参考素材'}"
            )
        system_prompt = REF2VA_SYSTEM_PROMPT
    context = "\n".join(labels) if labels else "未提供带名称的参考素材。"
    user_message = (
        f"目标视频时长：{payload.duration:g} 秒。\n"
        f"按稳定顺序排列的参考素材：\n{context}\n\n"
        f"用户的自然语言需求：\n{payload.prompt.strip()}\n\n"
        "请严格使用简体中文输出最终 H3 提示词。"
    )

    return openai_stream_response(
        url,
        api_key,
        payload.model,
        system_prompt,
        user_message,
        0.3,
    )


static_dir = resource_root() / "static"
app.mount("/assets", StaticFiles(directory=static_dir), name="assets")


@app.get("/AGENT.md", include_in_schema=False)
async def agent_documentation():
    document_path = resource_root() / "AGENT.md"
    try:
        content = document_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise HTTPException(status_code=503, detail="AGENT.md 暂不可用") from exc
    return Response(
        content=content,
        media_type="text/markdown",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(
        static_dir / "index.html",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    detail = exc.detail
    if isinstance(detail, str):
        detail = translate_api_detail(detail, request.headers.get("accept-language"))
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": detail},
        headers=getattr(exc, "headers", None),
    )
