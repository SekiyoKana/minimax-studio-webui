<div align="center">

<img src="assets/h3-studio-logo.png" alt="MiniMax H3 Studio" width="128" />

# MiniMax H3 Studio

MiniMax H3 联合音视频生成、内置 ComfyUI 托管与多端协同创作工作台

[![Version 1.0.0](https://img.shields.io/badge/Version-1.0.0-111827?style=flat-square)](#版本与历史归档)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![ComfyUI](https://img.shields.io/badge/ComfyUI-Built--in-222222?style=flat-square)](https://github.com/Comfy-Org/ComfyUI)
[![MiniMax H3](https://img.shields.io/badge/MiniMax-H3-DF4A32?style=flat-square)](https://huggingface.co/MiniMaxAI/MiniMax-H3)

[中文](README.md) | [English](README.en.md) | [Beta 归档文档](version/beta/README.md)

[核心特性](#核心特性) · [运行与功能展示](#运行与功能展示) · [快速安装与启动](#快速安装与启动) · [完整使用手册](#完整使用手册) · [内置工作流矩阵](#内置工作流矩阵) · [系统架构与数据目录](#系统架构与数据目录) · [版本与历史归档](#版本与历史归档)

</div>

MiniMax H3 Studio `1.0.0` 是面向 MiniMax H3 联合音视频生成、数字人音频驱动、图片/视频超分以及通用 ComfyUI / RunningHub 工作流的一体化创作平台，同时提供响应式网页工作台、HTTP API、macOS / Windows 桌面客户端与 Android 远程客户端。平台内置按需自动部署的 ComfyUI 运行时与多源断点续传模型管家，支持多账号独立空间隔离、局域网与 Tailscale 跨设备互联调度、持久化任务恢复与分用户存储清理。

![MiniMax H3 Studio 1.0.0 工作台](docs/images/h3-studio-overview.jpg)

> [!NOTE]
> **版本归档说明**：当前 `main` 分支为 **`1.0.0` 正式版**。原 Beta 阶段的完整代码已归档保存在 Git `beta` 分支；Beta 版本的原版 `README.md`、`AGENT.md` 及相关历史文档与截图均已封存至 [`version/beta/`](version/beta/) 目录备查。

> [!IMPORTANT]
> 仓库本身不包含大模型权重文件。首次运行本地生成任务或手动拉取模型前，请确认您符合 MiniMax H3、相关加速 LoRA、`10Eros-Max`、ComfyUI 及自定义节点的许可证条款。

---

## 核心特性

| 功能模块 | `1.0.0` 核心能力 |
|---|---|
| **全链路音视频生成** | 支持 **FL2VA**（首帧 / 首尾帧）与 **Ref2VA**（最多 9 图 + 3 视频 + 3 音频多模态参考），覆盖 **4 步 / 8 步 Turbo LoRA 加速**、原生 20 步基线、**H3 SA**（高分二阶段精修与最长 300 秒连续长视频自动拼接）、**VDN-H3**（8–50 步自适应 DMD / Stage-B）及双阶段潜空间放大 |
| **数字人与画质超分** | 内置人像 + 驱动音频口型同步的**数字人模式**；提供真人、动漫、3D 三类图片与视频 `2x` / `4x` 超分，并支持视频生成完成后**自动超分**与长视频显存自适应切片合成 |
| **私密模式 `10Eros-Max`** | 无痕私密模式升级为与普通 H3 4 步工作流一致的拓扑（同时支持 FL2VA 与 Ref2VA），主模型采用 `TenStrip/10Eros-Max`，根据当前 GPU 显存或统一内存自动匹配 `bf16` / `int8` / `w4a8-14gb` 档位并按需下载 |
| **内置 ComfyUI 与按需模型** | 无需手动预装 ComfyUI：需要时自动准备独立 Python 3.11 环境、解压内置核心与自定义节点、安装平台匹配的 PyTorch（CUDA / Apple Silicon MPS），并在任务执行前自动测速 `hf-mirror` / `ModelScope` / `HuggingFace` 断点续传拉取所需模型 |
| **多账号隔离与分用户清理** | 进入主页前弹出身份门禁：登录账户后**仅显示当前账户生成的内容**且文件严格仅自己可见；不登录进入则**仅可见无账户归属文件**。清理面板按用户分别统计**生成产物占用**与**参考文件缓存**，支持单独清理指定账户的缓存或产物 |
| **多端互联（LAN & Tailscale）** | 支持局域网 UDP 广播与 Tailscale 节点自动发现、6 位动态配对码双向互联、多地址故障自动切换、跨设备推理节点代理调度、“互联共享素材”专属目录与 HTTP `Range` 206 视频流式拖动播放 |
| **Android 自动发现客户端** | 手机与平板启动后自动探测局域网及 Tailscale 网络中的可用客户端；严格校验桌面端已开启**多端互联**且手机已通过 **6 位配对码**授权后自动直连工作台 |
| **多视图工作台与 Agent 接入** | 提供日间、极光夜间（Aurora）与跟随系统主题，支持对话、极简、宽屏宫格三种消息视图及多开浮动详情窗；内置公开 `/AGENT.md` 与 `/openapi.json` 供 AI Agent 调用 |

---

## 运行与功能展示

### 1. 日间工作台与夜间极光主题

| 日间创作工作台（1.0.0） | 夜间极光主题（Aurora） |
|---|---|
| ![日间工作台](docs/images/h3-studio-overview.jpg) | ![夜间工作台](docs/images/h3-studio-aurora.jpg) |

### 2. 多账号空间门禁与分用户存储/缓存清理

| 主页前置身份选择与登录/注册门禁 | 分用户产物占用与参考缓存独立清理 |
|---|---|
| ![多账号登录门禁](docs/images/h3-studio-accounts.jpg) | ![分用户存储与缓存清理](docs/images/h3-studio-storage.jpg) |

### 3. 内置 ComfyUI 节点托管与工作流中心

| 内置 ComfyUI 按需部署与多节点管理 | 内置 `H3Studio_` 预设与自定义工作流同步 |
|---|---|
| ![推理节点与内置 ComfyUI](docs/images/h3-studio-nodes.jpg) | ![工作流管理中心](docs/images/h3-studio-workflows.jpg) |

### 4. 多端互联自动发现、外观设置与实时运行监控

| 局域网 / Tailscale 自动发现与设备配对 | 外观主题与对话视图个性化设置 |
|---|---|
| ![多端互联与设备发现](docs/images/h3-studio-peering.jpg) | ![外观与视图设置](docs/images/h3-studio-skins.jpg) |

![实时运行日志与持久化任务队列](docs/images/h3-studio-ops.jpg)

---

## 快速安装与启动

### 方式一：桌面应用（推荐个人工作站使用）

桌面版封装了本地 Web 服务与原生窗口，内置 ComfyUI 托管能力开箱即用：

```bash
python3 -m venv .venv-desktop
source .venv-desktop/bin/activate   # Windows PowerShell: .\.venv-desktop\Scripts\Activate.ps1
pip install -r requirements-desktop.txt
python scripts/run_desktop.py
```

如需自行打包桌面安装包（Windows 生成 `dist/MiniMaxH3Studio`，macOS 生成 `.app` 与 `.dmg`）：

```bash
python scripts/build_desktop.py
```

### 方式二：Web 与 HTTP API 服务

适合团队服务器、工作站常驻或配合浏览器及 AI Agent 调用：

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements-api.txt

export H3_ROOT="$PWD"
export H3_PORT=8193
./run.sh
```

启动后在浏览器打开 `http://127.0.0.1:8193`。若当前机器暂无 GPU，可使用内置测试引擎体验完整界面与接口流程：

```bash
H3_FAKE_ENGINE=1 H3_ENGINE=fake ./run.sh
```

### 方式三：Android 远程客户端

`android/` 为轻量原生移动客户端（不在手机端安装 Python 或模型权重）。编译需 JDK 17+ 与 Android SDK Platform 34：

```bash
cd android
sh ./gradlew assembleDebug          # Windows: gradlew.bat assembleDebug
```

编译生成的安装包位于 `android/app/build/outputs/apk/debug/app-debug.apk`，侧载安装到手机或平板即可配合开启多端互联的桌面/服务端使用。

### 方式四：云 GPU 独立部署脚本

如需在 Linux 云 GPU 服务器一次性部署独立 ComfyUI + API 服务或独立配置外部 ComfyUI 目录：

```bash
# 一键安装独立 ComfyUI 环境与节点包
python3.11 scripts/install_minimax_comfyui.py --comfy-root /data/ComfyUI --model-profile auto --yes

# 或部署完整 systemd 服务栈
INSTALL_ROOT=/data/minimax-h3-stack PYTHON_BIN=python3.11 GPU_ID=0 bash scripts/install.sh
```

---

## 完整使用手册

### 第一步：选择访问身份与多账号隔离

首次打开工作台时，系统会弹出**选择访问身份**窗口（后续也可随时点击右上角账户胶囊切换）：

1. **注册 / 登录个人账户**：输入用户名与密码即可直接创建或登录本地账户（系统创建的第一个账户自动拥有**管理员**身份）。登录后：
   - 工作台对话流、左侧素材库、文件夹与自定义工作流**仅显示当前账户创建的内容**。
   - 每个已登录账户的生成产物与参考素材均处于独立隔离空间，其他账户与未登录访客均不可见，也不会通过多端互联对外共享。
2. **不登录直接进入**：点击「不登录，直接进入」，工作台将处于公共无账号模式，**仅显示无账户归属的文件**，看不到任何已登录账户的私有内容。

### 第二步：配置推理节点与内置 ComfyUI

点击右上角工具栏的 **「管理推理节点」** 图标：

1. **使用内置 ComfyUI（零配置）**：
   - 默认的本地节点（`Built-in ComfyUI`）在不填写外部启动路径时会自动启用内置托管模式。
   - 您可以点击节点卡片上的 **「一键准备环境」** 预先初始化，也可以**直接提交生成任务**——系统会在后台自动下载独立 Python 3.11、解压 `comfyui_nodes/` 核心与节点包、根据硬件安装 CUDA / MPS 版 PyTorch，并按当前工作流自动断点续传下载所需模型权重，全过程进度实时显示在任务卡片与运行日志中。
2. **接管已有本地 ComfyUI 或连接远程 GPU**：
   - 若本机已有现成 ComfyUI，编辑节点并在「本地启动路径」填入该 ComfyUI 根目录或 `main.py` 路径，即可在界面内一键启停并自动退出回收。
   - 若有局域网或云端 ComfyUI 服务器，点击 **「+ 新增节点」** 填入 `http://服务器IP:8188` 即可加入多节点并发调度池。
3. **接入 RunningHub 云端工作流**：
   - 新增节点时将提供方切换为 `RunningHub`，填入 API Key 与官方工作流或 AI App 链接，保存后系统会自动拉取远端动态参数表单、账户余额与单次计费统计。

### 第三步：视频、数字人与超分创作指南

在底部创作输入栏中选择工作流预设、画幅比例、分辨率、时长与步数，输入提示词即可提交：

1. **日常视频快速生成（推荐 4 步 / 8 步加速）**：
   - **文生视频 / 首尾帧控制（FL2VA）**：不上传图片，或上传 1 张首帧（或首帧 + 尾帧 2 张图片），选择 `FL2VA · 8-step LoRA`（画质与速度均衡）或 `FL2VA · 4-step LoRA`（极速出片）。
   - **多模态参考生成（Ref2VA）**：点击左侧回形针或直接拖拽最多 **9 张图片、3 段视频、3 段音频**到输入栏，点击 `@` 按钮可在提示词中精确插入 `<Picture 1>`、`<Video 1>`、`<Audio 1>` 引用标记，选择 `Ref2VA · 8-step LoRA` 或 `Ref2VA · 4-step LoRA`。
2. **超长视频与高规格采样**：
   - **H3 SA 长视频**：选择 `FL2VA · H3 SA` 或 `Ref2VA · H3 SA`，时长最高可设为 **300 秒**；超过 15 秒时引擎自动按合法帧网格分段推理、传递上下文潜变量并无缝裁切拼接。
   - **VDN-H3 与双阶段放大**：`VDN-H3` 支持 8–50 步灵活采样（8 步自动启用 DMD 检查点）；`双采 · Sigma + 潜空间放大` 适合需要潜空间 3D 细节强化的参考图任务。
3. **数字人音频驱动**：
   - 选择 `数字人 · 音频驱动` 预设，上传 **1 张人物正面/半身图 + 1 段驱动语音音频**，视频时长将自动严格对齐驱动音频长度并锁定口型同步。
4. **图片/视频超分与自动超分**：
   - 可直接在预设中选择 `图片超分` / `视频超分`（支持真人 `real`、动漫 `anime`、三维 `3d` 的 `2x` / `4x` 放大），或在「设置 → 模型」中开启 **生成后自动超分**，也可在任意已完成视频详情中一键发起超分。
5. **私密模式与 `10Eros-Max` 自动选档**：
   - 点击左上角品牌图标或输入无痕授权码进入**私密模式**后，工作流列表会解锁 `10Eros-Max` 4 步私密工作流（同时支持 FL2VA 与 Ref2VA）。
   - 在「设置 → 模型 → 私密模型规格」中默认保持 **自动判断** 即可：系统会按显存自动下载并加载 `bf16`（>=45 GiB）、`int8`（>=22 GiB）或 `w4a8-14gb`（14–16 GiB 显卡优化版），也可手动指定版本。私密任务不写入公共运行日志，到期自动销毁痕迹。

### 第四步：导入与管理自定义 ComfyUI 工作流

点击顶部工具栏 **「管理工作流」** 图标：

1. 内置的 16 套 `H3Studio_` 预设支持一键开启或隐藏在底部发送区的显示状态。
2. 点击右上角 **`+`** 按钮上传任意 ComfyUI **API 格式**（Save API Format）JSON 文件：
   - 配置通用参数映射（`prompt`、`width`、`height`、`ratio`、`megapixels`、`duration`、`steps`、`seed` 等）。
   - 配置参考素材绑定（支持固定输入映射，也支持 `ref_images` / `ref_videos` / `ref_audios` 动态槽位扩展）。
   - 指定包含 `filename_prefix` 的结果输出节点与目标 ComfyUI 节点，保存后系统自动同步并做哈希一致性校验。

### 第五步：多端互联与 Android 客户端自动连接

当您有多台电脑（例如轻薄本 + 台式 GPU 主机）或希望在手机/平板上随时查看与提交任务时：

1. **在宿主客户端开启多端互联**：
   - 点击顶部工具栏 **「多端互联」**（钥匙图标），打开 **「开启互联」** 开关。
   - 面板会自动识别并列出本机所有可用的 **局域网地址** 与 **Tailscale 虚拟局域网地址**（点击即可复制），同时显示每 30 秒自动刷新的 **6 位动态配对码**。
2. **两台电脑 Studio 之间互联**：
   - 在另一台电脑打开「多端互联」，右侧会自动扫描列出当前局域网或 Tailscale 内已开启互联的设备；点选目标设备并输入对方屏幕上的 6 位配对码即可建立双向连接。
   - 连接后可直接在发送区调用对方的 GPU 推理节点执行生成，或在左侧素材库点击 **「互联共享素材」** 浏览与流式播放对方公共空间共享的产物。
3. **Android 手机 / 平板连接与自动重连**：
   - 确保手机与宿主电脑处于同一 Wi-Fi 局域网，或双方均已登录同一 **Tailscale** 局域网，且宿主电脑已开启**多端互联**。
   - 首次在手机打开 App 时，列表会自动发现已开启互联的客户端，点击目标设备并输入电脑端显示的 **6 位配对码** 完成绑定。
   - 配对成功后，后续每次打开或切回 Android App，只要局域网或 Tailscale 内检测到该客户端在线且保持多端互联开启，**App 将在 1 秒内自动完成直连**进入工作台；若电脑端关闭互联或点击「撤销访问」，手机端权限即刻失效退回连接页。

### 第六步：素材库管理、分用户统计与缓存清理

1. **文件夹归类与多窗口预览**：
   - 左侧素材库支持新建单层文件夹、拖拽归类、批量移动、状态筛选与关键词搜索。
   - 点击任意任务卡片可打开浮动详情窗（支持同时开启多个窗口对比、自由拖拽、重命名产物、一键回填参数或将生成结果直接作为下一轮参考输入）。
2. **分用户占用查看与独立清理**：
   - 点击左侧素材库顶部的 **「管理本地素材」** 文件夹图标，顶部 **「各账户产物占用与文件缓存」** 面板会实时列出每个注册账户及未登录公共空间的：
     - 任务总数、**生成产物占用大小**（`data/outputs/`）与 **参考文件缓存占用大小**（`data/uploads/`）。
   - 支持针对任意单个用户点击 **「清理缓存」**（仅释放上传参考缓存，保留生成视频）、**「清理产物」** 或 **「全部清理」**：
     - 清理当前已登录账户自身或未归属公共文件只需二次确认。
     - 清理其他账户的文件时，系统会要求输入**该目标账户的密码**或**管理员密码**验证通过后方可执行，防止误删他人成果。
   - 下方同时提供按勾选批量删除本地产物及 **「清除 30 天前视频」** 预览清理工具。

---

## 内置工作流矩阵

所有内置工作流位于 [`workflows/`](workflows/) 并以 `H3Studio_` 前缀命名，首次启动自动同步至 `data/config.db`：

| 工作流文件 | 对应方案 | 说明 |
|---|---|---|
| `H3Studio_minimax_h3_fl2va_fp8_turbo_lora_4step_api.json` | FL2VA · 4-step LoRA | 首帧/首尾帧 4 步极速生成 |
| `H3Studio_minimax_h3_fl2va_fp8_turbo_lora_api.json` | FL2VA · 8-step LoRA | 首帧/首尾帧 8 步默认均衡方案 |
| `H3Studio_minimax_h3_fl2va_fp8_720p_15s_api.json` | 普通流 · 原生 H3 | FL2VA 原生 20 步基线采样 |
| `H3Studio_minimax_h3_fl2va_fp8_sa_api.json` | FL2VA · H3 SA | Sol-Attn 二阶段高分精修与超长视频拼接 |
| `H3Studio_minimax_h3_fl2va_vdn_api.json` | FL2VA · VDN-H3 | Video Delta Net 8–50 步采样 |
| `H3Studio_minimax_h3_ref2va_fp8_turbo_lora_4step_api.json` | Ref2VA · 4-step LoRA | 多模态参考 4 步极速生成 |
| `H3Studio_minimax_h3_ref2va_fp8_turbo_lora_api.json` | Ref2VA · 8-step LoRA | 多模态参考 8 步均衡方案 |
| `H3Studio_minimax_h3_ref2va_fp8_scaled_api.json` | Ref2VA · 原生 H3 | 多模态参考原生基线采样 |
| `H3Studio_minimax_h3_ref2va_fp8_sa_api.json` | Ref2VA · H3 SA | 多模态参考 Sol-Attn 高分与长视频方案 |
| `H3Studio_minimax_h3_ref2va_vdn_api.json` | Ref2VA · VDN-H3 | 多模态参考 Video Delta Net 采样 |
| `H3Studio_minimax_h3_ref2va_fp8_dual_sampling_upscale_api.json` | 双采 · Sigma + 潜空间放大 | 双阶段采样结合 3D Latent Upscaler |
| `H3Studio_minimax_h3_ref2va_fp8_digital_human_api.json` | 数字人 · 音频驱动 | 单张人像 + 驱动音频口型同步视频 |
| `H3Studio_minimax_h3_fl2va_fp8_nsfw_lora_api.json` | 私密模式 FL2VA · `10Eros-Max` | 仅无痕模式可见，4 步 `10Eros-Max` 首尾帧生成 |
| `H3Studio_minimax_h3_ref2va_fp8_nsfw_lora_api.json` | 私密模式 Ref2VA · `10Eros-Max` | 仅无痕模式可见，4 步 `10Eros-Max` 多参考生成 |
| `H3Studio_comfy_upscale_image_api.json` | 图片超分 | 真人 / 动漫 / 3D 图片 `2x`、`4x` 超分辨率 |
| `H3Studio_comfy_upscale_video_api.json` | 视频超分 | 真人 / 动漫 / 3D 视频自适应切片 `2x`、`4x` 超分 |

---

## 系统架构与数据目录

```mermaid
flowchart LR
    A["Web / 桌面 / Android / Agent"] --> B["身份与配对边界校验"]
    B --> C["FastAPI 任务与多账号空间隔离"]
    C --> D["JobStore 持久化队列"]
    D --> E{"节点与环境调度"}
    E --> F["内置 ComfyUI 自动部署 + 按需模型下载"]
    E --> G["外部 / 互联代理 ComfyUI"]
    E --> H["RunningHub 云端工作流"]
    F --> I["Checkpoint 恢复 · SSE 实时进度 · 首帧封面"]
    G --> I
    H --> I
    I --> J["分账户素材库 · 互联共享 · 分用户缓存清理"]
```

运行时所有用户配置、内置环境与生成文件均集中保存在 `data/` 目录（升级代码时保留 `data/` 即可完整继承账户、配置与历史素材）：

| 路径 | 存储内容 |
|---|---|
| `data/config.db` | 用户账户与会话、推理节点、各账户文件夹、工作流配置、通用设置及互联设备凭证 |
| `data/builtin-comfyui/` | 按需自动初始化的内置 ComfyUI 核心、独立 Python 3.11 环境、自定义节点与模型目录 |
| `data/jobs/` | 任务状态 JSON（含账户归属 `owner_user_id`）、运行日志与远端恢复 Checkpoint |
| `data/uploads/` | 各任务上传的参考图片、视频与音频缓存（支持在素材管理中按用户一键清理释放） |
| `data/outputs/` | 生成视频/图片产物、元数据 Sidecar 与视频首帧预览封面 |
| `data/local-comfy/` | 托管本地 ComfyUI 进程的滚动运行日志 |

### 项目目录结构

```text
app/                  FastAPI 主服务、多账号鉴权、内置 ComfyUI 引导、按需模型下载、多端互联与推理引擎
static/               中英文响应式前端界面与 Apple / Aurora 主题样式系统
workflows/            H3Studio_ 前缀的 16 套内置 ComfyUI API 工作流
comfyui_nodes/        内置固定版本 ComfyUI 核心与自定义节点压缩包及 SHA-256 清单
android/              支持 LAN / Tailscale 自动发现与配对码直连的 Android 客户端工程
scripts/              桌面端启动/打包、独立 ComfyUI 安装器、云端部署与演示数据脚本
docs/                 部署、运维、模型清单、工作流细节文档与界面运行截图
version/beta/         封存的 Beta 阶段历史 README、AGENT.md 及配套归档文档
tests/                API 契约、多账号隔离、多端互联、内置 ComfyUI 与工作流全量测试
AGENT.md              面向 AI Agent 的接口调用约定与 Skill 构建规范（运行后可通过 /AGENT.md 访问）
```

### 开发者与测试验证

服务启动后可访问 `/docs` 查看交互式 Swagger API 文档，访问 `/openapi.json` 获取机器可读接口定义，访问 `/AGENT.md` 获取 AI Agent 调用规范。本地回归测试命令：

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
python3 -m py_compile app/*.py desktop.py scripts/*.py
node --check static/app.js
git diff --check
```

---

## 版本与历史归档

- **当前正式版本**：`1.0.0`（对应 `main` 分支，`GET /health` 返回 `"version": "1.0.0"`）。
- **Beta 历史分支与封存文档**：
  - `1.0.0` 升级前的线上 Beta 版本完整源码已保存在 Git `beta` 分支。
  - Beta 阶段的原版说明文档与相关参考文件已完整封存于仓库 [`version/beta/`](version/beta/) 子目录：
    - [Beta 版 README（中文）](version/beta/README.md) · [Beta README (English)](version/beta/README.en.md)
    - [Beta 版 AGENT.md](version/beta/AGENT.md) · [Beta 版 AGENT_HOW_TO_INSTALL.md](version/beta/AGENT_HOW_TO_INSTALL.md)
    - [Beta 版配套技术文档与历史截图（`version/beta/docs/`）](version/beta/docs/)

## 延伸阅读与参考文档

- [AI Agent 接入与 Skill 规范](AGENT.md)
- [独立 ComfyUI 与云端节点安装指南](AGENT_HOW_TO_INSTALL.md)
- [云 GPU 部署指南](docs/DEPLOYMENT.md) · [运行与维护手册](docs/OPERATIONS.md) · [桌面应用说明](docs/DESKTOP.md)
- [模型清单与校验摘要](docs/MODELS.md) · [工作流节点说明](docs/WORKFLOWS.md) · [ComfyUI 节点包清单](comfyui_nodes/README.md)
- [安全说明](SECURITY.md) · [第三方开源项目与许可](THIRD_PARTY_NOTICES.md)
