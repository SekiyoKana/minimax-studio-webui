<div align="center">

<img src="assets/h3-studio-logo.png" alt="MiniMax H3 Studio" width="128" />

# MiniMax H3 Studio

Unified creative workstation for MiniMax H3 audio-video generation, Built-in ComfyUI, and multi-device collaboration

[![Version 1.0.0](https://img.shields.io/badge/Version-1.0.0-111827?style=flat-square)](#version--beta-archive)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![ComfyUI](https://img.shields.io/badge/ComfyUI-Built--in-222222?style=flat-square)](https://github.com/Comfy-Org/ComfyUI)
[![MiniMax H3](https://img.shields.io/badge/MiniMax-H3-DF4A32?style=flat-square)](https://huggingface.co/MiniMaxAI/MiniMax-H3)

[中文](README.md) | [English](README.en.md) | [Beta Archive](version/beta/README.en.md)

[Highlights](#highlights) · [Screenshots](#screenshots) · [Quick Start](#quick-start) · [User Manual](#user-manual) · [Built-in Workflows](#built-in-workflows) · [Architecture & Data](#architecture--data) · [Version & Beta Archive](#version--beta-archive)

</div>

MiniMax H3 Studio `1.0.0` provides an integrated web workstation, HTTP API, macOS / Windows desktop application, and Android remote client for MiniMax H3 joint audio-video generation, audio-driven digital human synthesis, image/video super-resolution, and custom ComfyUI / RunningHub workflows. It ships with an on-demand Built-in ComfyUI runtime and multi-mirror resumable model downloader, multi-account workspace isolation, LAN & Tailscale device peering, persistent checkpoint recovery, and per-user storage/cache cleanup.

![MiniMax H3 Studio 1.0.0 Workbench](docs/images/h3-studio-overview.jpg)

> [!NOTE]
> **Version & Beta Archive**: The `main` branch tracks the **`1.0.0` release**. The pre-`1.0.0` Beta source code is archived on the `beta` Git branch, and the historical Beta `README.md`, `AGENT.md`, and companion documentation are preserved under [`version/beta/`](version/beta/).

> [!IMPORTANT]
> Model weights are not bundled in this repository. Verify the license terms of MiniMax H3, acceleration LoRAs, `10Eros-Max`, ComfyUI, and custom nodes before downloading weights or deploying.

---

## Highlights

| Area | `1.0.0` Capability |
|---|---|
| **Joint Audio-Video Generation** | **FL2VA** (first / first-last frame) and **Ref2VA** (up to 9 images, 3 videos, and 3 audio references) across **4-step & 8-step Turbo LoRA**, native 20-step baseline, **H3 SA** (2-stage high-res refinement & up to 300s stitched long video), **VDN-H3** (8–50 steps), and dual-stage latent upscaling |
| **Digital Human & Upscaling** | Portrait + driving audio lip-synced **Digital Human** generation; `2x` / `4x` image & video super-resolution (`real`, `anime`, `3d`) with optional post-generation auto-upscale and VRAM-aware video tiling |
| **Private Mode (`10Eros-Max`)** | Incognito private mode uses the 4-step H3 topology (supporting both FL2VA and Ref2VA) powered by `TenStrip/10Eros-Max`, automatically selecting and downloading `bf16`, `int8`, or `w4a8-14gb` based on available VRAM / unified memory |
| **Built-in ComfyUI & Model Manager** | Zero manual ComfyUI setup required: automatically provisions a standalone Python 3.11 environment, bundled ComfyUI core + custom nodes, hardware-matched PyTorch (CUDA / Apple Silicon MPS), and on-demand resumable model downloads |
| **Multi-Account Isolation & Cleanup** | Pre-entry account gate: signed-in accounts see **only their own content** (strictly private); unlogged guests see **only unassigned files**. Local asset manager shows per-user output & reference-cache sizes with individual cleanup controls |
| **LAN & Tailscale Multi-Device Peering** | Automatic UDP broadcast & Tailscale discovery, 6-digit dynamic pairing codes, multi-URL failover, remote node proxy execution, dedicated "Shared Peer Assets" folder, and HTTP `Range` 206 video seeking |
| **Android Auto-Connect Client** | Automatically discovers and connects to paired Studio hosts on LAN or Tailscale, strictly requiring `sharing_enabled` on the host and prior 6-digit pairing authorization |

---

## Screenshots

| Day Workbench (`1.0.0`) | Night Aurora Theme |
|---|---|
| ![Day Workbench](docs/images/h3-studio-overview.jpg) | ![Night Aurora Workbench](docs/images/h3-studio-aurora.jpg) |

| Pre-Entry Multi-Account Gate | Per-User Storage & Cache Cleanup |
|---|---|
| ![Multi-Account Gate](docs/images/h3-studio-accounts.jpg) | ![Per-User Storage Cleanup](docs/images/h3-studio-storage.jpg) |

| Built-in ComfyUI & Node Manager | Built-in `H3Studio_` & Custom Workflows |
|---|---|
| ![Node Manager](docs/images/h3-studio-nodes.jpg) | ![Workflow Manager](docs/images/h3-studio-workflows.jpg) |

| LAN / Tailscale Peering & Discovery | Appearance & Layout Preferences |
|---|---|
| ![Multi-Device Peering](docs/images/h3-studio-peering.jpg) | ![Appearance Settings](docs/images/h3-studio-skins.jpg) |

![Live Runtime Logs & Persistent Queue](docs/images/h3-studio-ops.jpg)

---

## Quick Start

### 1. Desktop App (macOS & Windows)

```bash
python3 -m venv .venv-desktop
source .venv-desktop/bin/activate
pip install -r requirements-desktop.txt
python scripts/run_desktop.py
```

Package standalone desktop bundles (`dist/MiniMaxH3Studio` on Windows, `.app` / `.dmg` on macOS):

```bash
python scripts/build_desktop.py
```

### 2. Web & HTTP API Service

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements-api.txt

export H3_ROOT="$PWD"
export H3_PORT=8193
./run.sh
```

Run without a GPU using the built-in test engine:

```bash
H3_FAKE_ENGINE=1 H3_ENGINE=fake ./run.sh
```

### 3. Android Remote Client

Requires JDK 17+ and Android SDK Platform 34:

```bash
cd android
sh ./gradlew assembleDebug
```

The installable APK is generated at `android/app/build/outputs/apk/debug/app-debug.apk`.

---

## User Manual

1. **Account Sign-In & Workspace Isolation**: On entry, sign in or register a local account (the first registered account becomes an administrator) so all tasks, folders, and custom workflows stay strictly isolated to your account; or continue without signing in to view only unassigned public files.
2. **Built-in ComfyUI & Nodes**: Open **Inference Nodes** in the header. Leave the local launch path empty to use Built-in ComfyUI—either click **Prepare Environment** or simply submit a job to auto-install Python 3.11, ComfyUI core/nodes, PyTorch, and required weights on demand. External ComfyUI URLs and RunningHub endpoints can be added side by side.
3. **Creating Videos, Digital Humans & Upscales**: Pick `FL2VA · 8-step LoRA` or `FL2VA · 4-step LoRA` for text/first-last-frame generation, `Ref2VA` with `@` mention tags (`<Picture 1>`, `<Video 1>`, `<Audio 1>`) for multimodal references, `H3 SA` for up to 300s stitched long videos, `Digital Human` for portrait + driving audio, or unlock **Private Mode** for 4-step `10Eros-Max` generation with automatic VRAM tier selection.
4. **Custom ComfyUI Workflows**: Open **Workflows** -> **`+`** to import any ComfyUI API-format JSON, bind prompt/resolution/slot references and result node, and sync across target ComfyUI nodes.
5. **Multi-Device Peering & Android Auto-Connect**: Enable **Device Sharing** in the **Peering** dialog to advertise LAN and Tailscale addresses and display a rotating 6-digit pairing code. Pair another Studio workstation or the Android app once; afterwards, the Android app automatically reconnects whenever a paired host with sharing enabled is reachable on LAN or Tailscale.
6. **Per-User Storage & Cache Cleanup**: Open **Manage Local Assets** to inspect each user's (and unassigned) generated output size and reference-upload cache size, and clean cache, outputs, or both for individual users (cleaning another user's files requires their password or an admin password).

---

## Built-in Workflows

All 16 bundled `H3Studio_` workflows live under [`workflows/`](workflows/) and seed `data/config.db` automatically:

- `H3Studio_minimax_h3_fl2va_fp8_turbo_lora_4step_api.json` / `..._turbo_lora_api.json` — FL2VA 4-step & 8-step Turbo LoRA
- `H3Studio_minimax_h3_ref2va_fp8_turbo_lora_4step_api.json` / `..._turbo_lora_api.json` — Ref2VA 4-step & 8-step Turbo LoRA
- `H3Studio_minimax_h3_fl2va_fp8_720p_15s_api.json` / `H3Studio_minimax_h3_ref2va_fp8_scaled_api.json` — Native H3 baselines
- `H3Studio_minimax_h3_fl2va_fp8_sa_api.json` / `H3Studio_minimax_h3_ref2va_fp8_sa_api.json` — H3 SA Sol-Attn & long-video stitching
- `H3Studio_minimax_h3_fl2va_vdn_api.json` / `H3Studio_minimax_h3_ref2va_vdn_api.json` — VDN-H3 8–50 steps
- `H3Studio_minimax_h3_ref2va_fp8_dual_sampling_upscale_api.json` — Dual-stage sampling + 3D Latent Upscaler
- `H3Studio_minimax_h3_ref2va_fp8_digital_human_api.json` — Audio-driven Digital Human
- `H3Studio_minimax_h3_fl2va_fp8_nsfw_lora_api.json` / `H3Studio_minimax_h3_ref2va_fp8_nsfw_lora_api.json` — Private mode 4-step `10Eros-Max`
- `H3Studio_comfy_upscale_image_api.json` / `H3Studio_comfy_upscale_video_api.json` — Image & Video `2x` / `4x` super-resolution

---

## Architecture & Data

Runtime configuration, accounts, built-in ComfyUI, jobs, reference caches, and outputs are stored under `data/` (`data/config.db`, `data/builtin-comfyui/`, `data/jobs/`, `data/uploads/`, `data/outputs/`, `data/local-comfy/`). Visit `/docs` for Swagger UI, `/openapi.json` for OpenAPI schema, and `/AGENT.md` for AI Agent integration guidelines.

Validation suite:

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
python3 -m py_compile app/*.py desktop.py scripts/*.py
node --check static/app.js
git diff --check
```

---

## Version & Beta Archive

- **Current Release**: `1.0.0` (`main` branch).
- **Beta Branch & Archived Docs**:
  - Pre-`1.0.0` Beta source code is archived on the `beta` branch.
  - Pre-`1.0.0` Beta `README.md`, `README.en.md`, `AGENT.md`, `AGENT_HOW_TO_INSTALL.md`, and companion docs are sealed in [`version/beta/`](version/beta/).
