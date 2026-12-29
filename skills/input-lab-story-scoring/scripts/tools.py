"""Typed story report submission owned by this skill package."""

from .schema import StoryReport


def create_tools(context):
    def submit_story_report(report: StoryReport) -> dict:
        """提交电影剧本故事评分报告的结构化字段，校验后自动保存 JSON 并生成中文 PDF。

        report 必须传对象，包含 D01 至 D10、证据和结论，不传 JSON 字符串或脚本。
        完整稿用 full，所有维度评分；不完整材料用 partial，待评 score 填 null。
        程序负责 JSON 序列化、文件路径和 PDF 渲染，无需 write_file 或 execute 拼写报告 JSON。
        成功返回 input_path、path、pages、total_score、grade 和 manifest_path。
        检查报告后，用 publish_sandbox_files(manifest_path=返回路径) 交付真实下载链接。
        若渲染失败，先按错误说明处理依赖或报告内容，再提交。
        """
        report = StoryReport.model_validate(report)
        return context.render("/workspace/story-scoring", report.renderer_data(),
                              report_name=(report.project.title, "电影剧本故事质量评分报告"))

    return [submit_story_report]
