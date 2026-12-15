import unittest

from app.i18n import translate_api_detail, wants_english


class ApiErrorLocalizationTests(unittest.TestCase):
    def test_accept_language_detection(self):
        self.assertTrue(wants_english("en-US,en;q=0.9"))
        self.assertTrue(wants_english("en"))
        self.assertFalse(wants_english("zh-CN"))
        self.assertFalse(wants_english(None))

    def test_exact_message_is_translated(self):
        self.assertEqual(
            translate_api_detail("推理节点不存在", "en-US,en;q=0.9"),
            "Inference node not found",
        )
        self.assertEqual(
            translate_api_detail("RunningHub 端点工作流已关闭", "en"),
            "RunningHub endpoint workflows are disabled",
        )

    def test_dynamic_messages_are_translated(self):
        self.assertEqual(
            translate_api_detail("单个文件不能超过 20 MB", "en"),
            "Each file must be at most 20 MB",
        )
        self.assertEqual(
            translate_api_detail("不支持的素材类型：bad.txt", "en"),
            "Unsupported file type: bad.txt",
        )
        self.assertEqual(
            translate_api_detail("双采工作流 时长范围为 1–15 秒", "en"),
            "Dual sampling duration must be between 1 and 15 seconds",
        )

    def test_chinese_and_unknown_messages_are_unchanged(self):
        self.assertEqual(translate_api_detail("任务不存在", "zh-CN"), "任务不存在")
        self.assertEqual(translate_api_detail("upstream exploded", "en"), "upstream exploded")

    def test_v1_account_builtin_comfy_and_model_errors_are_translated(self):
        self.assertEqual(
            translate_api_detail("密码长度必须为 4 至 128 个字符", "en"),
            "Password must be 4 to 128 characters",
        )
        self.assertEqual(
            translate_api_detail("内置 ComfyUI 环境准备失败：缺少内置 ComfyUI 核心包：core.zip", "en"),
            "Built-in ComfyUI environment setup failed: Missing built-in ComfyUI core archive: core.zip",
        )
        self.assertEqual(
            translate_api_detail("磁盘可用空间不足：按需下载模型需约 24.5 GiB，当前仅剩 10.0 GiB", "en"),
            "Insufficient disk space: model download requires ~24.5 GiB, only 10.0 GiB free",
        )
        self.assertEqual(
            translate_api_detail("槽位 ref_images 只接受 image 类型的参考素材", "en"),
            "Slot ref_images only accepts image references",
        )


if __name__ == "__main__":
    unittest.main()
