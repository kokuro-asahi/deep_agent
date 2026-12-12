"""Typed tool arguments for the story scorer's version 2 report contract."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


Text = Annotated[str, Field(min_length=1)]
DimensionID = Literal["D01", "D02", "D03", "D04", "D05", "D06", "D07", "D08", "D09", "D10"]


class ReportModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Evidence(ReportModel):
    location: Text = Field(description="原稿场次、页码或内容块位置")
    fact: Text = Field(description="可在原稿核对的事件或缺口，不填拟议改写")


class ScreenplayCheck(ReportModel):
    status: Literal["screenplay", "non_screenplay", "partial"]
    basis: Text


class CoreFailure(ReportModel):
    analysis: Text
    evidence: list[Evidence] = Field(min_length=1)


class Project(ReportModel):
    title: Text
    material: Text
    genre: Text | None = None
    draft: Text | None = None
    writer: Text | None = None
    review_date: Text | None = None
    scope: Text | None = Field(default=None, description="阶段性报告必填，说明材料缺口")


class Dimension(ReportModel):
    score: Annotated[float, Field(strict=True, ge=1, le=5, multiple_of=0.1)] | None
    basis: Text = Field(description="评分表中的具体判断依据")
    assessment: Text
    analysis: Text
    evidence: list[Evidence]
    impact: Text | None = None

    @model_validator(mode="after")
    def scored_dimension_has_evidence(self):
        if self.score is not None and (not self.evidence or self.impact is None):
            raise ValueError("已评分维度必须填写 impact 和至少一条 evidence")
        return self


class Dimensions(ReportModel):
    D01: Dimension
    D02: Dimension
    D03: Dimension
    D04: Dimension
    D05: Dimension
    D06: Dimension
    D07: Dimension
    D08: Dimension
    D09: Dimension
    D10: Dimension


class LinkedDimensions(ReportModel):
    dimensions: list[DimensionID] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_dimensions(self):
        if len(self.dimensions) != len(set(self.dimensions)):
            raise ValueError("关联维度不能重复")
        return self


class Theme(LinkedDimensions):
    title: Text
    analysis: Text
    evidence: list[Evidence] = Field(min_length=1)


class StoryCheck(ReportModel):
    title: Text
    analysis: Text


class Revision(LinkedDimensions):
    title: Text
    action: Text
    location: Text
    check: Text
    example: Text | None = None


class Conclusion(ReportModel):
    assessment: Text
    next_draft: Text


class StoryReport(ReportModel):
    schema_version: Literal[2] = 2
    mode: Literal["full", "partial"]
    screenplay_check: ScreenplayCheck
    core_failure: CoreFailure | None = None
    project: Project
    logline: Text
    verdict: Text
    positioning: Text
    strengths: list[Theme] = Field(max_length=3)
    issues: list[Theme] = Field(max_length=3)
    dimensions: Dimensions
    story_checks: list[StoryCheck] = Field(default_factory=list)
    revisions: list[Revision]
    conclusion: Conclusion

    @model_validator(mode="after")
    def consistent_material_scope(self):
        if self.mode == "full":
            if self.screenplay_check.status == "partial":
                raise ValueError("full 模式的 screenplay_check.status 不能为 partial")
            if any(getattr(self.dimensions, key).score is None for key in Dimensions.model_fields):
                raise ValueError("full 模式的 D01 至 D10 必须全部评分；材料不完整请使用 partial")
        else:
            if self.screenplay_check.status != "partial" or self.project.scope is None:
                raise ValueError("partial 模式须将 screenplay_check.status 设为 partial 并填写 project.scope")
            if self.core_failure is not None:
                raise ValueError("core_failure 仅用于已通读完整稿的 full 模式")
        return self

    def renderer_data(self):
        data = self.model_dump(mode="json", exclude_none=True)
        # Null scores and the full report's core_failure are meaningful to the
        # renderer, while absent optional text fields must stay absent.
        data["core_failure"] = self.core_failure.model_dump(mode="json") if self.core_failure else None
        for key in Dimensions.model_fields:
            if getattr(self.dimensions, key).score is None:
                data["dimensions"][key]["score"] = None
        return data
