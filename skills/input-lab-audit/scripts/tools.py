"""Typed compliance submission owned by this skill package."""

from .schema import AuditReport


def create_tools(context):
    def submit_film_audit(report: AuditReport) -> dict:
        """提交电影合规审核报告对象，校验风险、原场次证据、依据引用与覆盖范围后生成 PDF。

        不传 JSON 字符串或脚本。coverage 为 full、partial 或 unreadable，日期用 YYYY-MM-DD。
        风险 severity 为 1–5 的整数，basis.source 对应 sources.id；不得用行号、段号定位证据。
        评分和风险等级由技能渲染器计算。成功后核对报告，用 publish_sandbox_files 发布 manifest_path。
        """
        report = AuditReport.model_validate(report)
        return context.render("/workspace/film-audit", report.renderer_data(),
                              report_name=(report.title, "电影剧本内容合规审核报告"))

    return [submit_film_audit]
