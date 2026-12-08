# 模型清单

[English](en/MODELS.md)

结构化清单位于 [`model-manifest.json`](../model-manifest.json)。1.0.0 版本内置 `ModelManager` 支持在任务执行前按需自动测速（`hf-mirror` / `ModelScope` / `HuggingFace`）、断点续传下载并校验 SHA-256。

## 核心模型

| 文件 | 大小 | SHA-256 | ModelScope 固定版本 | Hugging Face 固定版本 |
|---|---:|---|---|---|
| `minimax_h3_fl2va_pruned_fp8_scaled.safetensors` | 20,958,205,608 | `12944c1f7791637e7de12208aef04da82bd26b95271b1b47d817364315ade993` | [下载](https://modelscope.cn/models/Comfy-Org/MiniMax-H3/resolve/76ec60097dff950063c12c76e1cd895a238f144d/diffusion_models/minimax_h3_fl2va_pruned_fp8_scaled.safetensors) | [下载](https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/eb8a16107c595128b3a578f82d2ce2f75920c355/diffusion_models/minimax_h3_fl2va_pruned_fp8_scaled.safetensors) |
| `minimax_h3_ref2va_pruned_fp8_scaled.safetensors` | 20,958,205,608 | `f86f2f79ebd2d76eb8eeb46091e83982e6ff51d255747e7b16e92834b392b8e9` | [下载](https://modelscope.cn/models/Comfy-Org/MiniMax-H3/resolve/0eb85c07af38ed6e0388fcd94b196338845781d6/diffusion_models/minimax_h3_ref2va_pruned_fp8_scaled.safetensors) | [下载](https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/eb8a16107c595128b3a578f82d2ce2f75920c355/diffusion_models/minimax_h3_ref2va_pruned_fp8_scaled.safetensors) |
| `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` | 15,687,142,551 | `35a88d51044231fe332301d7a62aa81e3f2cba62febeb446e2c1e3e0ef76f2c6` | [下载](https://modelscope.cn/models/Comfy-Org/MiniMax-H3/resolve/160418ce87d04db418a33a0dbe904d5a2d774e3f/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors) | [下载](https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/eb8a16107c595128b3a578f82d2ce2f75920c355/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors) |
| `minimax_h3_audio_vae_fp32.safetensors` | 605,254,808 | `8e505d95dd1561d47abd43d4238fd40d9bb1ae9e147ed0a4cba778d76ae4db48` | [下载](https://modelscope.cn/models/Comfy-Org/MiniMax-H3/resolve/dcdcca14e93e72d8cba0b6312771cf0779e85cc1/vae/minimax_h3_audio_vae_fp32.safetensors) | [下载](https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/eb8a16107c595128b3a578f82d2ce2f75920c355/vae/minimax_h3_audio_vae_fp32.safetensors) |
| `minimax_h3_video_vae_fp16.safetensors` | 5,207,808,496 | `7c1f131492e7eddacaac9069a61b81bdd39de5cc96561e677c5eab1cdce5e522` | [下载](https://modelscope.cn/models/Comfy-Org/MiniMax-H3/resolve/76fce18cb387285747955c88756974596c9a5bb8/vae/minimax_h3_video_vae_fp16.safetensors) | [下载](https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/eb8a16107c595128b3a578f82d2ce2f75920c355/vae/minimax_h3_video_vae_fp16.safetensors) |

核心模型发布页：

1. [Comfy-Org MiniMax-H3 on ModelScope](https://modelscope.cn/models/Comfy-Org/MiniMax-H3)
2. [Comfy-Org MiniMax-H3 on Hugging Face](https://huggingface.co/Comfy-Org/MiniMax-H3)
3. [MiniMax H3 Community License Agreement](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE)

## Turbo LoRA

| 文件 | 大小 | SHA-256 | 下载 |
|---|---:|---|---|
| `minimax_h3_fl2v_turbo_8step_v1.1_768p_comfyui_bf16.safetensors` | 1,956,193,000 | `fb4c00361c94bad47f878d5e096c6cab2f45063b0968bd5756dcb7da6936f53e` | [Hugging Face 固定版本](https://huggingface.co/lightx2v/Minimax-h3-Turbo/resolve/30f485ed874aa44c8183348ad361c5eabad318da/minimax_h3_fl2v_turbo_8step_v1.1_768p_comfyui_bf16.safetensors) |
| `minimax_h3_ref2v_turbo_8step_v1.1_768p_comfyui_bf16.safetensors` | 1,956,193,000 | `e56863a7524e0300729cbb7b64cc8b548d90698c1abbf7d83898b0122fbe1e81` | [Hugging Face 固定版本](https://huggingface.co/lightx2v/Minimax-h3-Turbo/resolve/30f485ed874aa44c8183348ad361c5eabad318da/minimax_h3_ref2v_turbo_8step_v1.1_768p_comfyui_bf16.safetensors) |
| `minimax_h3_fl2v_turbo_4step_v1.3_768p_comfyui_bf16.safetensors` | 1,956,193,000 | `5f37e19c3496a885c9159bf19c2a2a7545a80041990159d516b51bb044711900` | [HF-Mirror / Hugging Face](https://hf-mirror.com/lightx2v/Minimax-h3-Turbo/resolve/main/minimax_h3_fl2v_turbo_4step_v1.3_768p_comfyui_bf16.safetensors) |
| `minimax_h3_ref2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors` | 1,956,193,000 | `08b90d56c4ff2a07c4996e595bc9913788864c4cfcf6b497d565fd6c1d31110b` | [HF-Mirror / Hugging Face](https://hf-mirror.com/lightx2v/Minimax-h3-Turbo/resolve/main/minimax_h3_ref2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors) |

作者资料：

1. [LightX2V MiniMax H3 Turbo LoRA 模型卡](https://huggingface.co/lightx2v/Minimax-h3-Turbo)
2. [ModelTC MiniMax H3 Turbo](https://github.com/ModelTC/Minimax-H3-Turbo)

LoRA 加速同时提供 8-step 与 4-step 工作流（FL2VA / Ref2VA 各一份）；LoRA 强度为 1.0，`res_multistep` 采样器配合视频偏移 6.0、音频偏移 3.0。

## 超分模型

远程 ComfyUI 当前检测到以下像素超分模型：

| 分类 | 2x | 4x |
|---|---|---|
| 真人 | `RealESRGAN_x2plus.pth` | `4x_foolhardy_Remacri.pth` |
| 动画 | `4x-AnimeSharp.pth`，结果缩放到 2x | `4x-AnimeSharp.pth` |
| 3D | `2xNomosUni_span_multijpg.pth` | `4x-UltraSharp.pth` |

远程模型目录还存在 `ltx-2.3-spatial-upscaler-x2-1.0.safetensors`、`ltx-2.3-spatial-upscaler-x2-1.1.safetensors` 和 `ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors`。这些文件可由 ComfyUI 的 `LatentUpscaleModelLoader` 识别，当前像素图像流使用的 `UpscaleModelLoader` 会返回 `UnsupportedModelError`。消融测试结果见 [`reports/ablation/upscale_ablation.md`](../reports/ablation/upscale_ablation.md)。

## 私密模式按需主模型（TenStrip/10Eros-Max）

私密模式使用与普通 H3 4 步工作流一致的拓扑，根据本机显存 / 统一内存自动选择档位并按需下载：

| 档位 | 文件 | 大小 | SHA-256 | 下载源 |
|---|---|---:|---|---|
| `bf16` (>=45 GiB) | `10Eros_Max_8stepTurbo_v1.0_hybrid.safetensors` | 38,022,740,514 | `86e4444a2cb7a61680778cc5005a7a78383431c154a2164709583882b1236120` | [HF-Mirror](https://hf-mirror.com/TenStrip/10Eros-Max/resolve/main/10Eros_Max_8stepTurbo_v1.0_hybrid.safetensors) |
| `int8` (>=22 GiB) | `10Eros_Max_8stepTurbo_v1.0_hybrid-int8_HQ.safetensors` | 19,532,333,962 | `bf1b15a5bd7d9d7009184775aa702c79a416b1d365a86464215ff00501b95793` | [HF-Mirror](https://hf-mirror.com/TenStrip/10Eros-Max/resolve/main/10Eros_Max_8stepTurbo_v1.0_hybrid-int8_HQ.safetensors) |
| `w4a8-14gb` (<22 GiB) | `10Eros_Max_h3_TURBO-hybrid_beta5_w4a8_14gb_optimized.safetensors` | 11,458,257,074 | `5f70f0cb5ab63c65e41200037b01972d18967c7df511262c6334a08172b5be5a` | [HF-Mirror](https://hf-mirror.com/TenStrip/10Eros-Max/resolve/main/10Eros_Max_h3_TURBO-hybrid_beta5_w4a8_14gb_optimized.safetensors) |

## 存储统计

普通 H3 核心与 8 步 LoRA 集合约 67.3 GB；4 步 LoRA、`10Eros-Max` 与超分权重均为按需拉取。
