"""On-demand model dependency resolver and resumable multi-mirror downloader."""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from .hardware import resource_root, select_eros_tier

logger = logging.getLogger("minimax_h3.models")

CHUNK_BYTES = 4 * 1024 * 1024
DISK_SAFETY_MARGIN_BYTES = 2 * 1024 * 1024 * 1024
USER_AGENT = "MiniMaxH3Studio/1.0"
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _urlopen(req: urllib.request.Request, *, timeout: float):
    host = (req.host or "").split(":", 1)[0].strip().lower()
    if host in {"127.0.0.1", "localhost", "::1"}:
        return _DIRECT_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)

# Additional on-demand weights for upscale, latent-upscale, and VDN-H3 presets.
AUXILIARY_MODELS: tuple[dict[str, Any], ...] = (
    {
        "id": "latent-upscaler-3d",
        "required": False,
        "on_demand": True,
        "target": "latent_upscale_models/minimax_h3_latent_upscaler_3d_fp16.safetensors",
        "size_bytes": 0,
        "sha256": "",
        "sources": {
            "hf_mirror": "https://hf-mirror.com/Comfy-Org/MiniMax-H3/resolve/main/latent_upscale_models/minimax_h3_latent_upscaler_3d_fp16.safetensors",
            "huggingface": "https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/latent_upscale_models/minimax_h3_latent_upscaler_3d_fp16.safetensors",
        },
    },
    {
        "id": "upscale-realesrgan-x2plus",
        "required": False,
        "on_demand": True,
        "target": "upscale_models/RealESRGAN_x2plus.pth",
        "size_bytes": 67040989,
        "sha256": "",
        "sources": {
            "hf_mirror": "https://hf-mirror.com/ai-forever/Real-ESRGAN/resolve/main/RealESRGAN_x2plus.pth",
            "huggingface": "https://huggingface.co/ai-forever/Real-ESRGAN/resolve/main/RealESRGAN_x2plus.pth",
        },
    },
    {
        "id": "upscale-remacri-4x",
        "required": False,
        "on_demand": True,
        "target": "upscale_models/4x_foolhardy_Remacri.pth",
        "size_bytes": 67040989,
        "sha256": "",
        "sources": {
            "hf_mirror": "https://hf-mirror.com/FacehugmanIII/4x_foolhardy_Remacri/resolve/main/4x_foolhardy_Remacri.pth",
            "huggingface": "https://huggingface.co/FacehugmanIII/4x_foolhardy_Remacri/resolve/main/4x_foolhardy_Remacri.pth",
        },
    },
    {
        "id": "upscale-animesharp-4x",
        "required": False,
        "on_demand": True,
        "target": "upscale_models/4x-AnimeSharp.pth",
        "size_bytes": 67040989,
        "sha256": "",
        "sources": {
            "hf_mirror": "https://hf-mirror.com/Kim2091/AnimeSharp/resolve/main/4x-AnimeSharp.pth",
            "huggingface": "https://huggingface.co/Kim2091/AnimeSharp/resolve/main/4x-AnimeSharp.pth",
        },
    },
    {
        "id": "upscale-nomosuni-2x",
        "required": False,
        "on_demand": True,
        "target": "upscale_models/2xNomosUni_span_multijpg.pth",
        "size_bytes": 0,
        "sha256": "",
        "sources": {
            "hf_mirror": "https://hf-mirror.com/Phips/2xNomosUni_span_multijpg/resolve/main/2xNomosUni_span_multijpg.pth",
            "huggingface": "https://huggingface.co/Phips/2xNomosUni_span_multijpg/resolve/main/2xNomosUni_span_multijpg.pth",
        },
    },
    {
        "id": "upscale-ultrasharp-4x",
        "required": False,
        "on_demand": True,
        "target": "upscale_models/4x-UltraSharp.pth",
        "size_bytes": 67040989,
        "sha256": "",
        "sources": {
            "hf_mirror": "https://hf-mirror.com/Kim2091/UltraSharp/resolve/main/4x-UltraSharp.pth",
            "huggingface": "https://huggingface.co/Kim2091/UltraSharp/resolve/main/4x-UltraSharp.pth",
        },
    },
)

