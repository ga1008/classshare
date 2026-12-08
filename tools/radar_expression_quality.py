"""Offline rubric for reviewed classroom expression. No database or text classifier.

A reader selects the strongest indicator supported by the student's own contribution
in context, and records a deidentified reason. AI answers, a peer's quoted words,
message length, and counts are never inputs to the rubric. A concise diagnostic
question or specific suggestion can stand on its own. Read the parent contribution
when available; withhold a tier when attribution or meaning cannot be established.

AI: distinguish a named difficulty from a diagnostic attempt with evidence.
Group: distinguish logistics from a substantive contribution to the shared task.
Choosing who operates a machine is logistics. Choosing a technical approach
for a defined task is a position. Forwarding a configuration, program output,
or generated answer alone does not explain it; a brief question pointing to
a specific observed contradiction can be assessed alongside that material.
Reply: distinguish agreement from engaging with the original point and explaining why.
All channels use the same levels and can reach any level.
"""
from collections.abc import Iterable, Mapping
from typing import Any


RUBRIC_VERSION = "expression-quality-pilot-v1"
CHANNELS = frozenset({"ai", "group", "reply"})

# The reviewer codes a demonstrated move in context. A single word, quote mark,
# correct answer, or uploaded artifact does not establish any of these moves.
INDICATORS = {
    "position": (25, "就已知课程主题，用自己的话表达一个选择或判断"),
    "specific_question": (50, "提出可定位到某个概念、步骤或现象的问题"),
    "targeted_response": (50, "明确回应任务或同伴的某个具体观点"),
    "reasoned_explanation": (75, "提出判断、解释或诊断，并给出与之相关的理由"),
    "worked_example": (75, "用相关的例子、尝试、观察或反例展开问题或说明判断"),
    "actionable_feedback": (75, "针对可辨认的问题、方案或作品给出具体可执行的改进意见"),
    "justified_comparison": (100, "比较不同解释或方案，用依据说明取舍或适用条件"),
    "reasoned_revision": (100, "根据反馈或验证结果修订原判断，并说明修改理由"),
    "coordination": (None, "问候、签到、分工或进度等课堂参与"),
    "source_only": (None, "只有转发材料、程序输出、题干或现成答案，无法辨认本人的判断"),
    "insufficient_context": (None, "必要上下文缺失，无法核实该表达的含义"),
    "off_topic": (None, "现有内容与可确认的教学主题无关"),
    "repeated_evidence": (None, "同一选课中已计入的相同表达，无新表现"),
    "indeterminate": (None, "现有证据不足以作出可靠判断"),
}


def _required_text(assessment: Mapping[str, Any], field: str) -> str:
    value = assessment.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing or invalid {field}")
    return value.strip()


def score_work(assessment: Mapping[str, Any]) -> int | None:
    """Convert one reader's evidence-based judgment to a provisional work level."""
    _required_text(assessment, "work_id")
    if _required_text(assessment, "channel") not in CHANNELS:
        raise ValueError("Unknown expression channel")
    _required_text(assessment, "rationale")
    indicator = _required_text(assessment, "indicator")
    if indicator not in INDICATORS:
        raise ValueError(f"Unknown expression indicator: {indicator}")
    return INDICATORS[indicator][0]


def score_enrollment(assessments: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Second-highest demonstrated level across confirmed independent occasions.

    independent_id is scoped to this enrollment. Multiple works in the same
    topic/occasion, or a reused template without a new contribution, cannot
    supply two observations. Leave it empty when independence is unverified.
    This preserves the work's provisional tier without inferring another occasion.
    Identical repeated imports are idempotent, conflicting reviews must be
    adjudicated before calculating the enrollment result.
    """
    works: dict[str, tuple] = {}
    enrollment_ids = set()
    independent_levels: dict[str, int] = {}
    assessed_levels: list[int] = []
    for record in assessments:
        tier = score_work(record)
        work_id = _required_text(record, "work_id")
        occasion = record.get("independent_id")
        if occasion is not None and not isinstance(occasion, str):
            raise ValueError("independent_id must be a string or null")
        occasion = (occasion or "").strip()
        enrollment_ids.add(record.get("enrollment_id"))
        if len(enrollment_ids) > 1:
            raise ValueError("Mixed enrollments or a missing enrollment identifier")
        decision = (record["channel"], record["indicator"], record["rationale"], occasion)
        if work_id in works:
            if works[work_id] != decision:
                raise ValueError(f"Conflicting reviews for {work_id}")
            continue
        works[work_id] = decision
        if tier is not None:
            assessed_levels.append(tier)
            if occasion:
                independent_levels[occasion] = max(tier, independent_levels.get(occasion, 0))
    levels = sorted(independent_levels.values(), reverse=True)
    stable = levels[1] if len(levels) >= 2 else None
    return {
        "state": "repeated_demonstration" if stable is not None else
                 "provisional" if assessed_levels else "no_assessable_work",
        "score": stable,
        "highest_observed": max(assessed_levels, default=None),
        "work_count": len(works),
        "assessed_work_count": len(assessed_levels),
        "independent_count": len(levels),
    }
