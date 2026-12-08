# 工作流清单

## 工作流配置

服务启动时会把本目录中的内置工作流迁入 SQLite 的工作流配置表。前端和生成 API 使用 `workflow_id` 选择配置；用户也可以在网页工作流管理面板上传自己的 ComfyUI API JSON，或通过 `POST /api/v1/workflows` 创建自定义工作流。内置预设只能调整是否在生成区显示，自定义工作流支持修改、删除、下载和 `POST /api/v1/workflows/{workflow_id}/sync` 节点同步校验。

导入的文件必须是 ComfyUI 的 API 格式（节点 ID 映射到包含 `class_type` 和 `inputs` 的对象），不能直接使用 ComfyUI 编辑器导出的 UI 工作流格式。配置只保存工作流 JSON，不会把节点或模型安装到目标 ComfyUI。执行前请确认目标服务器已经包含该工作流引用的自定义节点、模型和相关资源，否则任务会在 ComfyUI 侧失败。通过远程互联节点时，还需要先把自定义配置导入目标设备。

[English](en/WORKFLOWS.md)

所有文件均为 ComfyUI API 格式 JSON，可直接提交给 `/prompt`。

基础节点和模型目录参考 [ComfyUI MiniMax H3 官方教程](https://docs.comfy.org/tutorials/partner-nodes/minimax/minimax-h3)。本目录中的 API 工作流加入了服务端动态参数、任务编号输出和 Turbo LoRA 节点。

| 文件 | 模型 | 方案 | SHA-256 |
|---|---|---|---|
| `H3Studio_minimax_h3_fl2va_fp8_720p_15s_api.json` | FL2VA FP8 Scaled | 普通流 | `b8fa94ef488d2b923e17562d79e23bde4bd997d2ec0d7ba158ece76d0b5a5b64` |
| `H3Studio_minimax_h3_ref2va_fp8_scaled_api.json` | Ref2VA FP8 Scaled | 普通流 | `dcd2db8828bb631abd6ff3707d545037047815dc54743d1fab2f98ac53749561` |
| `H3Studio_minimax_h3_fl2va_fp8_turbo_lora_api.json` | FL2VA FP8 Scaled + FL2VA 8-step v1.1 768p LoRA | `res_multistep`，8 步，视频偏移 6/音频偏移 3 | `bce319075406e69f241135a5beba03cd5c3524515dcae8d38f7eaf1464c4f5b0` |
| `H3Studio_minimax_h3_ref2va_fp8_turbo_lora_api.json` | Ref2VA FP8 Scaled + Ref2VA 8-step v1.1 768p LoRA | `res_multistep`，8 步，视频偏移 6/音频偏移 3 | `8100999f681895992d471e2f08c2c070b7c67fbf87e40f983968b88859829dcc` |
| `H3Studio_minimax_h3_fl2va_fp8_sa_api.json` | FL2VA FP8 + FL2VA 8-step v1.1 768p LoRA + Sol-Attn + Latent 3D Upscaler | H3 SA，双阶段 8 步 | `a34613e039da0674afdbea382ea6a8ff5b9bb92ffd986df7459eeb95126c9e87` |
| `H3Studio_minimax_h3_ref2va_fp8_sa_api.json` | Ref2VA FP8 + Ref2VA 8-step v1.1 768p LoRA + Sol-Attn + Latent 3D Upscaler | H3 SA，双阶段 8 步 | `f79d53fea723eb0f4fdde03efd4c212a73d1096084172c0259cec428efaa23ef` |
| `H3Studio_minimax_h3_fl2va_vdn_api.json` | FL2VA FP8 + VDN-H3 Video Delta Net | VDN-H3，8–50 步自动选择 stage | `42db673ea1927d17e43e0687017f1f33765e8d5da6446c74b717141314cfaa93` |
| `H3Studio_minimax_h3_ref2va_vdn_api.json` | Ref2VA FP8 + VDN-H3 Video Delta Net | VDN-H3，8–50 步自动选择 stage | `937d67a67c6c5d79b23a27650442e295559251eb6e8911c8ec6aa38628328919` |
| `H3Studio_minimax_h3_fl2va_fp8_turbo_lora_4step_api.json` | FL2VA FP8 + FL2VA 4-step v1.3 768p LoRA | `res_multistep`，4 步，视频偏移 6/音频偏移 3 | 按版本校验 |
| `H3Studio_minimax_h3_ref2va_fp8_turbo_lora_4step_api.json` | Ref2VA FP8 + Ref2VA 4-step v1.0 768p LoRA | `res_multistep`，4 步，视频偏移 6/音频偏移 3 | 按版本校验 |
| `H3Studio_minimax_h3_fl2va_fp8_nsfw_lora_api.json` | `TenStrip/10Eros-Max`（按显存自动匹配档位） | 私密模式 FL2VA 4 步 | 按版本校验 |
| `H3Studio_minimax_h3_ref2va_fp8_nsfw_lora_api.json` | `TenStrip/10Eros-Max`（按显存自动匹配档位） | 私密模式 Ref2VA 4 步 | 按版本校验 |
| `H3Studio_minimax_h3_ref2va_fp8_digital_human_api.json` | Ref2VA FP8 Scaled | 单图数字人音频驱动 | `829babe98437529714c4608185be9a63cd5db3ea09544d813a060b6e47138c06` |
| `H3Studio_comfy_upscale_image_api.json` | 分类图像超分模型 | 图片 2x 或 4x 超分 | `a56acaa19ebe865a9a3be9a03a8b06a7c93c37cbe366b48af090ef970e74517f` |
| `H3Studio_comfy_upscale_video_api.json` | 分类图像超分模型 + VideoHelperSuite | 视频逐帧 2x 或 4x 超分 | `9f566cab9e07ab8f28c444ebf7097a0bb6e029810fdc31027eb46a38ab7a997b` |

## 动态节点

API 在提交前修改以下节点：

| 节点 | 参数 |
|---|---|
| `92` | 输出文件前缀 |
| `124` | 采样步数 |
| `129` | 随机种子 |
| `136` | 提示词、宽度、高度、帧数和参考素材 |
| `137` | FL2VA 首帧 |
| `139` | FL2VA 可选尾帧 |
| `200+` | Ref2VA 动态图片、视频和音频加载节点 |

Turbo 工作流增加：

| 节点 | 类型 | 配置 |
|---|---|---|
| `123` | `KSamplerSelect` | `res_multistep` |
| `124` | `BasicScheduler` | `simple`，4 步或 8 步 |
| `142` | `LoraLoaderModelOnly` | FL2VA 或 Ref2VA 对应的 4-step / 8-step 768p LoRA，模型强度 1.0 |
| `143` | `MiniMaxH3SigmaShift` | 视频偏移 6.0，音频偏移 3.0 |

H3 SA 工作流增加低分辨率首阶段、Latent 3D 放大和高分辨率 Sol-Attn 二阶段。首阶段尺寸按目标尺寸的约三分之二计算，二阶段尺寸使用请求尺寸。`ref2va-fp8` 的图片、视频和音频参考在首阶段动态注入，首阶段输出的联合潜变量继续传入二阶段。

H3 SA 可调参数：`sa_tau`、`sa_start_percent`、`sa_end_percent`、`sa_min_tokens`、`sa_int8_qk`、`sa_int8_pv`、`sa_sink_conditioning`、`sa_morton`、`sa_morton_curve`、`sa_dense_blocks` 和 `sa_stage2_denoise`。默认值与远端 `SolAttnPatch` 节点签名一致，`steps` 固定为 8。

VDN-H3 工作流通过 `ApplyVDNH3` 注入 Video Delta Net 混合注意力。步数控件开放 8–50 步，默认 50 步：选择 8 步时自动使用 `stage-dmd-step-250` 并启用 turbo adapter，选择 9–50 步时自动使用 `stage-b-step-2000` 并关闭 turbo adapter。两种路径均使用 `merge` 和 `stream`。VDN-H3 与 Sol-Attn 节点不叠加，检查点放置于 `ComfyUI/models/vdn/`。

## 超分工作流

超分任务使用 `task_type=upscale`，输入一张图片或一段视频。`upscale_category` 支持 `real`、`anime`、`3d`，`upscale_scale` 支持 `2`、`4`。

普通视频生成可设置 `auto_upscale=true`，生成完成后在同一任务内部继续执行视频超分，任务结果直接返回超分视频。自动超分支持 `auto_upscale_category=real|anime|3d` 和 `auto_upscale_scale=2|4`，阶段状态会写入同一任务日志和 checkpoint。

| 分类 | 2x 模型 | 4x 模型 | 处理方式 |
|---|---|---|---|
| 真人 | `RealESRGAN_x2plus.pth` | `4x_foolhardy_Remacri.pth` | 直接按目标倍率输出 |
| 动画 | `4x-AnimeSharp.pth` | `4x-AnimeSharp.pth` | 2x 请求在 4x 模型结果上执行 0.5 倍 Lanczos 缩放 |
| 3D | `2xNomosUni_span_multijpg.pth` | `4x-UltraSharp.pth` | 直接按目标倍率输出 |

图片流使用 `LoadImage`、`UpscaleModelLoader`、`ImageUpscaleWithModel`、`ImageScaleBy` 和 `SaveImage`。视频流先依据目标 GPU 空闲显存、输入分辨率和倍率计算帧预算，再使用 FFmpeg 切分为多个片段。每个片段通过 `VHS_LoadVideo` 读取，使用 `ImageUpscaleWithModelBatched` 按单帧处理，经 `VHS_VideoCombine` 按源帧率合成为 MP4，并保留源音频。片段完成后由服务端再次合并为最终视频。

私密模式 `10Eros-Max` 工作流采用与普通 H3 4 步工作流一致的节点拓扑：主模型由 `UNETLoader`（节点 `127`）按显存档位加载 `10Eros-Max` Hybrid Turbo 权重，直接接入 `MiniMaxH3SigmaShift(6.0, 3.0)`（节点 `143`），默认 4 步采样。

数字人工作流增加：

| 节点 | 类型 | 配置 |
|---|---|---|
| `137` | `LoadImage` | 单张人物参考图像 |
| `171` | `LoadAudio` | 驱动音频，同时作为 Ref2VA 音频参考 |
| `172` | `VRGDG_MiniMaxH3AudioDrive` | 将源音频编码到联合潜变量并锁定音频去噪遮罩 |
| `130` | `CreateVideo` | 使用节点 `172` 返回的原始音频合成最终视频 |

## 自定义节点

Ref2VA 视频参考由 API 动态创建 `VHS_LoadVideo` 节点，因此需要 [ComfyUI-VideoHelperSuite](https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite)。固定版本源码包位于 [`comfyui_nodes/`](../comfyui_nodes/)。

LoRA 加速工作流使用 ComfyUI 内置的 LoRA 加载器和采样节点，无需 Turbo 自定义节点。8-step 使用 v1.1，FL2VA 与 Ref2VA 各一份。

数字人工作流需要 `VRGDG_MiniMaxH3AudioDrive`。仓库中的最小节点包只包含该节点及上游许可说明。服务端通过 `ffprobe` 读取驱动音频时长，当前 API 工作流不依赖 ComfyUI-SoundFlow 或 `SoundFlow_GetLength`。

## 参数限制

| 参数 | 范围 |
|---|---|
| 普通 H3、双采、8-step 时长 | 1 至 15 秒 |
| H3 SA 时长 | 1 至 300 秒，超过单段上限时自动拼接 |
| VDN-H3 时长 | 1 至 15 秒 |
| 步数 | 普通流与 LoRA 加速均为 4 至 50；LoRA 加速默认 8 步，可自行修改 |
| 宽高 | 32 的倍数，最小边不低于 352 |
| FL2VA 素材 | 1 至 2 张图片 |
| Ref2VA 图片 | 最多 9 张 |
| Ref2VA 视频 | 最多 3 段，每段 1 至 15 秒 |
| Ref2VA 音频 | 最多 3 段，每段 1 至 15 秒 |
| 数字人素材 | 1 张人物图片和 1 段 1 至 15 秒驱动音频 |
| 数字人步数 | 固定 20 |
| 私密模式 `10Eros-Max` | 4 步（范围 4 至 50），支持 FL2VA 与 Ref2VA |

H3 SA 支持 1 至 300 秒。超过单段 H3 时长上限时，服务自动按合法帧网格分段，使用固定的 22 帧音视频上下文连续生成，裁切重复帧并合并为一个 MP4。Sol-Attn 和二阶段精修参数使用服务端验证默认值。

VDN-H3 当前按单段 1 至 15 秒执行，线性分支状态覆盖长时序注意力。步数可在 8–50 之间调整，默认 50 步。8 步使用 `stage-dmd-step-250`，其余步数使用 `stage-b-step-2000`。官方检查点目录结构保持不变。
