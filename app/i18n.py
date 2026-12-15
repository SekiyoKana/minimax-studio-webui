"""Locale-aware API error messages.

The backend historically raises Chinese ``HTTPException`` details directly.
This module keeps those messages as the source of truth and translates them
for clients that send ``Accept-Language: en``.
"""

from __future__ import annotations

import re

ENGLISH_ERRORS: dict[str, str] = {
    "8-step LoRA 加速模式固定使用 8 步": "8-step LoRA acceleration uses exactly 8 steps",
    "AGENT.md 暂不可用": "AGENT.md is temporarily unavailable",
    "Base URL 必须是有效的 HTTP(S) 地址": "Base URL must be a valid HTTP(S) address",
    "FL2VA 仅支持 1 张首帧，或首帧/尾帧两张图片": "FL2VA supports one first frame, or a first and last frame pair",
    "H3 NSFW 模式仅支持 FL2VA FP8 或 Ref2VA FP8": "H3 NSFW mode only supports FL2VA FP8 or Ref2VA FP8",
    "H3 NSFW 模式仅支持 Ref2VA FP8": "H3 NSFW mode only supports Ref2VA FP8",
    "H3 NSFW 模式仅限无痕模式": "H3 NSFW mode is only available in incognito mode",
    "H3 SA tau 范围为 0–4": "H3 SA tau must be between 0 and 4",
    "H3 SA 二阶段 denoise 范围为 0–1": "H3 SA stage-2 denoise must be between 0 and 1",
    "H3 SA 仅支持 FL2VA FP8 或 Ref2VA FP8": "H3 SA only supports FL2VA FP8 or Ref2VA FP8",
    "H3 SA 加速起止比例必须满足 0 ≤ start < end ≤ 1": "H3 SA acceleration must satisfy 0 ≤ start < end ≤ 1",
    "H3 SA 参数必须为有限数值": "H3 SA parameters must be finite numbers",
    "H3 SA 固定使用 8 步 LoRA 采样": "H3 SA uses exactly 8 LoRA sampling steps",
    "H3 SA 最小 token 数范围为 0–1048576": "H3 SA minimum tokens must be between 0 and 1048576",
    "Ref2VA 最多支持 9 张图片、3 段视频和 3 段音频": "Ref2VA supports up to 9 images, 3 videos, and 3 audio files",
    "RunningHub 工作流参数定义不可用": "RunningHub workflow parameter definitions are unavailable",
    "RunningHub 工作流参数识别失败": "Could not identify the RunningHub workflow parameters",
    "RunningHub 工作流未返回参数定义": "The RunningHub workflow returned no parameter definitions",
    "RunningHub 端点工作流已关闭": "RunningHub endpoint workflows are disabled",
    "VDN-H3 仅支持 FL2VA FP8 或 Ref2VA FP8": "VDN-H3 only supports FL2VA FP8 or Ref2VA FP8",
    "VDN-H3 步数范围为 8–50": "VDN-H3 steps must be between 8 and 50",
    "reference_manifest 必须是数组": "reference_manifest must be an array",
    "reference_manifest 的每一项必须是对象": "Each reference_manifest item must be an object",
    "runninghub_parameters 必须是对象": "runninghub_parameters must be an object",
    "不支持的执行方案": "Unsupported execution mode",
    "不支持的模型规格": "Unsupported model variant",
    "ComfyUI 启动命令不能为空": "The ComfyUI launch command cannot be empty",
    "ComfyUI 启动命令长度必须为 1 至 2000 个字符，且不能包含换行": "The ComfyUI launch command must be 1 to 2000 characters and cannot contain newlines",
    "互联设备不存在": "Paired device not found",
    "互联设备授权无效": "Invalid paired-device authorization",
    "仅已完成且存在产物的任务支持重命名": "Only completed tasks with outputs can be renamed",
    "任务不存在": "Task not found",
    "任务尚未完成": "The task has not finished",
    "任务已结束，无法取消": "The task has already ended and cannot be cancelled",
    "任务结束后才能重新生成": "Wait for the task to finish before regenerating",
    "共享产物已不存在": "The shared output no longer exists",
    "共享任务不存在": "Shared task not found",
    "共享素材不存在": "Shared asset not found",
    "内置预设不存在": "Built-in preset not found",
    "内置预设不能删除": "Built-in presets cannot be deleted",
    "内置预设仅允许修改生成区显示状态": "Only the composer visibility of a built-in preset can be changed",
    "内置预设无需同步": "Built-in presets do not need syncing",
    "加密产物文件已不存在": "The encrypted output file no longer exists",
    "加密产物格式无效": "Invalid encrypted output format",
    "加密素材不存在": "Encrypted asset not found",
    "原任务参考文件不完整": "The original task's reference files are incomplete",
    "原任务参考文件已不存在": "The original task's reference files no longer exist",
    "原任务参考文件路径无效": "The original task's reference file path is invalid",
    "原任务指定的推理节点不存在": "The original task's inference node no longer exists",
    "原任务指定节点的类型已变更": "The original task's node type has changed",
    "原任务的 RunningHub 工作流当前不可用": "The original task's RunningHub workflow is currently unavailable",
    "原任务目标节点不在工作流快照中": "The original task's target node is not in the workflow snapshot",
    "原任务绑定的 RunningHub 工作流已变更": "The RunningHub workflow bound to the original task has changed",
    "参数格式不正确": "Invalid parameter format",
    "参考素材不存在": "Reference file not found",
    "参考素材已不存在": "The reference file no longer exists",
    "双采工作流仅支持 Ref2VA FP8": "Dual sampling only supports Ref2VA FP8",
    "双采工作流时长范围为 1–15 秒": "Dual sampling duration must be between 1 and 15 seconds",
    "双采工作流最多支持 9 张图片参考": "Dual sampling supports up to 9 image references",
    "双采工作流采样步数范围为 4–50": "Dual sampling steps must be between 4 and 50",
    "双采工作流需要至少一张图片参考": "Dual sampling requires at least one image reference",
    "只有排队中的任务可以修改生成参数": "Only queued tasks can change generation parameters",
    "只能同步到工作流已配置的目标节点": "Sync only to the target nodes configured by the workflow",
    "同名文件已存在": "A file with the same name already exists",
    "图片超分预设需要一张图片": "The image upscale preset requires one image",
    "宽度和高度必须大于 0": "Width and height must be greater than 0",
    "宽高必须是 32 的倍数，且不低于 352×352": "Width and height must be multiples of 32 and at least 352×352",
    "工作流不存在": "Workflow not found",
    "工作流没有已同步且在线的 ComfyUI 节点": "The workflow has no synced online ComfyUI node",
    "工作流没有配置目标 ComfyUI 节点": "The workflow has no target ComfyUI node configured",
    "当前任务类型不支持生成后自动超分": "Automatic upscaling is not supported for this task type",
    "当前没有可用推理节点，请添加推理节点": "No inference node is available; add one first",
    "所属设备密钥已失效": "The device key is no longer valid",
    "所选节点尚未确认该工作流副本": "The selected node has not confirmed this workflow copy",
    "指定的推理节点不存在": "The specified inference node does not exist",
    "指定节点尚未同步该自定义工作流": "The selected node has not synced this custom workflow",
    "指定节点未包含在原工作流快照的目标节点中": "The selected node is not among the original workflow snapshot's target nodes",
    "授权码不正确": "Incorrect access code",
    "推理节点不存在": "Inference node not found",
    "提示词不能超过 12000 个字符": "Prompt cannot exceed 12,000 characters",
    "提示词优化的 H3 时长范围为 1–15 秒": "H3 prompt optimization duration must be between 1 and 15 seconds",
    "提示词至少需要 8 个字符": "Prompt must be at least 8 characters",
    "数字人模式仅支持 Ref2VA FP8": "Digital human mode only supports Ref2VA FP8",
    "数字人模式固定使用 20 步": "Digital human mode uses exactly 20 steps",
    "数字人模式需要上传 1 张人物图片和 1 段驱动音频": "Digital human mode requires one portrait and one driving audio file",
    "文件名不能为空": "File name cannot be empty",
    "文件名无有效字符": "File name contains no valid characters",
    "文件夹包含进行中任务，请先取消或等待任务结束": "The folder contains active tasks; cancel or wait for them first",
    "文件夹包含非本机创建的素材，无法删除": "The folder contains assets not created on this device and cannot be deleted",
    "文件被加密，请先输入所属设备密钥": "The file is encrypted; enter the owning device key first",
    "无效的 API Key": "Invalid API Key",
    "无权删除该共享任务": "You cannot delete this shared task",
    "无权操作该共享任务": "You cannot modify this shared task",
    "无痕任务不支持文件夹": "Incognito tasks do not support folders",
    "无痕模式授权已失效": "Incognito authorization has expired",
    "时长必须大于 0": "Duration must be greater than 0",
    "普通 H3 提示词优化的时长范围为 1–15 秒": "Standard H3 prompt optimization duration must be between 1 and 15 seconds",
    "本机互联功能未开启": "Device sharing is not enabled on this device",
    "本机互联密钥已失效": "The local pairing key has expired",
    "本机素材不存在": "Local asset not found",
    "歌词不能超过 12000 个字符": "Lyrics cannot exceed 12,000 characters",
    "步数必须大于 0": "Steps must be greater than 0",
    "生成产物不存在": "Generated output not found",
    "目标 ComfyUI 节点不能重复": "Target ComfyUI nodes cannot be duplicated",
    "素材数量与 reference_manifest 不一致": "Asset count does not match reference_manifest",
    "素材文件夹不存在": "Asset folder not found",
    "素材顺序或类型与 reference_manifest 不一致": "Asset order or type does not match reference_manifest",
    "结果文件已不存在": "The result file no longer exists",
    "自动调度已排除 RunningHub 节点，请手动选择 RunningHub 节点": "Auto scheduling excludes RunningHub nodes; select a RunningHub node manually",
    "自动超分参数无效": "Invalid automatic upscale parameters",
    "自动超分没有可用的 ComfyUI 节点": "Automatic upscale has no available ComfyUI node",
    "自动超分需要使用 ComfyUI 节点": "Automatic upscale requires a ComfyUI node",
    "自定义 ComfyUI 工作流不能提交到互联代理节点": "A custom ComfyUI workflow cannot be submitted to a paired proxy node",
    "自定义 ComfyUI 工作流需要 ComfyUI 节点": "A custom ComfyUI workflow requires a ComfyUI node",
    "自定义工作流不能用于超分任务": "A custom workflow cannot be used for upscaling",
    "自定义工作流暂不支持自动超分": "Custom workflows do not support automatic upscaling yet",
    "自定义工作流没有配置目标 ComfyUI 节点": "The custom workflow has no target ComfyUI node configured",
    "至少需要一份参考素材": "At least one reference file is required",
    "节点正在执行任务或存在定向排队任务": "The node is running a task or has a targeted queued task",
    "视频封面不存在": "Video cover not found",
    "视频超分预设需要一段视频": "The video upscale preset requires one video",
    "该工作流仅在私密模式中可用": "This workflow is only available in incognito mode",
    "该工作流仅能在私密模式中重新生成": "This workflow can only be regenerated in incognito mode",
    "该资产已删除": "This asset has been deleted",
    "请先取消任务，任务结束后再删除": "Cancel the task and wait for it to finish before deleting",
    "请先开启本机互联功能": "Enable device sharing first",
    "请选择与原任务工作流匹配的 RunningHub 节点": "Select a RunningHub node that matches the original task's workflow",
    "超分任务需要上传 1 张图片或 1 段视频": "Upscaling requires one image or one video",
    "超分任务需要使用 ComfyUI 节点": "Upscaling requires a ComfyUI node",
    "超分倍率必须为 2 或 4": "Upscale scale must be 2 or 4",
    "超分分类必须为 real、anime 或 3d": "Upscale category must be real, anime, or 3d",
    "远程代理节点不存在": "Remote proxy node not found",
    "远程代理节点标识缺失": "The remote proxy node identifier is missing",
    "远程代理记录已不存在": "The remote proxy record no longer exists",
    "远程任务无法取消": "A remote task cannot be cancelled",
    "远程记录密钥不匹配": "Remote records key does not match",
    "远端素材不存在": "Remote asset not found",
    "远端素材保持只读": "Remote assets are read-only",
    "远端设备未开启互联功能": "The remote device has not enabled sharing",
    "远端设备返回的互联信息无效": "The remote device returned invalid sharing information",
    "采样步数范围为 4–50": "Steps must be between 4 and 50",
    "随机种子超出范围": "Random seed is out of range",
    "不能与当前设备自身配对": "Cannot pair with this device itself",
    "配对尝试过于频繁，请稍后再试": "Too many pairing attempts; try again shortly",
    "该用户名已被注册": "This username is already taken",
    "用户名或密码错误": "Incorrect username or password",
    "请输入用户名和密码": "Enter both username and password",
    "请输入该账户或管理员密码以确认清理": "Enter this account's password or an admin password to confirm cleanup",
    "清理该账户产物需要输入该账户或管理员密码": "Enter this account's password or an admin password to clean up their files",
    "未知模型 ID": "Unknown model ID",
    "私密模型仅在无痕模式中可下载": "Private models can only be downloaded in incognito mode",
    "不能与本机自身进行互联配对": "Cannot pair this device with itself",
    "仅允许局域网或 Tailscale 设备发现": "Only LAN or Tailscale devices may discover this host",
    "仅允许局域网或 Tailscale 设备配对": "Only LAN or Tailscale devices may pair with this host",
    "无痕任务仅支持在本机推理节点执行": "Incognito tasks can only run on local inference nodes",
    "桌面应用仅允许本机或已配对互联设备访问": "Desktop mode only allows local access or paired devices",
    "桌面应用仅允许本机访问普通接口": "Desktop mode only allows local access to standard endpoints",
    "用户名需为 2 至 40 个字符（支持中英文、数字、下划线、点与连字符）": "Username must be 2 to 40 characters (letters, digits, underscores, dots, and hyphens)",
    "密码长度必须为 4 至 128 个字符": "Password must be 4 to 128 characters",
    "清理范围无效": "Invalid cleanup scope",
    "文件夹名称长度必须为 1 至 80 个字符": "Folder name must be 1 to 80 characters",
    "文件夹名称已存在": "A folder with this name already exists",
    "本机名称长度必须为 1 至 80 个字符": "Device name must be 1 to 80 characters",
    "互联断开策略无效": "Invalid disconnect policy",
    "私密模型版本配置无效": "Invalid private model tier setting",
    "加密密钥长度必须为 8 至 256 个字符": "Encryption key must be 8 to 256 characters",
    "AI 服务配置长度超出限制": "AI service configuration exceeds length limit",
    "API Key 长度不能超过 2000 个字符": "API Key cannot exceed 2000 characters",
    "互联设备 ID 无效": "Invalid paired device ID",
    "必须填写 RunningHub 官方 HTTPS 地址": "Enter an official RunningHub HTTPS URL",
    "RunningHub 地址中未找到可识别的工作流或 AI 应用 ID": "Could not find a valid workflow or AI App ID in the RunningHub URL",
    "节点 ID 只能包含字母、数字、点、下划线和连字符": "Node ID can only contain letters, digits, dots, underscores, and hyphens",
    "auto 是保留节点 ID": "'auto' is a reserved node ID",
    "节点名称长度必须为 1 至 120 个字符": "Node name must be 1 to 120 characters",
    "节点类型必须为 comfyui 或 runninghub": "Node provider must be comfyui or runninghub",
    "RunningHub API 节点必须填写 API Key": "A RunningHub API node requires an API Key",
    "RunningHub API 节点必须填写工作流或 AI 应用地址": "A RunningHub API node requires a workflow or AI App URL",
    "RunningHub API 最大并发数必须为 1 至 64": "Maximum RunningHub API concurrency must be between 1 and 64",
    "ComfyUI 启动路径不能超过 1000 个字符": "ComfyUI launch path cannot exceed 1000 characters",
    "API 地址必须是有效的 HTTP(S) URL": "API URL must be a valid HTTP(S) URL",
    "节点 ID 已存在": "Node ID already exists",
    "互联地址必须是有效的 HTTP(S) 地址": "Peer URL must be a valid HTTP(S) URL",
    "互联地址不能包含账号、查询参数或片段": "Peer URL cannot contain credentials, query parameters, or fragments",
    "互联地址只能包含主机和端口": "Peer URL must contain only host and port",
    "互联地址必须指向局域网、回环或 Tailscale 地址": "Peer URL must point to a LAN, loopback, or Tailscale address",
    "互联地址无法解析": "Could not resolve peer URL",
    "远端设备拒绝了互联请求": "The remote device rejected the pairing request",
    "远端设备地址不可用": "Remote device address is unavailable",
    "远端素材不可用": "Remote asset is unavailable",
    "远端返回数据格式无效": "Invalid response format from remote device",
    "无法连接远端设备": "Could not connect to the remote device",
    "无痕模式任务不支持提交到远程互联节点": "Incognito tasks cannot be submitted to remote paired nodes",
    "实验性功能「绑定本地 ComfyUI 服务」未开启": "Experimental feature 'Bind local ComfyUI service' is disabled",
    "仅本机 ComfyUI 节点支持本地启动和关闭": "Only local ComfyUI nodes can be started or stopped locally",
    "仅本机环境的 ComfyUI 节点支持接管": "Only local ComfyUI nodes can be managed",
    "目标节点必须为数组": "Target nodes must be an array",
    "至少选择一个 ComfyUI 节点，最多选择 32 个": "Select between 1 and 32 ComfyUI nodes",
    "ComfyUI 节点不能重复": "ComfyUI nodes cannot be duplicated",
    "目标 ComfyUI 节点不存在或已删除": "Target ComfyUI node does not exist or was deleted",
    "节点已删除，远端副本未清理": "Node was deleted; remote copy was not cleaned up",
    "未配置 ComfyUI 启动路径，请先在节点编辑中填写 ComfyUI 目录或 main.py 路径": "ComfyUI launch path is not configured; enter the ComfyUI folder or main.py path in the node editor first",
    "应用正在退出，已取消启动本地 ComfyUI": "Application is shutting down; cancelled local ComfyUI startup",
    "该 ComfyUI 不是由本应用启动的，无法从应用内关闭，请手动关闭后重试": "This ComfyUI instance was started externally and cannot be stopped from Studio; stop it manually and retry",
    "没有找到可用的 Python 环境：节点目录下未发现私有环境（venv/.venv/env），也没有找到全局 Python。请安装 Python 或在节点目录创建虚拟环境": "No usable Python runtime found: neither a private environment (venv/.venv/env) nor a global Python installation was detected",
    "内置 ComfyUI 核心压缩包 SHA-256 校验失败": "Built-in ComfyUI core archive SHA-256 checksum mismatch",
    "工作流名称长度必须为 1 至 120 个字符": "Workflow name must be 1 to 120 characters",
    "工作流 JSON 必须是非空 ComfyUI API 格式对象": "Workflow JSON must be a non-empty ComfyUI API-format object",
    "工作流 JSON 包含无法保存的值": "Workflow JSON contains values that cannot be saved",
    "工作流 JSON 不能超过 5 MB": "Workflow JSON cannot exceed 5 MB",
    "工作流节点格式无效": "Invalid workflow node format",
    "通用字段映射包含不支持的字段": "Common field mappings contain unsupported fields",
    "静态输入必须是节点 ID 到 inputs 的对象": "Static inputs must map node IDs to inputs objects",
    "参考素材映射最多支持 45 项": "Up to 45 reference mappings are supported",
    "参考素材映射格式无效": "Invalid reference mapping format",
    "参考素材映射需要 image、video 或 audio 类型及 1 至 15 的序号": "Reference mappings require image, video, or audio and an index from 1 to 15",
    "结果节点不存在": "Result node does not exist",
    "结果媒体类型必须为 image、video 或 audio": "Result media type must be image, video, or audio",
    "结果节点需要包含 filename_prefix 输入": "Result node must include a filename_prefix input",
    "结果节点 filename_prefix 不能使用连接输入": "Result node filename_prefix cannot be a linked input",
    "filename_prefix 由系统生成，不能配置其他映射": "filename_prefix is system-generated and cannot be mapped",
    "內置预设仅允许修改生成区显示状态": "Only the composer visibility of a built-in preset can be changed",
    "推理节点配置已变更": "Inference node configuration changed",
    "自定义工作流 ID 格式无效": "Invalid custom workflow ID format",
    "仅支持同步自定义工作流": "Only custom workflows can be synced",
    "自定义 ComfyUI 工作流不能同步到 RunningHub 节点": "Custom ComfyUI workflows cannot be synced to RunningHub nodes",
    "ComfyUI 服务器副本校验失败，内容哈希不一致": "ComfyUI server workflow verification failed: hash mismatch",
    "RunningHub AI 应用未返回输入参数定义": "RunningHub AI App returned no input parameter definitions",
    "RunningHub AI 应用参数定义为空": "RunningHub AI App parameter definitions are empty",
    "RunningHub 工作流未包含可识别的输入参数": "RunningHub workflow contains no recognizable input parameters",
    "RunningHub 参数必须是对象": "RunningHub parameters must be an object",
    "RunningHub 素材清单与上传结果不一致": "RunningHub reference manifest does not match uploaded files",
    "参考素材清单与文件不一致": "Reference manifest does not match uploaded files",
    "超分任务仅支持图片或视频输入": "Upscale tasks only support image or video inputs",
}

