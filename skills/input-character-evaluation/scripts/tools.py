from pydantic import BaseModel, Field, model_validator


class Person(BaseModel):
    name: str
    role: str


class Link(BaseModel):
    source: str
    target: str
    relation: str
    action: str
    scenes: str = ""
    category: str = "main"


class Spotlight(BaseModel):
    title: str
    body: str


class CharacterReport(BaseModel):
    title: str
    markdown: str
    center: str
    people: list[Person] = Field(min_length=1)
    links: list[Link]
    spotlight: Spotlight

    @model_validator(mode="after")
    def check_network(self):
        names = {p.name for p in self.people}
        if len(names) != len(self.people) or self.center not in names:
            raise ValueError("人物名须唯一且包含中心人物")
        if any(e.source not in names or e.target not in names for e in self.links):
            raise ValueError("关系两端须使用人物表中的名字")
        return self


def create_tools(context):
    def submit_character_report(report: CharacterReport) -> dict:
        """提交完整人物报告 Markdown 和关系图字段，校验后生成 PDF 和发布清单。"""
        report = CharacterReport.model_validate(report)
        return context.render("/workspace/character-evaluation", report.model_dump(),
                              report_name=(report.title, "人物评估报告"))

    return [submit_character_report]
