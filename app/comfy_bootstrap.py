"""Automatic cross-platform Built-in ComfyUI bootstrapper & custom-node manager.

Handles on-demand setup of:
1. Standalone Python 3.11 virtual environment (reusing local python3.11 if available,
   or automatically downloading the static `uv` binary to provision a self-contained
   CPython 3.11 runtime even inside PyInstaller frozen desktop bundles).
2. ComfyUI core extracted from bundled `comfyui_nodes/ComfyUI-core-*.zip`.
3. Hardware-matched PyTorch (NVIDIA CUDA cu124 + torchao, Apple Silicon MPS, or CPU)
   and ComfyUI / custom-node requirements.
4. Bundled custom nodes (`comfyui_nodes/*.zip`) and `workflows/H3Studio_*.json`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

from .hardware import detect_hardware, normalized_arch, platform_name, resource_root

logger = logging.getLogger("minimax_h3.comfy_bootstrap")

CORE_ARCHIVE = "ComfyUI-core-7fe8a61.zip"

NODE_ARCHIVE_DIRS: dict[str, str] = {
    "ComfyUI-VideoHelperSuite-993082e.zip": "ComfyUI-VideoHelperSuite",
    "comfyui-minimax-h3-audio-drive-de65ec5.zip": "comfyui-minimax-h3-audio-drive",
    "ComfyUI-YCNodes-MiniMax-H3-ba2ec50.zip": "ComfyUI-YCNodes-MiniMax-H3",
    "Comfyui_Minimax_h3_latent_Upscaler-52a48af.zip": "Comfyui_Minimax_h3_latent_Upscaler",
    "ComfyUI-VDN-H3-23470b0.zip": "ComfyUI-VDN-H3",
    "ComfyUI-SolAttn_triton-842c4ea.zip": "ComfyUI-SolAttn_triton",
}

UV_DOWNLOAD_URLS: dict[tuple[str, str], tuple[str, ...]] = {
    ("macos", "arm64"): (
        "https://github.com/astral-sh/uv/releases/latest/download/uv-aarch64-apple-darwin.tar.gz",
    ),
    ("macos", "x86_64"): (
        "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-apple-darwin.tar.gz",
    ),
    ("linux", "x86_64"): (
        "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-unknown-linux-gnu.tar.gz",
    ),
    ("linux", "arm64"): (
        "https://github.com/astral-sh/uv/releases/latest/download/uv-aarch64-unknown-linux-gnu.tar.gz",
    ),
    ("windows", "x86_64"): (
        "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip",
    ),
}


def _no_window_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _venv_python_path(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _extract_zip_safe(archive_path: Path, destination: Path, *, strip_first: bool = True) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    dest_resolved = destination.resolve()
    with zipfile.ZipFile(archive_path, "r") as zf:
        for member in zf.infolist():
            raw_parts = Path(member.filename).parts
            parts = raw_parts[1:] if (strip_first and len(raw_parts) > 1) else raw_parts
            if not parts or (strip_first and len(raw_parts) <= 1 and member.is_dir()):
                continue
            target = (dest_resolved / Path(*parts)).resolve()
            try:
                target.relative_to(dest_resolved)
            except ValueError as exc:
                raise RuntimeError(f"压缩包包含非法路径：{member.filename}") from exc
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)


class BuiltinComfyManager:
    """Manages on-demand installation and configuration of Built-in ComfyUI."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.base_dir = data_dir / "builtin-comfyui"
        self.default_comfy_root = self.base_dir / "ComfyUI"
        self._lock = threading.RLock()
        self._install_lock = threading.Lock()
        self._state: dict[str, Any] = {
            "installing": False,
            "percent": 0,
            "stage": "",
            "error": "",
        }
        self._torch_cache: dict[tuple[str, int], bool] = {}

    def resolve_comfy_root(self, launch_path: str = "") -> Path:
        cleaned = (launch_path or "").strip()
        if not cleaned:
            return self.default_comfy_root
        candidate = Path(os.path.expanduser(os.path.expandvars(cleaned)))
        if candidate.suffix.lower() == ".py":
            return candidate.parent
        if (candidate / "ComfyUI" / "main.py").is_file():
            return candidate / "ComfyUI"
        return candidate

    def find_python(self, comfy_root: Path) -> Path | None:
        def _dir_candidates(base: Path) -> list[Path]:
            items = [
                _venv_python_path(base / ".venv"),
                _venv_python_path(base / "venv"),
                base / "python_embeded" / "python.exe",
            ]
            try:
                for extra in sorted(base.glob(".venv-*")):
                    if extra.is_dir():
                        items.append(_venv_python_path(extra))
            except OSError:
                pass
            return items

        existing = [
            candidate
            for candidate in (*_dir_candidates(comfy_root), *_dir_candidates(comfy_root.parent))
            if candidate.is_file()
        ]
        for candidate in existing:
            if self._python_has_torch(candidate):
                return candidate
        return existing[0] if existing else None

    def _python_has_torch(self, python_bin: Path) -> bool:
        if not python_bin.is_file():
            return False
        site_dir = python_bin.parent.parent
        try:
            stamp = int(site_dir.stat().st_mtime_ns)
        except OSError:
            stamp = 0
        cache_key = (str(python_bin), stamp)
        with self._lock:
            cached = self._torch_cache.get(cache_key)
        if cached is not None:
            return cached
        try:
            res = subprocess.run(
                [str(python_bin), "-c", "import torch; print(torch.__version__)"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=20,
                creationflags=_no_window_flags(),
            )
            ok = res.returncode == 0
        except Exception:
            ok = False
        if ok:
            with self._lock:
                self._torch_cache[cache_key] = True
        return ok

    def is_ready(self, comfy_root: Path | None = None) -> bool:
        target = comfy_root or self.default_comfy_root
        if not (target / "main.py").is_file() or not (target / "comfy").is_dir():
            return False
        py = self.find_python(target)
        return bool(py and self._python_has_torch(py))

    def status(self, launch_path: str = "") -> dict[str, Any]:
        comfy_root = self.resolve_comfy_root(launch_path)
        hw = detect_hardware(self.data_dir)
        core_exists = (comfy_root / "main.py").is_file() and (comfy_root / "comfy").is_dir()
        py = self.find_python(comfy_root)
        torch_ready = bool(py and self._python_has_torch(py))
        custom_nodes_dir = comfy_root / "custom_nodes"
        installed_nodes = (
            sorted(
                p.name
                for p in custom_nodes_dir.iterdir()
                if p.is_dir() and not p.name.startswith((".", "__"))
            )
            if custom_nodes_dir.is_dir()
            else []
        )
        with self._lock:
            runtime_state = dict(self._state)
        return {
            "comfy_root": str(comfy_root),
            "launch_path": str(comfy_root),
            "core_installed": core_exists,
            "python_path": str(py) if py else "",
            "torch_installed": torch_ready,
            "ready": core_exists and torch_ready,
            "installed_nodes": installed_nodes,
            "hardware": hw,
            **runtime_state,
        }

    def _update_progress(
        self,
        percent: int,
        stage: str,
        progress_cb: Callable[[int, str], None] | None = None,
    ) -> None:
        with self._lock:
            self._state["percent"] = percent
            self._state["stage"] = stage
            self._state["error"] = ""
        if progress_cb:
            progress_cb(percent, stage)

    def _find_host_python311(self) -> list[str] | None:
        candidates: list[list[str]] = []
        env_py = os.getenv("H3_COMFY_PYTHON", "").strip()
        if env_py:
            candidates.append([env_py])
        if not getattr(sys, "frozen", False) and sys.version_info[:2] == (3, 11):
            candidates.append([sys.executable])
        for name in ("python3.11", "python3", "python"):
            found = shutil.which(name)
            if found:
                candidates.append([found])
        if os.name == "nt":
            py_launcher = shutil.which("py")
            if py_launcher:
                candidates.insert(0, [py_launcher, "-3.11"])
        for cmd in candidates:
            try:
                out = subprocess.check_output(
                    [*cmd, "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    creationflags=_no_window_flags(),
                ).strip()
                if out == "3.11":
                    return cmd
            except Exception:
                continue
        return None

    def _ensure_uv_binary(self) -> Path:
        system_uv = shutil.which("uv")
        if system_uv:
            return Path(system_uv)
        bin_dir = self.base_dir / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        exe_name = "uv.exe" if os.name == "nt" else "uv"
        uv_bin = bin_dir / exe_name
        if uv_bin.is_file():
            return uv_bin

        key = (platform_name(), normalized_arch())
        urls = UV_DOWNLOAD_URLS.get(key)
        if not urls:
            raise RuntimeError(f"未找到 Python 3.11，且当前平台 {key} 不支持自动下载独立运行时，请先安装 Python 3.11")

        archive_ext = ".zip" if urls[0].endswith(".zip") else ".tar.gz"
        archive_path = bin_dir / f"uv-download{archive_ext}"
        last_err: Exception | None = None
        for url in urls:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "MiniMaxH3Studio/1.0"})
                with urllib.request.urlopen(req, timeout=60) as resp, archive_path.open("wb") as out:
                    shutil.copyfileobj(resp, out)
                if archive_ext == ".zip":
                    with zipfile.ZipFile(archive_path, "r") as zf:
                        for member in zf.infolist():
                            if Path(member.filename).name == exe_name:
                                with zf.open(member) as src, uv_bin.open("wb") as dst:
                                    shutil.copyfileobj(src, dst)
                                break
                else:
                    with tarfile.open(archive_path, "r:gz") as tf:
                        for member in tf.getmembers():
                            if Path(member.name).name == exe_name and member.isfile():
                                extracted = tf.extractfile(member)
                                if extracted:
                                    with uv_bin.open("wb") as dst:
                                        shutil.copyfileobj(extracted, dst)
                                break
                archive_path.unlink(missing_ok=True)
                if uv_bin.is_file():
                    if os.name != "nt":
                        uv_bin.chmod(uv_bin.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                    return uv_bin
            except Exception as exc:
                last_err = exc
                continue
        raise RuntimeError(f"无法准备独立 Python 3.11 管理工具（uv）：{last_err}")

    def _run_checked(
        self,
        cmd: list[str],
        *,
        cwd: Path | None = None,
        cancelled_cb: Callable[[], bool] | None = None,
    ) -> None:
        if cancelled_cb and cancelled_cb():
            raise InterruptedError("builtin comfy setup cancelled")
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=_no_window_flags(),
        )
        tail: list[str] = []
        assert proc.stdout is not None
        for line in proc.stdout:
            tail.append(line.rstrip())
            if len(tail) > 40:
                tail.pop(0)
            if cancelled_cb and cancelled_cb():
                proc.terminate()
                raise InterruptedError("builtin comfy setup cancelled")
        code = proc.wait()
        if code != 0:
            joined = "\n".join(tail)
            raise RuntimeError(f"命令执行失败（退出码 {code}）：{' '.join(cmd[:4])}\n{joined}")

    def _load_manifest_packages(self) -> dict[str, dict[str, Any]]:
        manifest_file = resource_root() / "comfyui_nodes" / "manifest.json"
        if not manifest_file.is_file():
            return {}
        try:
            payload = json.loads(manifest_file.read_text(encoding="utf-8"))
            return {
                str(pkg["file"]): dict(pkg)
                for pkg in (payload.get("packages") or [])
                if isinstance(pkg, dict) and pkg.get("file")
            }
        except Exception:
            return {}

    def ensure_installed(
        self,
        launch_path: str = "",
        *,
        workflow_classes: set[str] | None = None,
        progress_cb: Callable[[int, str], None] | None = None,
        cancelled_cb: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Ensure Built-in ComfyUI core, Python 3.11 venv, PyTorch, and required nodes are ready."""
        comfy_root = self.resolve_comfy_root(launch_path)
        with self._install_lock:
            with self._lock:
                self._state.update(installing=True, error="")
            nodes_changed = False
            try:
                hw = detect_hardware(self.data_dir)
                nodes_dir = resource_root() / "comfyui_nodes"
                packages = self._load_manifest_packages()

                # 1. ComfyUI Core
                if not (comfy_root / "main.py").is_file() or not (comfy_root / "comfy").is_dir():
                    self._update_progress(2, "正在解压内置 ComfyUI 核心程序…", progress_cb)
                    core_zip = nodes_dir / CORE_ARCHIVE
                    if not core_zip.is_file():
                        raise RuntimeError(f"缺少内置 ComfyUI 核心包：{core_zip}")
                    expected_hash = str((packages.get(CORE_ARCHIVE) or {}).get("sha256") or "").lower()
                    if expected_hash and _sha256(core_zip) != expected_hash:
                        raise RuntimeError("内置 ComfyUI 核心压缩包 SHA-256 校验失败")
                    _extract_zip_safe(core_zip, comfy_root, strip_first=True)

                # 2. Python 3.11 Virtual Environment
                venv_dir = comfy_root / ".venv"
                py_bin = self.find_python(comfy_root)
                uv_bin: Path | None = None
                if not py_bin or not py_bin.is_file():
                    self._update_progress(3, "正在准备独立 Python 3.11 运行环境…", progress_cb)
                    host_py311 = self._find_host_python311()
                    if host_py311:
                        self._run_checked([*host_py311, "-m", "venv", str(venv_dir)], cancelled_cb=cancelled_cb)
                    else:
                        uv_bin = self._ensure_uv_binary()
                        self._run_checked(
                            [str(uv_bin), "venv", "--python", "3.11", "--seed", str(venv_dir)],
                            cancelled_cb=cancelled_cb,
                        )
                    py_bin = _venv_python_path(venv_dir)
                    if not py_bin.is_file():
                        raise RuntimeError(f"Python 虚拟环境创建失败：{py_bin}")

                def pip_install(args: list[str]) -> None:
                    nonlocal uv_bin
                    if uv_bin is None and shutil.which("uv"):
                        uv_bin = Path(shutil.which("uv") or "")
                    if uv_bin and uv_bin.is_file():
                        self._run_checked(
                            [str(uv_bin), "pip", "install", "--python", str(py_bin), *args],
                            cwd=comfy_root,
                            cancelled_cb=cancelled_cb,
                        )
                    else:
                        self._run_checked(
                            [str(py_bin), "-m", "pip", "install", *args],
                            cwd=comfy_root,
                            cancelled_cb=cancelled_cb,
                        )

                # 3. PyTorch & Core Requirements
                if not self._python_has_torch(py_bin):
                    accel = hw["accelerator"]
                    self._update_progress(4, f"正在安装 PyTorch 推理引擎（{accel.upper()}）…", progress_cb)
                    if accel == "cuda":
                        pip_install(
                            [
                                "torch==2.6.0",
                                "torchvision==0.21.0",
                                "torchaudio==2.6.0",
                                "--index-url",
                                "https://download.pytorch.org/whl/cu124",
                            ]
                        )
                    elif accel == "mps":
                        pip_install(["torch", "torchvision", "torchaudio"])
                    else:
                        pip_install(
                            [
                                "torch",
                                "torchvision",
                                "torchaudio",
                                "--index-url",
                                "https://download.pytorch.org/whl/cpu",
                            ]
                        )

                    req_txt = comfy_root / "requirements.txt"
                    if req_txt.is_file():
                        self._update_progress(6, "正在安装 ComfyUI 核心依赖包…", progress_cb)
                        pip_install(["-r", str(req_txt)])
                    if accel == "cuda":
                        try:
                            pip_install(["torchao==0.9.0"])
                        except Exception as exc:
                            logger.warning("Optional torchao install failed: %s", exc)

                # 4. Bundled Custom Nodes (Platform-filtered + On-Demand Class Matching)
                linux_cuda = hw["platform"] == "linux" and hw["accelerator"] == "cuda"
                custom_nodes_root = comfy_root / "custom_nodes"
                custom_nodes_root.mkdir(parents=True, exist_ok=True)
                for archive_name, folder_name in NODE_ARCHIVE_DIRS.items():
                    if archive_name == "ComfyUI-SolAttn_triton-842c4ea.zip" and not linux_cuda:
                        continue
                    pkg_meta = packages.get(archive_name) or {}
                    provides = set(pkg_meta.get("provides") or [])
                    if workflow_classes is not None and provides and not (provides & workflow_classes):
                        # Still install baseline VideoHelperSuite & audio-drive on initial bootstrap;
                        # when workflow_classes is passed, skip unrelated heavy nodes if already bootstrapped.
                        target_dir = custom_nodes_root / folder_name
                        if target_dir.is_dir():
                            continue
                    target_dir = custom_nodes_root / folder_name
                    archive_file = nodes_dir / archive_name
                    if target_dir.is_dir() or not archive_file.is_file():
                        continue
                    self._update_progress(8, f"正在配置自定义节点：{folder_name}…", progress_cb)
                    expected_hash = str(pkg_meta.get("sha256") or "").lower()
                    if expected_hash and _sha256(archive_file) != expected_hash:
                        raise RuntimeError(f"节点压缩包校验失败：{archive_name}")
                    _extract_zip_safe(archive_file, target_dir, strip_first=True)
                    node_req = target_dir / "requirements.txt"
                    if node_req.is_file() and node_req.read_text(encoding="utf-8", errors="ignore").strip():
                        pip_install(["-r", str(node_req)])
                    nodes_changed = True

                # 5. Sync Bundled Workflows
                wf_src = resource_root() / "workflows"
                if wf_src.is_dir():
                    wf_dst = comfy_root / "user" / "default" / "workflows"
                    wf_dst.mkdir(parents=True, exist_ok=True)
                    for wf_file in wf_src.glob("H3Studio_*.json"):
                        shutil.copy2(wf_file, wf_dst / wf_file.name)

                self._update_progress(10, "内置 ComfyUI 环境准备就绪", progress_cb)
                result = self.status(str(comfy_root))
                result["nodes_changed"] = nodes_changed
                return result
            except Exception as exc:
                with self._lock:
                    self._state["error"] = str(exc)
                    self._state["stage"] = "内置 ComfyUI 部署失败"
                raise
            finally:
                with self._lock:
                    self._state["installing"] = False
