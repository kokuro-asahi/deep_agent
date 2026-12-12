"""Typed film compliance report fields, preserving the renderer's rules."""

from datetime import date
import re
from typing import Annotated, Literal
from unicodedata import normalize
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

Text = Annotated[str, Field(min_length=1)]


class ReportModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


_NUMBER = r"(?:\d+|[〇零一二两三四五六七八九十百千万]+)"
_FORBIDDEN_LOCATION = re.compile(
    rf"第\s*{_NUMBER}(?:\s*[-–—~至到]\s*{_NUMBER})?\s*[行段]"
    r"|L\d+|(?:行号?|段号?|段落)\s*[:#]?\s*\d+"
)


def check_location(value):
    if _FORBIDDEN_LOCATION.search(normalize("NFKC", value)):
        raise ValueError("location 不得包含行号或段号，请填写原场号、场次范围或原章节、小节名称")
    return value


Location = Annotated[str, Field(min_length=1), AfterValidator(check_location)]
DimensionID = Literal["A", "B", "C", "D", "E", "F", "G", "H"]


class Basis(ReportModel):
    source: Text
    article: Text


class Source(ReportModel):
    id: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9-]{0,11}$")]
    title: Text
    url: Text

    @field_validator("url")
    @classmethod
    def public_https(cls, value):
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
            raise ValueError("依据链接须为不含凭证的公开 HTTPS 地址")
        return value


class Quote(ReportModel):
    text: Annotated[str, Field(min_length=1, max_length=100)]
    location: Annotated[str, AfterValidator(check_location)] = ""
    speaker: str = ""
    before: Literal["", "…", "……"] = ""
    after: Literal["", "…", "……"] = ""


class AuditEvidence(ReportModel):
    location: Location
    excerpt: Text
    quote: Quote | None = None


class Risk(ReportModel):
    dimension: DimensionID
    severity: Annotated[int, Field(strict=True, ge=1, le=5)]
    kind: Literal["rule", "presentation", "rights"]
    title: Annotated[str, Field(min_length=1, max_length=80)]
    evidence: list[AuditEvidence] = Field(min_length=1)
    analysis: Text
    basis: list[Basis] = Field(min_length=1)
    stages: list[Literal["filing", "production", "release"]] = Field(min_length=1)
    action: Text

    @model_validator(mode="after")
    def unique_stages(self):
        if len(self.stages) != len(set(self.stages)):
            raise ValueError("适用阶段不能重复")
        return self


class Followup(ReportModel):
    kind: Literal["filing", "rights", "facts", "adaptation", "publicity"]
    title: Text
    location: Location
    action: Text
    basis: list[Basis]


ShortSummary = Annotated[str, Field(min_length=1, max_length=60)]


class DimensionSummaries(ReportModel):
    A: ShortSummary | None = None
    B: ShortSummary | None = None
    C: ShortSummary | None = None
    D: ShortSummary | None = None
    E: ShortSummary | None = None
    F: ShortSummary | None = None
    G: ShortSummary | None = None
    H: ShortSummary | None = None


class AuditReport(ReportModel):
    title: Annotated[str, Field(min_length=1, max_length=80)]
    version: Annotated[str, Field(min_length=1, max_length=100)]
    report_date: date
    source_check_date: date | None
    coverage: Literal["full", "partial", "unreadable"]
    scope: Text
    summary: str = Field(max_length=180)
    risks: list[Risk]
    dimension_summaries: DimensionSummaries | None = None
    followups: list[Followup]
    sources: list[Source]

    @field_validator("report_date", "source_check_date", mode="before")
    @classmethod
    def iso_date(cls, value):
        if value is not None and not isinstance(value, date):
            if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                raise ValueError("日期须使用 YYYY-MM-DD")
        return value

    @model_validator(mode="after")
    def coverage_and_sources(self):
        if self.source_check_date is not None:
            if self.source_check_date > self.report_date:
                raise ValueError("依据核验日期不能晚于审核日期")
            if not self.sources:
                raise ValueError("填写核验日期时须提供公开依据")
        if self.coverage == "unreadable" and self.risks:
            raise ValueError("正文未读时无法登记剧本风险")
        if not self.summary and (self.coverage != "full" or self.risks):
            raise ValueError("有风险或范围受限时须填写 summary")
        sources = {source.id for source in self.sources}
        if len(sources) != len(self.sources):
            raise ValueError("sources.id 不能重复")
        for item in [*self.risks, *self.followups]:
            if any(ref.source not in sources for ref in item.basis):
                raise ValueError("basis.source 需对应已登记的 sources.id")
        return self

    def renderer_data(self):
        data = self.model_dump(mode="json", exclude_none=True)
        data["source_check_date"] = self.source_check_date.isoformat() if self.source_check_date else None
        return data