UPSCALE_MODEL_IDS: dict[tuple[str, int], str] = {
    ("real", 2): "upscale-realesrgan-x2plus",
    ("real", 4): "upscale-remacri-4x",
    ("anime", 2): "upscale-animesharp-4x",
    ("anime", 4): "upscale-animesharp-4x",
    ("3d", 2): "upscale-nomosuni-2x",
    ("3d", 4): "upscale-ultrasharp-4x",
}

EROS_TIER_TO_MODEL_ID: dict[str, str] = {
    "bf16": "10eros-max-v1-hybrid-bf16",
    "int8": "10eros-max-v1-hybrid-int8",
    "w4a8-14gb": "10eros-max-beta5-w4a8-14gb",
}


class ModelManager:
    """Thread-safe catalog, dependency resolver, and on-demand weight downloader."""

    def __init__(self, manifest_path: Path | None = None):
        self.manifest_path = manifest_path or (resource_root() / "model-manifest.json")
        self._lock = threading.RLock()
        self._model_locks: dict[str, threading.Lock] = {}
        self._active_downloads: dict[str, dict[str, Any]] = {}
        self._provider_order: list[str] | None = None
        self._provider_checked_at: float = 0.0
        self._catalog = self._load_catalog()

    def _load_catalog(self) -> dict[str, dict[str, Any]]:
        catalog: dict[str, dict[str, Any]] = {}
        if self.manifest_path.is_file():
            try:
                raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
                for item in raw.get("models") or []:
                    if isinstance(item, dict) and item.get("id") and item.get("target"):
                        entry = dict(item)
                        sources = dict(entry.get("sources") or {})
                        if "huggingface" in sources and "hf_mirror" not in sources:
                            sources["hf_mirror"] = str(sources["huggingface"]).replace(
                                "https://huggingface.co/", "https://hf-mirror.com/", 1
                            )
                        entry["sources"] = sources
                        catalog[str(entry["id"])] = entry
            except (OSError, json.JSONDecodeError):
                logger.warning("Failed to parse model-manifest.json at %s", self.manifest_path)
        for aux in AUXILIARY_MODELS:
            if aux["id"] not in catalog:
                catalog[str(aux["id"])] = dict(aux)
        return catalog

    def get(self, model_id: str) -> dict[str, Any] | None:
        item = self._catalog.get(model_id)
        return dict(item) if item else None

    def find_by_filename(self, filename: str) -> dict[str, Any] | None:
        basename = Path(filename).name
        if not basename:
            return None
        for item in self._catalog.values():
            if Path(str(item.get("target") or "")).name == basename:
                return dict(item)
        return None

    @staticmethod
    def is_model_installed(comfy_root: Path, model: dict[str, Any]) -> bool:
        dest = comfy_root / "models" / str(model["target"])
        if not dest.is_file():
            return False
        expected_size = int(model.get("size_bytes") or 0)
        try:
            actual_size = dest.stat().st_size
        except OSError:
            return False
        if expected_size > 0:
            return actual_size == expected_size
        return actual_size > 1024

    def status_all(self, comfy_root: Path | None) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        with self._lock:
            active = {k: dict(v) for k, v in self._active_downloads.items()}
        for model_id, model in self._catalog.items():
            dest = (comfy_root / "models" / str(model["target"])) if comfy_root else None
            part = dest.with_name(dest.name + ".part") if dest else None
            installed = bool(comfy_root and self.is_model_installed(comfy_root, model))
            installed_bytes = dest.stat().st_size if (dest and dest.is_file()) else 0
            partial_bytes = part.stat().st_size if (part and part.is_file()) else 0
            dl = active.get(model_id) or {}
            results.append(
                {
                    "id": model_id,
                    "target": model["target"],
                    "filename": Path(str(model["target"])).name,
                    "size_bytes": int(model.get("size_bytes") or 0),
                    "incognito": bool(model.get("incognito")),
                    "tier": str(model.get("tier") or ""),
                    "installed": installed,
                    "installed_bytes": installed_bytes,
                    "partial_bytes": partial_bytes,
                    "downloading": bool(dl),
                    "percent": int(dl.get("percent") or (100 if installed else 0)),
                    "speed_bps": float(dl.get("speed_bps") or 0.0),
                }
            )
        return results

    def resolve_for_job(
        self,
        job: dict[str, Any],
        *,
        effective_vram_mib: int = 24576,
        eros_tier: str = "auto",
    ) -> list[dict[str, Any]]:
        request = job.get("request") or {}
        if request.get("provider") == "runninghub":
            return []
        workflow_snapshot = job.get("workflow_snapshot") or request.get("workflow_snapshot") or {}
        required_ids: list[str] = []

        def add_id(mid: str) -> None:
            if mid in self._catalog and mid not in required_ids:
                required_ids.append(mid)

        task_type = str(request.get("task_type") or "generation")
        if task_type == "upscale":
            cat = str(request.get("upscale_category") or "real")
            scale = int(request.get("upscale_scale") or 2)
            uid = UPSCALE_MODEL_IDS.get((cat, scale))
            if uid:
                add_id(uid)
            return [dict(self._catalog[mid]) for mid in required_ids]

        if workflow_snapshot.get("source") == "custom":
            graph = workflow_snapshot.get("workflow_json") or {}
            if isinstance(graph, dict):
                for node in graph.values():
                    if not isinstance(node, dict):
                        continue
                    inputs = node.get("inputs") or {}
                    if not isinstance(inputs, dict):
                        continue
                    for key in ("unet_name", "clip_name", "vae_name", "lora_name", "model_name", "ckpt_name"):
                        val = inputs.get(key)
                        if isinstance(val, str):
                            matched = self.find_by_filename(val)
                            if matched:
                                add_id(str(matched["id"]))
            return [dict(self._catalog[mid]) for mid in required_ids]

        variant = str(request.get("model_variant") or "fl2va-fp8")
        mode = str(request.get("execution_mode") or "native")
        steps = int(request.get("steps") or 8)
        wf_id = str(request.get("workflow_id") or workflow_snapshot.get("id") or "")

        add_id("qwen3vl-text-encoder")
        add_id("video-vae")
        add_id("audio-vae")

        if mode == "h3-nsfw":
            chosen_tier = select_eros_tier(
                effective_vram_mib,
                str(request.get("eros_tier") or eros_tier or "auto"),
            )
            eros_id = EROS_TIER_TO_MODEL_ID.get(chosen_tier, "10eros-max-v1-hybrid-int8")
            add_id(eros_id)
            eros_entry = self._catalog.get(eros_id)
            if eros_entry:
                request["resolved_eros_unet"] = Path(str(eros_entry["target"])).name
        else:
            add_id("ref2va-fp8" if variant == "ref2va-fp8" else "fl2va-fp8")
            if mode == "turbo-lora":
                is_4step = steps == 4 or "4step" in wf_id
                if variant == "ref2va-fp8":
                    add_id("ref2va-turbo-lora-4step" if is_4step else "ref2va-turbo-lora")
                else:
                    add_id("turbo-lora-4step" if is_4step else "turbo-lora")
            elif mode == "h3-sa":
                add_id("ref2va-turbo-lora" if variant == "ref2va-fp8" else "turbo-lora")
                add_id("latent-upscaler-3d")
            elif mode == "dual-sampling":
                add_id("latent-upscaler-3d")

        if request.get("auto_upscale"):
            cat = str(request.get("auto_upscale_category") or "real")
            scale = int(request.get("auto_upscale_scale") or 2)
            uid = UPSCALE_MODEL_IDS.get((cat, scale))
            if uid:
                add_id(uid)

        return [dict(self._catalog[mid]) for mid in required_ids]

    def _ranked_providers(self) -> list[str]:
        now = time.monotonic()
        with self._lock:
            if self._provider_order and (now - self._provider_checked_at) < 600:
                return list(self._provider_order)

        probe_urls: dict[str, str] = {}
        for item in self._catalog.values():
            sources = item.get("sources") or {}
            for provider in ("modelscope", "hf_mirror", "huggingface"):
                if provider in sources and provider not in probe_urls:
                    probe_urls[provider] = str(sources[provider])
            if len(probe_urls) == 3:
                break

        def probe(pair: tuple[str, str]) -> tuple[str, float]:
            provider, url = pair
            started = time.monotonic()
            req = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Range": "bytes=0-262143"},
            )
            try:
                with _urlopen(req, timeout=8) as resp:
                    data = resp.read(262144)
                elapsed = max(0.001, time.monotonic() - started)
                return provider, len(data) / elapsed
            except Exception:
                return provider, -1.0

        order = ["hf_mirror", "modelscope", "huggingface"]
        if probe_urls:
            with ThreadPoolExecutor(max_workers=3) as pool:
                scores = dict(pool.map(probe, probe_urls.items()))
            reachable = sorted(
                (p for p, s in scores.items() if s > 0),
                key=lambda p: scores[p],
                reverse=True,
            )
            unreachable = [p for p in order if p not in reachable]
            order = reachable + unreachable

        with self._lock:
            self._provider_order = order
            self._provider_checked_at = now
        return list(order)

    def _lock_for(self, model_id: str) -> threading.Lock:
        with self._lock:
            if model_id not in self._model_locks:
                self._model_locks[model_id] = threading.Lock()
            return self._model_locks[model_id]

    def ensure_models(
        self,
        comfy_root: Path,
        models: list[dict[str, Any]],
        *,
        progress_cb: Callable[[int, str], None] | None = None,
        cancelled_cb: Callable[[], bool] | None = None,
    ) -> list[Path]:
        comfy_root.mkdir(parents=True, exist_ok=True)
        missing = [m for m in models if not self.is_model_installed(comfy_root, m)]
        if not missing:
            return [comfy_root / "models" / str(m["target"]) for m in models]

        needed_bytes = 0
        for m in missing:
            dest = comfy_root / "models" / str(m["target"])
            part = dest.with_name(dest.name + ".part")
            already = part.stat().st_size if part.is_file() else 0
            expected = int(m.get("size_bytes") or 0)
            if expected > already:
                needed_bytes += expected - already
        try:
            free_bytes = shutil.disk_usage(comfy_root).free
            if needed_bytes > 0 and free_bytes < needed_bytes + DISK_SAFETY_MARGIN_BYTES:
                need_gib = (needed_bytes + DISK_SAFETY_MARGIN_BYTES) / (1024**3)
                free_gib = free_bytes / (1024**3)
                raise RuntimeError(
                    f"磁盘可用空间不足：按需下载模型需约 {need_gib:.1f} GiB，当前仅剩 {free_gib:.1f} GiB"
                )
        except OSError:
            pass

        providers = self._ranked_providers()
        total_count = len(missing)
        for idx, model in enumerate(missing, start=1):
            if cancelled_cb and cancelled_cb():
                raise InterruptedError("model download cancelled")
            self._download_single(
                comfy_root,
                model,
                providers=providers,
                index=idx,
                total_count=total_count,
                progress_cb=progress_cb,
                cancelled_cb=cancelled_cb,
            )
        return [comfy_root / "models" / str(m["target"]) for m in models]

    def _download_single(
        self,
        comfy_root: Path,
        model: dict[str, Any],
        *,
        providers: list[str],
        index: int,
        total_count: int,
        progress_cb: Callable[[int, str], None] | None,
        cancelled_cb: Callable[[], bool] | None,
    ) -> Path:
        model_id = str(model["id"])
        lock = self._lock_for(model_id)
        with lock:
            dest = comfy_root / "models" / str(model["target"])
            if self.is_model_installed(comfy_root, model):
                return dest
            dest.parent.mkdir(parents=True, exist_ok=True)
            part = dest.with_name(dest.name + ".part")
            sources = model.get("sources") or {}
            ordered_urls = [
                (provider, str(sources[provider]))
                for provider in providers
                if sources.get(provider)
            ]
            for provider, url in sources.items():
                if url and all(u != str(url) for _, u in ordered_urls):
                    ordered_urls.append((str(provider), str(url)))
            if not ordered_urls:
                raise RuntimeError(f"模型 {model_id} 未配置可用的下载源")

            expected_size = int(model.get("size_bytes") or 0)
            expected_sha256 = str(model.get("sha256") or "").strip().lower()
            filename = dest.name
            last_error: Exception | None = None

            for provider, url in ordered_urls:
                try:
                    existing = part.stat().st_size if part.is_file() else 0
                    if expected_size > 0 and existing > expected_size:
                        part.unlink(missing_ok=True)
                        existing = 0
                    headers = {"User-Agent": USER_AGENT}
                    if existing > 0:
                        headers["Range"] = f"bytes={existing}-"
                    req = urllib.request.Request(url, headers=headers)
                    with _urlopen(req, timeout=45) as resp:
                        code = getattr(resp, "status", 200)
                        if existing > 0 and code == 200:
                            # Server ignored Range; restart cleanly.
                            existing = 0
                        content_len = int(resp.headers.get("Content-Length") or 0)
                        total_bytes = expected_size or (existing + content_len if content_len > 0 else 0)
                        mode = "ab" if (existing > 0 and code == 206) else "wb"
                        downloaded = existing if mode == "ab" else 0
                        window_start = time.monotonic()
                        window_bytes = 0
                        last_report = 0.0

                        with part.open(mode) as handle:
                            while True:
                                if cancelled_cb and cancelled_cb():
                                    raise InterruptedError("model download cancelled")
                                chunk = resp.read(CHUNK_BYTES)
                                if not chunk:
                                    break
                                handle.write(chunk)
                                downloaded += len(chunk)
                                window_bytes += len(chunk)
                                now = time.monotonic()
                                if now - last_report >= 0.4:
                                    elapsed = max(0.001, now - window_start)
                                    speed = window_bytes / elapsed
                                    pct = (
                                        min(99, int(downloaded * 100 / total_bytes))
                                        if total_bytes > 0
                                        else 50
                                    )
                                    with self._lock:
                                        self._active_downloads[model_id] = {
                                            "percent": pct,
                                            "downloaded_bytes": downloaded,
                                            "total_bytes": total_bytes,
                                            "speed_bps": speed,
                                            "provider": provider,
                                        }
                                    if progress_cb:
                                        mb_s = speed / (1024 * 1024)
                                        gib_done = downloaded / (1024**3)
                                        gib_total = total_bytes / (1024**3) if total_bytes else 0
                                        overall_pct = max(
                                            2,
                                            min(
                                                12,
                                                2
                                                + int(
                                                    ((index - 1) + (pct / 100.0))
                                                    / max(1, total_count)
                                                    * 10
                                                ),
                                            ),
                                        )
                                        size_text = (
                                            f"{gib_done:.2f}/{gib_total:.2f} GiB"
                                            if gib_total > 0
                                            else f"{gib_done:.2f} GiB"
                                        )
                                        progress_cb(
                                            overall_pct,
                                            f"按需下载模型 [{index}/{total_count}] {filename} · {pct}% ({size_text} · {mb_s:.1f} MB/s)",
                                        )
                                    last_report = now
                                    if now - window_start >= 4.0:
                                        window_start = now
                                        window_bytes = 0

                    actual_size = part.stat().st_size if part.is_file() else 0
                    if expected_size > 0 and actual_size != expected_size:
                        raise RuntimeError(
                            f"下载文件大小不匹配（预期 {expected_size}，实际 {actual_size}）"
                        )
                    if expected_sha256:
                        if progress_cb:
                            progress_cb(12, f"正在校验模型完整性：{filename}")
                        digest = self._sha256_file(part, cancelled_cb=cancelled_cb)
                        if digest != expected_sha256:
                            part.unlink(missing_ok=True)
                            raise RuntimeError(f"模型 SHA-256 校验失败：{filename}")

                    part.replace(dest)
                    with self._lock:
                        self._active_downloads.pop(model_id, None)
                    return dest
                except InterruptedError:
                    with self._lock:
                        self._active_downloads.pop(model_id, None)
                    raise
                except Exception as exc:
                    last_error = exc
                    logger.warning("Download attempt failed for %s via %s: %s", model_id, provider, exc)
                    continue

            with self._lock:
                self._active_downloads.pop(model_id, None)
            raise RuntimeError(f"无法下载模型 {filename}：{last_error}")

    @staticmethod
    def _sha256_file(path: Path, *, cancelled_cb: Callable[[], bool] | None = None) -> str:
        hasher = hashlib.sha256()
        with path.open("rb") as handle:
            while True:
                if cancelled_cb and cancelled_cb():
                    raise InterruptedError("checksum cancelled")
                block = handle.read(CHUNK_BYTES)
                if not block:
                    break
                hasher.update(block)
        return hasher.hexdigest().lower()

    def delete_model(self, comfy_root: Path, model_id: str) -> bool:
        model = self._catalog.get(model_id)
        if not model:
            raise ValueError("未知模型 ID")
        lock = self._lock_for(model_id)
        with lock:
            dest = comfy_root / "models" / str(model["target"])
            part = dest.with_name(dest.name + ".part")
            removed = False
            if dest.is_file():
                dest.unlink(missing_ok=True)
                removed = True
            if part.is_file():
                part.unlink(missing_ok=True)
                removed = True
            return removed