DURATION_LABELS = {
    "双采工作流": "Dual sampling",
    "数字人模式": "Digital human mode",
    "普通 H3 提示词优化": "Standard H3 prompt optimization",
    "提示词优化": "Prompt optimization",
}

KIND_LABELS = {
    "image": "image",
    "video": "video",
    "audio": "audio",
    "file": "file",
}


def _kind(value: str) -> str:
    return KIND_LABELS.get(value, value)


def _translate_pattern(message: str) -> str | None:
    match = re.fullmatch(r"(.+) 时长范围为 1–([0-9.]+) 秒", message)
    if match:
        label = DURATION_LABELS.get(match.group(1), match.group(1))
        return f"{label} duration must be between 1 and {match.group(2)} seconds"
    match = re.fullmatch(r"不支持的素材类型：(.+)", message)
    if match:
        return f"Unsupported file type: {match.group(1)}"
    match = re.fullmatch(r"单个文件不能超过 ([0-9]+) MB", message)
    if match:
        return f"Each file must be at most {match.group(1)} MB"
    match = re.fullmatch(r"工作流没有配置第 ([0-9]+) 个 (\w+) 参考素材映射", message)
    if match:
        return f"The workflow has no reference mapping for {_kind(match.group(2))} #{match.group(1)}"
    match = re.fullmatch(r"提示词至少需要 ([0-9]+) 个字符", message)
    if match:
        return f"Prompt must be at least {match.group(1)} characters"
    match = re.fullmatch(r"无法读取媒体时长：(.+)", message)
    if match:
        return f"Could not read media duration: {match.group(1)}"
    match = re.fullmatch(r"无法读取远端素材：(.+)", message)
    if match:
        return f"Could not read the remote asset: {match.group(1)}"
    match = re.fullmatch(r"无法连接远端设备：(.+)", message)
    if match:
        return f"Could not connect to the remote device: {match.group(1)}"
    match = re.fullmatch(r"视频和音频素材时长必须为 1–15 秒：(.+)", message)
    if match:
        return f"Video and audio duration must be between 1 and 15 seconds: {match.group(1)}"
    match = re.fullmatch(r"请上传第 ([0-9]+) 个 (\w+) 参考素材", message)
    if match:
        return f"Upload reference {_kind(match.group(2))} #{match.group(1)}"
    match = re.fullmatch(r"请添加至少 1 个 (\w+) 参考素材", message)
    if match:
        return f"Add at least one {_kind(match.group(1))} reference"
    match = re.fullmatch(r"(\w+) 参考素材最多添加 ([0-9]+) 份", message)
    if match:
        return f"Up to {match.group(2)} {_kind(match.group(1))} references are allowed"
    match = re.fullmatch(r"ComfyUI 启动命令格式无效：(.+)", message)
    if match:
        return f"Invalid ComfyUI launch command: {match.group(1)}"
    match = re.fullmatch(r"该 LoRA 使用 ([0-9]+) 步采样", message)
    if match:
        return f"This LoRA uses {match.group(1)} sampling steps"
    match = re.match(r"ComfyUI 提交(超分)?任务失败（HTTP ([0-9]+)）：([\s\S]+)", message)
    if match:
        action = "upscale task" if match.group(1) else "task"
        return f"ComfyUI {action} submission failed (HTTP {match.group(2)}): {match.group(3)}"
    match = re.fullmatch(r"远程产物下载失败：(.+)", message)
    if match:
        return f"Failed to download the remote output: {match.group(1)}"
    match = re.fullmatch(r"远程代理提交失败：(.+)", message)
    if match:
        return f"Remote proxy submission failed: {match.group(1)}"
    match = re.fullmatch(r"远程任务删除失败：(.+)", message)
    if match:
        return f"Failed to delete the remote task: {match.group(1)}"
    match = re.fullmatch(r"远程任务取消失败：(.+)", message)
    if match:
        return f"Failed to cancel the remote task: {match.group(1)}"
    match = re.fullmatch(r"内置 ComfyUI 环境准备失败：([\s\S]+)", message)
    if match:
        inner = translate_api_detail(match.group(1), "en")
        return f"Built-in ComfyUI environment setup failed: {inner}"
    match = re.fullmatch(r"缺少内置 ComfyUI 核心包：(.+)", message)
    if match:
        return f"Missing built-in ComfyUI core archive: {match.group(1)}"
    match = re.fullmatch(r"节点压缩包校验失败：(.+)", message)
    if match:
        return f"Node archive checksum verification failed: {match.group(1)}"
    match = re.fullmatch(r"Python 虚拟环境创建失败：(.+)", message)
    if match:
        return f"Failed to create Python virtual environment: {match.group(1)}"
    match = re.fullmatch(r"未找到 Python 3\.11，且当前平台 (.+) 不支持自动下载独立运行时，请先安装 Python 3\.11", message)
    if match:
        return f"Python 3.11 not found and standalone runtime download is unsupported on {match.group(1)}; install Python 3.11 first"
    match = re.fullmatch(r"无法准备独立 Python 3\.11 管理工具（uv）：([\s\S]+)", message)
    if match:
        return f"Failed to prepare standalone Python 3.11 manager (uv): {match.group(1)}"
    match = re.fullmatch(r"磁盘可用空间不足：按需下载模型需约 ([0-9.]+) GiB，当前仅剩 ([0-9.]+) GiB", message)
    if match:
        return f"Insufficient disk space: model download requires ~{match.group(1)} GiB, only {match.group(2)} GiB free"
    match = re.fullmatch(r"模型 (.+) 未配置可用的下载源", message)
    if match:
        return f"No download mirror configured for model {match.group(1)}"
    match = re.fullmatch(r"模型 SHA-256 校验失败：(.+)", message)
    if match:
        return f"Model SHA-256 checksum failed: {match.group(1)}"
    match = re.fullmatch(r"无法下载模型 (.+)：([\s\S]+)", message)
    if match:
        return f"Failed to download model {match.group(1)}: {match.group(2)}"
    match = re.fullmatch(r"ComfyUI 启动路径不存在：(.+)", message)
    if match:
        return f"ComfyUI launch path does not exist: {match.group(1)}"
    match = re.fullmatch(r"启动路径需要是 ComfyUI 目录或 main\.py 文件：(.+)", message)
    if match:
        return f"Launch path must be a ComfyUI directory or main.py file: {match.group(1)}"
    match = re.fullmatch(r"目录中没有找到 ComfyUI 的 main\.py：(.+)", message)
    if match:
        return f"main.py not found in ComfyUI directory: {match.group(1)}"
    match = re.fullmatch(r"目标节点不存在、已停用或不是 ComfyUI 节点：(.+)", message)
    if match:
        return f"Target node does not exist, is disabled, or is not a ComfyUI node: {match.group(1)}"
    match = re.fullmatch(r"节点 (.+) 缺少 class_type 或 inputs", message)
    if match:
        return f"Node {match.group(1)} is missing class_type or inputs"
    match = re.fullmatch(r"节点输入不存在：(.+)", message)
    if match:
        return f"Node input does not exist: {match.group(1)}"
    match = re.fullmatch(r"不能覆盖已连接的节点输入：(.+)", message)
    if match:
        return f"Cannot override a linked node input: {match.group(1)}"
    match = re.fullmatch(r"多个配置映射到同一节点输入：(.+)", message)
    if match:
        return f"Multiple mappings target the same node input: {match.group(1)}"
    match = re.fullmatch(r"字段映射格式无效：(.+)", message)
    if match:
        return f"Invalid field mapping format: {match.group(1)}"
    match = re.fullmatch(r"静态输入节点无效：(.+)", message)
    if match:
        return f"Invalid static input node: {match.group(1)}"
    match = re.fullmatch(r"参考素材映射重复：(\w+) ([0-9]+)", message)
    if match:
        return f"Duplicate reference mapping: {_kind(match.group(1))} #{match.group(2)}"
    match = re.fullmatch(r"参考素材槽位无效：(.+)", message)
    if match:
        return f"Invalid reference slot: {match.group(1)}"
    match = re.fullmatch(r"槽位 (.+) 只接受 (\w+) 类型的参考素材", message)
    if match:
        return f"Slot {match.group(1)} only accepts {_kind(match.group(2))} references"
    match = re.fullmatch(r"参考素材槽位节点不存在：(.+)", message)
    if match:
        return f"Reference slot node does not exist: {match.group(1)}"
    match = re.fullmatch(r"(\w+) 参考素材映射序号必须从 1 连续递增", message)
    if match:
        return f"{_kind(match.group(1)).capitalize()} reference mapping indices must start at 1 without gaps"
    match = re.fullmatch(r"节点正在执行任务或存在定向排队任务：(.+)", message)
    if match:
        return f"Node is currently running or has targeted queued tasks: {match.group(1)}"
    match = re.fullmatch(r"RunningHub 参数不存在：(.+)", message)
    if match:
        return f"Unknown RunningHub parameter(s): {match.group(1)}"
    match = re.fullmatch(r"RunningHub 参数 (.+) 的取值无效", message)
    if match:
        return f"Invalid value for RunningHub parameter {match.group(1)}"
    match = re.fullmatch(r"RunningHub 参数 (.+) 不能低于 (.+)", message)
    if match:
        return f"RunningHub parameter {match.group(1)} must be at least {match.group(2)}"
    match = re.fullmatch(r"RunningHub 参数 (.+) 不能高于 (.+)", message)
    if match:
        return f"RunningHub parameter {match.group(1)} must be at most {match.group(2)}"
    match = re.fullmatch(r"RunningHub 参数 (.+) 为必填项", message)
    if match:
        return f"RunningHub parameter {match.group(1)} is required"
    match = re.fullmatch(r"RunningHub 素材字段无效：(.+)", message)
    if match:
        return f"Invalid RunningHub media field: {match.group(1)}"
    match = re.fullmatch(r"RunningHub 工作流没有可用的(.+)输入字段", message)
    if match:
        return f"RunningHub workflow has no available {_kind(match.group(1))} input field"
    match = re.fullmatch(r"RunningHub 素材字段重复：(.+)", message)
    if match:
        return f"Duplicate RunningHub media field: {match.group(1)}"
    match = re.fullmatch(r"RunningHub 素材字段 (.+) 为必填项", message)
    if match:
        return f"RunningHub media field {match.group(1)} is required"
    match = re.fullmatch(r"上游 AI 服务返回 ([0-9]+): ([\s\S]+)", message)
    if match:
        return f"Upstream AI service returned {match.group(1)}: {match.group(2)}"
    match = re.fullmatch(r"无法连接 AI 服务：([\s\S]+)", message)
    if match:
        return f"Could not connect to AI service: {match.group(1)}"
    return None


def wants_english(accept_language: str | None) -> bool:
    if not accept_language:
        return False
    for part in accept_language.split(","):
        language = part.split(";", 1)[0].strip().lower()
        if language.startswith("en"):
            return True
        if language.startswith("zh"):
            return False
    return False


def translate_api_detail(message: str, accept_language: str | None = None) -> str:
    if not wants_english(accept_language):
        return message
    translated = ENGLISH_ERRORS.get(message)
    if translated:
        return translated
    return _translate_pattern(message) or message
