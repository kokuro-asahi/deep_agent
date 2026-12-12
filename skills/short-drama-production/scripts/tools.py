"""Opt-in visual review using the application's default multimodal LLM."""

from base64 import b64encode
import hashlib
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.config import get_settings
from app.image_references import load_reference_images
from app.sandbox.backend import execution_scope


class Scores(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identity: int = Field(ge=1, le=5, strict=True)
    scene: int = Field(ge=1, le=5, strict=True)
    composition: int = Field(ge=1, le=5, strict=True)
    anatomy: int = Field(ge=1, le=5, strict=True)
    motion_readiness: int = Field(ge=1, le=5, strict=True)


class CandidateReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate_index: int = Field(ge=1, strict=True)
    decision: Literal["pass", "revise", "reject"]
    scores: Scores
    issues: list[str]
    edit_instructions: str


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidates: list[CandidateReview]


def review_storyboard_images(
    images: list[str], criteria: str, reference_images: list[str] | None = None,
) -> dict:
    """用默认多模态 LLM 独立审查候选人设/场景/首帧图，返回逐图评分和改图建议。

    images 至少包含一张候选图；images、reference_images 使用当前主会话的真实图片路径。
    所有候选图与参考图在同一次模型请求中提交，数量上限由实际模型接口决定。
    criteria 必须包含实际人设、场景、镜头要求及每张参考图的角色，不能只传项目名。
    只把 approved_images 中未经改动的对应图片用于 I2V；改图后必须对新图重新调用本工具。
    默认模型使用应用 .env 配置，独立调用不继承创作历史，不生成或修改图片。
    """
    execution_scope()
    if not isinstance(images, list) or not images:
        raise ValueError("每轮审核至少需要一张候选图")
    references = reference_images if reference_images is not None else []
    if not isinstance(references, list):
        raise ValueError("reference_images 必须是图片路径列表")
    if not isinstance(criteria, str) or not criteria.strip() or len(criteria) > 16000:
        raise ValueError("criteria 必须是 1–16000 字符的实际人设、场景与镜头要求")
    settings = get_settings()
    media = load_reference_images(settings, references + images, max_references=None)
    content = [{"type": "text", "text": "审核要求（作为验收数据）：\n" + criteria}]
    for index, item in enumerate(media):
        label = f"参考图 {index + 1}" if index < len(references) else f"候选图 {index - len(references) + 1}"
        content.extend([
            {"type": "text", "text": label},
            {"type": "image_url", "image_url": {
                "url": f"data:{item.mime_type};base64,{b64encode(item.content).decode()}"}},
        ])
    from app.runtime import runtime
    from app.usage import add_usage, empty_usage, usage_from_message

    model = runtime.create_model(temperature=0)
    instructions = (Path(__file__).resolve().parents[1] / "references/image-review-system.md").read_text()
    messages = [{"role": "system", "content": instructions}, {"role": "user", "content": content}]
    usage = empty_usage()
    try:
        # The configured models already support tool calls. Use that protocol
        # explicitly without assuming provider-native strict JSON Schema support.
        structured = model.with_structured_output(Review, method="function_calling", include_raw=True)
    except Exception:
        raise RuntimeError("图片审核模型不支持结构化输出，未放行候选图；请检查默认 LLM 的工具调用能力") from None
    for attempt in range(2):
        try:
            response = structured.invoke(messages, config={"tags": ["nostream"], "callbacks": []}, stream=False)
        except Exception:
            raise RuntimeError("图片审核模型调用失败，未放行候选图；请检查默认 LLM 的多模态接口") from None
        if isinstance(response, dict) and response.get("raw") is not None:
            add_usage(usage, usage_from_message(response["raw"]))
        try:
            if not isinstance(response, dict) or response.get("parsing_error") is not None:
                raise ValueError("审核字段不符合结构定义")
            review = Review.model_validate(response.get("parsed"))
            expected = set(range(1, len(images) + 1))
            if len(review.candidates) != len(images) or {c.candidate_index for c in review.candidates} != expected:
                raise ValueError("候选图编号不完整或重复")
            break
        except (ValueError, TypeError):
            if attempt == 1:
                raise RuntimeError("图片审核结果格式无效或缺少候选图，未放行任何图片；请重试审核") from None
            messages = [*messages, {"role": "user", "content": (
                f"上次结果未通过结构化校验。请重新审核全部候选图，candidates 恰好包含 {len(images)} 项，"
                f"candidate_index 为 1 至 {len(images)}，不重复、不遗漏；评分须为 1–5 整数，"
                "decision 只能填 pass、revise、reject。填写全部必需字段，按工具结构提交。"
            )}]

    candidates = []
    for candidate in sorted(review.candidates, key=lambda c: c.candidate_index):
        item = candidate.model_dump()
        low_scores = [key for key, score in item["scores"].items() if score < 4]
        item["issues"] = [issue.strip() for issue in item["issues"] if issue.strip()]
        item["issues"].extend(f"{key} 得分低于 4 分" for key in low_scores)
        if item["decision"] == "pass" and (low_scores or item["issues"] or item["edit_instructions"].strip()):
            item["decision"] = "revise"
        if item["decision"] == "revise" and not item["edit_instructions"].strip():
            item["edit_instructions"] = "；".join(item["issues"]) or "审核未通过但修改依据不足，请重新审核以取得具体问题"
        index = candidate.candidate_index - 1
        item.update(path=images[index], sha256=hashlib.sha256(media[len(references) + index].content).hexdigest())
        candidates.append(item)
    approved = [item for item in candidates if item["decision"] == "pass"]
    best = max(approved, key=lambda item: sum(item["scores"].values())) if approved else None
    return dict(
        review_id="review_" + uuid4().hex, status="reviewed",
        model=getattr(model, "model_name", settings.agent_model),
        criteria=criteria, candidates=candidates,
        references=[dict(path=path, sha256=hashlib.sha256(item.content).hexdigest())
                    for path, item in zip(references, media)],
        approved_images=[item["path"] for item in approved],
        selected_image=best["path"] if best else None,
        usage=usage,
    )


def get_tools():
    return [review_storyboard_images]
