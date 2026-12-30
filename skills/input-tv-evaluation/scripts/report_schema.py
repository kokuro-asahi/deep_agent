from typing import Literal

from pydantic import BaseModel, Field


class Meta(BaseModel):
    title: str
    subtitle: str
    sample_scope: str
    sample_note: str
    basis_line: str
    outline_only: bool
    has_title_and_writer: bool = False


class Score(BaseModel):
    score: int
    max: int
    note: str


class Verdict(BaseModel):
    total_score: int
    grade: str
    policy_gate: Literal["green", "yellow", "red"]
    policy_label: str
    revision_mode: str
    score_note: str
    scores: dict[str, Score]
    overall_summary: str
    closing_summary: str


class Info(BaseModel):
    idx: int
    group: str
    label: str
    value: str


class Node(BaseModel):
    id: str
    name: str
    sub: str
    tier: str
    x: int | None = Field(default=None, ge=0, le=720)
    y: int | None = Field(default=None, ge=0, le=450)


class Edge(BaseModel):
    src: str
    dst: str
    top: str
    bot: str
    primary: bool = False
    lx: int | None = Field(default=None, ge=0, le=720)
    ly: int | None = Field(default=None, ge=0, le=450)


class Highlight(BaseModel):
    tag: str
    title: str
    body: str


class CharacterMap(BaseModel):
    nodes: list[Node]
    edges: list[Edge]
    legend: str = ""
    highlights: list[Highlight] = Field(max_length=3)


class Point(BaseModel):
    head: str
    body: str


class Perspectives(BaseModel):
    audience_pros: list[Point]
    audience_risks: list[Point]
    platform_pros: list[Point]
    platform_risks: list[Point]


class Review(BaseModel):
    headline: str
    paragraphs: list[str]


class Benchmark(BaseModel):
    item: str
    status: str
    note: str


class Episode(BaseModel):
    ep: str
    title: str
    summary: str
    rhythm: str
    highlight_warn: bool = False


class Comparison(BaseModel):
    name: str
    year: str
    platform: str
    performance: str
    takeaway: str


class Risk(BaseModel):
    category: str
    location: str
    severity: str
    solution: str


class Compliance(BaseModel):
    badge: str
    paragraphs: list[str]
    items: list[Risk]


class Demo(BaseModel):
    title: str
    before: str
    after: str


class Action(BaseModel):
    title: str
    body: str


class Revisions(BaseModel):
    batch1_intro: str
    demos: list[Demo]
    batch2: list[Point]
    batch3: list[Action]


class NextSteps(BaseModel):
    materials: list[Action]
    offline: list[Action]


class Overview(BaseModel):
    story_review: Review
    char_review: Review
    benchmarks_10: list[Benchmark]
    struct_pros: list[Point]
    struct_cons: list[Point]
    episodes: list[Episode] = Field(max_length=12)
    comps: list[Comparison]
    market_temp: str
    policy_window: list[str]
    swot: dict[str, list[Point]]
    compliance: Compliance
    revisions: Revisions
    next_steps: NextSteps


class Row(BaseModel):
    group: str
    item: str
    rating: str
    analysis: str


class Appendix(BaseModel):
    score: int
    max: int
    grade_note: str
    summary: str
    rows: list[Row]


class Companion(BaseModel):
    character_relations_md: str
    scene_dissection_md: str
    sources_md: str


class TVReport(BaseModel):
    meta: Meta
    verdict: Verdict
    basic_info: list[Info] = Field(min_length=21, max_length=21)
    character_map: CharacterMap
    perspectives: Perspectives
    overview_report: Overview
    appendix_tables: dict[str, Appendix]
    companion_md: Companion


