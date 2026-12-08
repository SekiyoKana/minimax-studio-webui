"""Cross-platform hardware, VRAM/unified-memory, disk, and resource-root helpers."""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

_HW_CACHE: tuple[float, dict[str, Any]] | None = None


def resource_root() -> Path:
    """Return bundled read-only asset root (PyInstaller _MEIPASS or repo root)."""
    frozen_root = getattr(sys, "_MEIPASS", None)
    if frozen_root:
        return Path(frozen_root).resolve()
    return Path(__file__).resolve().parents[1]


def platform_name() -> str:
    if sys.platform == "darwin":
        return "macos"
    if os.name == "nt":
        return "windows"
    return "linux"


def normalized_arch() -> str:
    raw = (platform.machine() or "").strip().lower()
    if raw in {"arm64", "aarch64"}:
        return "arm64"
    if raw in {"x86_64", "amd64"}:
        return "x86_64"
    return raw or "x86_64"


def detect_system_ram_mib() -> int:
    try:
        if sys.platform == "darwin":
            out = subprocess.check_output(
                ["sysctl", "-n", "hw.memsize"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            ).strip()
            return max(0, int(out) // (1024 * 1024))
        if os.name == "nt":
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemoryStatusEx()
            stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                return max(0, int(stat.ullTotalPhys) // (1024 * 1024))
        if hasattr(os, "sysconf"):
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if isinstance(pages, int) and isinstance(page_size, int) and pages > 0 and page_size > 0:
                return (pages * page_size) // (1024 * 1024)
    except Exception:
        pass
    return 0


def detect_nvidia_gpus() -> list[dict[str, Any]]:
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return []
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        output = subprocess.check_output(
            [
                nvidia_smi,
                "--query-gpu=index,name,memory.total,memory.free,driver_version",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
            creationflags=flags,
        )
    except Exception:
        return []
    visible_env = os.getenv("CUDA_VISIBLE_DEVICES", "").strip()
    allowed_indices: set[int] | None = None
    if visible_env and visible_env != "-1":
        parsed = set()
        for part in visible_env.split(","):
            token = part.strip()
            if token.isdigit():
                parsed.add(int(token))
        if parsed:
            allowed_indices = parsed
    elif visible_env == "-1":
        return []

    gpus: list[dict[str, Any]] = []
    for line in output.splitlines():
        parts = [segment.strip() for segment in line.split(",")]
        if len(parts) < 4:
            continue
        try:
            idx = int(parts[0])
            total_mib = int(float(parts[2]))
            free_mib = int(float(parts[3]))
        except ValueError:
            continue
        if allowed_indices is not None and idx not in allowed_indices:
            continue
        gpus.append(
            {
                "index": idx,
                "name": parts[1],
                "vram_total_mib": total_mib,
                "vram_free_mib": free_mib,
                "driver_version": parts[4] if len(parts) > 4 else "",
            }
        )
    return gpus


def detect_apple_silicon_name() -> str:
    if sys.platform != "darwin":
        return ""
    try:
        out = subprocess.check_output(
            ["sysctl", "-n", "machdep.cpu.brand_string"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).strip()
        return out
    except Exception:
        return "Apple Silicon" if normalized_arch() == "arm64" else "Intel Mac"


def select_eros_tier(effective_vram_mib: int, user_preference: str = "auto") -> str:
    pref = (user_preference or "auto").strip().lower()
    if pref in {"bf16", "int8", "w4a8-14gb"}:
        return pref
    if effective_vram_mib >= 46080:
        return "bf16"
    if effective_vram_mib >= 22528 or effective_vram_mib <= 0:
        return "int8"
    return "w4a8-14gb"


def detect_hardware(storage_path: Path | None = None) -> dict[str, Any]:
    global _HW_CACHE
    now = time.monotonic()
    if _HW_CACHE is not None and (now - _HW_CACHE[0]) < 15.0:
        cached = dict(_HW_CACHE[1])
        if storage_path is not None:
            try:
                target = storage_path
                while not target.exists() and target.parent != target:
                    target = target.parent
                usage = shutil.disk_usage(target)
                cached["disk_total_bytes"] = int(usage.total)
                cached["disk_free_bytes"] = int(usage.free)
            except OSError:
                pass
        return cached
    plat = platform_name()
    arch = normalized_arch()
    ram_mib = detect_system_ram_mib()
    gpus = detect_nvidia_gpus()

    if gpus:
        best = max(gpus, key=lambda item: int(item["vram_total_mib"]))
        accelerator = "cuda"
        gpu_name = str(best["name"])
        vram_total_mib = int(best["vram_total_mib"])
        vram_free_mib = int(best["vram_free_mib"])
        effective_vram_mib = vram_total_mib
    elif plat == "macos" and arch == "arm64":
        accelerator = "mps"
        gpu_name = detect_apple_silicon_name() or "Apple Silicon MPS"
        vram_total_mib = ram_mib
        # macOS Metal allows roughly 75% of unified memory for GPU allocations by default.
        effective_vram_mib = int(ram_mib * 0.75) if ram_mib > 0 else 16384
        vram_free_mib = effective_vram_mib
    else:
        accelerator = "cpu"
        gpu_name = detect_apple_silicon_name() if plat == "macos" else (platform.processor() or "CPU")
        vram_total_mib = 0
        vram_free_mib = 0
        effective_vram_mib = int(ram_mib * 0.5) if ram_mib > 0 else 16384

    disk_total = 0
    disk_free = 0
    probe_dir = storage_path or Path.cwd()
    try:
        target = probe_dir
        while not target.exists() and target.parent != target:
            target = target.parent
        usage = shutil.disk_usage(target)
        disk_total = int(usage.total)
        disk_free = int(usage.free)
    except OSError:
        pass

    comfy_extra_args = ["--max-upload-size", "2048"]
    if accelerator == "cuda":
        if 0 < vram_total_mib <= 26000:
            comfy_extra_args.extend(["--lowvram", "--reserve-vram", "4"])
    elif accelerator == "mps":
        comfy_extra_args.append("--force-fp16")
    else:
        comfy_extra_args.append("--cpu")

    result = {
        "platform": plat,
        "arch": arch,
        "accelerator": accelerator,
        "gpu_name": gpu_name,
        "gpus": gpus,
        "vram_total_mib": vram_total_mib,
        "vram_free_mib": vram_free_mib,
        "effective_vram_mib": effective_vram_mib,
        "system_ram_mib": ram_mib,
        "disk_total_bytes": disk_total,
        "disk_free_bytes": disk_free,
        "recommended_eros_tier": select_eros_tier(effective_vram_mib, "auto"),
        "recommended_comfy_args": comfy_extra_args,
    }
    _HW_CACHE = (now, dict(result))
    return result
