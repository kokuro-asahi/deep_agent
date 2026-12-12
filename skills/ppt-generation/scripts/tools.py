"""Typed presentation submission and public renderer settings for this package."""

import json

from .render import PresentationSpec


def create_tools(context):
    def submit_presentation(presentation: PresentationSpec) -> dict:
        """提交结构化 PPT 内容对象，校验后在当前会话沙箱生成可编辑 PPTX 和可用时的 PDF 预览。

        presentation 包含 title、slides 和可选 theme；每页填写 title、layout、bullets、notes 等字段。
        1–50 页、每页最多六条要点，image 页必须使用真实图片路径 image_url。
        不传 JSON 字符串、脚本或输出目录。成功返回 manifest_path，用 publish_sandbox_files 交付。
        """
        presentation = PresentationSpec.model_validate(presentation)
        return context.render("/workspace/presentations", presentation.model_dump(mode="json"),
                              bundle=True, renderer="render.py",
                              arguments=("--input", "{input}", "--output-dir", "{stem}"))

    return [submit_presentation]


def get_runtime_files(context):
    # Explicit public allowlist. Credentials are never serialized into a sandbox.
    settings = context.settings
    options = {
        "ppt_generation_enabled": getattr(settings, "ppt_generation_enabled", True),
        "ppt_font_name": getattr(settings, "ppt_font_name", "Microsoft YaHei"),
        "ppt_preview_enabled": getattr(settings, "ppt_preview_enabled", True),
        "ppt_preview_command": getattr(settings, "ppt_preview_command", "libreoffice"),
        "ppt_preview_timeout_seconds": getattr(settings, "ppt_preview_timeout_seconds", 90),
        "image_host": f"{getattr(settings, 'cos_bucket', '')}.cos.{getattr(settings, 'cos_region', '')}.myqcloud.com",
    }
    return {"runtime.json": json.dumps(options).encode()}
