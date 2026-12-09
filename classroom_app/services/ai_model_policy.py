from __future__ import annotations

import os
from dataclasses import asdict, dataclass, replace
from typing import Any, Mapping


SINGLE_ATTEMPT_HEADER = "x-lanshare-ai-single-attempt"
WANDERER_ATTRIBUTION_HEADER = "x-ai-attribution-wanderer"
RETURN_ERROR_METADATA_HEADER = "x-ai-return-error-metadata"
BUDGET_DISPOSITION_HEADER = "X-AI-Budget-Disposition"
WANDERER_ROUTINE_OUTPUT_CAP = 6144
WANDERER_REFLECTION_OUTPUT_CAP = 8192
WANDERER_DAO_LIGHT_OUTPUT_CAP = 4096
WANDERER_DAO_MAIN_OUTPUT_CAP = 8192
WANDERER_FAILOVER_LITE_OUTPUT_CAP = 4096
WANDERER_DAO_LIGHT_KINDS = frozenset({"mention", "bond_history", "bond_history_reduce", "lifespan_gift"})

AI_TASK_FAST_TEXT = "fast_text_response"
AI_TASK_DEEP_TEXT = "deep_text_reasoning"
AI_TASK_LIGHT_MULTIMODAL = "light_multimodal_understanding"
AI_TASK_DEEP_MULTIMODAL = "deep_multimodal_reasoning"
AI_TASK_VISION_OCR = "vision_ocr"
AI_TASK_VISION_INTERACTIVE = "vision_interactive"
AI_TASK_DOCUMENT_MULTIMODAL = "document_multimodal_understanding"
AI_TASK_MULTIMODAL_GRADING = "multimodal_grading"
AI_TASK_MULTIMODAL_ADJUDICATION = "multimodal_adjudication"


@dataclass(frozen=True)
class AITaskPolicy:
    task_type: str
    capability: str
    route_group: str
    quality_tier: str
    description: str


TASK_POLICIES: dict[str, AITaskPolicy] = {
    AI_TASK_FAST_TEXT: AITaskPolicy(
        AI_TASK_FAST_TEXT,
        "standard",
        "text_fast",
        "fast",
        "普通文本回复；保持 DeepSeek 快速模型链路",
    ),
    AI_TASK_DEEP_TEXT: AITaskPolicy(
        AI_TASK_DEEP_TEXT,
        "thinking",
        "text_deep",
        "deep",
        "深度文本推理；保持 DeepSeek 深度模型链路",
    ),
    AI_TASK_LIGHT_MULTIMODAL: AITaskPolicy(
        AI_TASK_LIGHT_MULTIMODAL,
        "vision",
        "multimodal_light",
        "fast",
        "兼容旧调用的轻量多模态理解",
    ),
    AI_TASK_VISION_OCR: AITaskPolicy(
        AI_TASK_VISION_OCR,
        "vision",
        "multimodal_light",
        "fast",
        "OCR、验证码和客观视觉字段提取",
    ),
    AI_TASK_VISION_INTERACTIVE: AITaskPolicy(
        AI_TASK_VISION_INTERACTIVE,
        "vision",
        "multimodal_light",
        "fast",
        "课堂聊天和讨论区的交互式看图问答",
    ),
    AI_TASK_DEEP_MULTIMODAL: AITaskPolicy(
        AI_TASK_DEEP_MULTIMODAL,
        "vision",
        "multimodal_deep",
        "deep",
        "兼容旧调用的深度多模态推理",
    ),
    AI_TASK_DOCUMENT_MULTIMODAL: AITaskPolicy(
        AI_TASK_DOCUMENT_MULTIMODAL,
        "vision",
        "multimodal_deep",
        "deep",
        "教案、考核计划、评学表、简历和材料的文档理解",
    ),
    AI_TASK_MULTIMODAL_GRADING: AITaskPolicy(
        AI_TASK_MULTIMODAL_GRADING,
        "vision",
        "multimodal_grading",
        "grading",
        "学生作业的证据化多模态评分",
    ),
    AI_TASK_MULTIMODAL_ADJUDICATION: AITaskPolicy(
        AI_TASK_MULTIMODAL_ADJUDICATION,
        "vision",
        "multimodal_adjudication",
        "adjudication",
        "仅在低置信度或证据冲突时执行的高质量仲裁",
    ),
}

AI_TASK_TYPES = frozenset(TASK_POLICIES)
TEXT_TASK_TYPES = frozenset({AI_TASK_FAST_TEXT, AI_TASK_DEEP_TEXT})
MULTIMODAL_TASK_TYPES = frozenset(AI_TASK_TYPES - TEXT_TASK_TYPES)

LEGACY_CAPABILITY_TASK_TYPE = {
    "standard": AI_TASK_FAST_TEXT,
    "thinking": AI_TASK_DEEP_TEXT,
    "vision": AI_TASK_DEEP_MULTIMODAL,
}

AI_TASK_TYPE_ALIASES = {
    "standard": AI_TASK_FAST_TEXT,
    "thinking": AI_TASK_DEEP_TEXT,
    "text": AI_TASK_FAST_TEXT,
    "fast_text": AI_TASK_FAST_TEXT,
    "quick_text": AI_TASK_FAST_TEXT,
    "deep_text": AI_TASK_DEEP_TEXT,
    "reasoning_text": AI_TASK_DEEP_TEXT,
    "exam_generation": AI_TASK_DEEP_TEXT,
    "assignment_generation": AI_TASK_DEEP_TEXT,
    "text_grading": AI_TASK_DEEP_TEXT,
    "vision": AI_TASK_DEEP_MULTIMODAL,
    "multimodal": AI_TASK_LIGHT_MULTIMODAL,
    "vision_light": AI_TASK_VISION_OCR,
    "light_vision": AI_TASK_VISION_OCR,
    "ocr": AI_TASK_VISION_OCR,
    "vision_ocr": AI_TASK_VISION_OCR,
    "vision_deep": AI_TASK_DEEP_MULTIMODAL,
    "deep_vision": AI_TASK_DEEP_MULTIMODAL,
    "light_multimodal": AI_TASK_LIGHT_MULTIMODAL,
    "deep_multimodal": AI_TASK_DEEP_MULTIMODAL,
    "document_vision": AI_TASK_DOCUMENT_MULTIMODAL,
    "multimodal_document": AI_TASK_DOCUMENT_MULTIMODAL,
    "grading_vision": AI_TASK_MULTIMODAL_GRADING,
}


ROUTE_GROUP_ENV = {
    "text_fast": "AI_TEXT_FAST_PRIORITY",
    "text_deep": "AI_TEXT_DEEP_PRIORITY",
    "multimodal_light": "AI_MULTIMODAL_LIGHT_PRIORITY",
    "multimodal_deep": "AI_MULTIMODAL_DEEP_PRIORITY",
    "multimodal_grading": "AI_MULTIMODAL_GRADING_PRIORITY",
    "multimodal_adjudication": "AI_MULTIMODAL_ADJUDICATION_PRIORITY",
}

ROUTE_GROUP_DEFAULTS = {
    "text_fast": "deepseek",
    "text_deep": "deepseek",
    "multimodal_light": "volcengine",
    "multimodal_deep": "volcengine",
    "multimodal_grading": "volcengine",
    "multimodal_adjudication": "volcengine",
}


def normalize_ai_task_type(task_type: str | None, capability: str = "standard") -> str:
    normalized = str(task_type or "").strip().lower()
    if normalized in TASK_POLICIES:
        return normalized
    if normalized in AI_TASK_TYPE_ALIASES:
        return AI_TASK_TYPE_ALIASES[normalized]
    return LEGACY_CAPABILITY_TASK_TYPE.get(capability, AI_TASK_FAST_TEXT)


def task_policy(task_type: str | None, capability: str = "standard") -> AITaskPolicy:
    return TASK_POLICIES[normalize_ai_task_type(task_type, capability)]


def capability_for_task_type(task_type: str, fallback: str = "standard") -> str:
    policy = TASK_POLICIES.get(task_type)
    return policy.capability if policy else fallback


def _parse_provider_order(raw_value: str) -> list[str]:
    providers: list[str] = []
    seen: set[str] = set()
    for raw in str(raw_value or "").split(","):
        provider = raw.strip().lower()
        if not provider or provider in seen:
            continue
        seen.add(provider)
        providers.append(provider)
    return providers


def provider_order_for_task(
    task_type: str | None,
    capability: str = "standard",
    *,
    environ: Mapping[str, str] | None = None,
) -> list[str]:
    env = environ if environ is not None else os.environ
    policy = task_policy(task_type, capability)
    env_name = ROUTE_GROUP_ENV[policy.route_group]
    default = ROUTE_GROUP_DEFAULTS[policy.route_group]

    # AI_PLATFORM_PRIORITY remains the backward-compatible text default.
    if policy.route_group.startswith("text_"):
        raw = env.get(env_name) or env.get("AI_PLATFORM_PRIORITY") or default
    else:
        raw = env.get(env_name) or default
    # Old deployment variables cannot silently restore cross-provider grading
    # or paid text spillover. Web search has its own explicit tool route.
    allowed = {"deepseek"} if policy.route_group.startswith("text_") else {"volcengine"}
    return [provider for provider in _parse_provider_order(raw) if provider in allowed]


def allowed_providers_for_task(task_type: str | None, capability: str = "standard") -> frozenset[str]:
    """Providers a resolved execution plan may legitimately name for this task.

    Deployment priority variables cannot widen this set; the business plan
    (not the environment order) decides which of these providers actually runs.
    """
    policy = task_policy(task_type, capability)
    if policy.route_group.startswith("text_") or policy.route_group == "multimodal_grading":
        return frozenset({"deepseek", "volcengine"})
    return frozenset({"volcengine"})


AI_EXECUTION_POLICY_VERSION = "business-routing-2026-09-v2"
# DeepSeek only publishes the unversioned ids below; "deepseek-v4-flash" is a
# legacy alias the API still resolves to deepseek-flash. Accept it so a stale
# deployment env cannot fail text routing closed, but never emit it ourselves.
DEEPSEEK_FLASH_MODEL = "deepseek-flash"
DEEPSEEK_PRO_MODEL = "deepseek-v4-pro"
LEGACY_DEEPSEEK_TEXT_ALIASES = frozenset({"deepseek-v4-flash"})
DEEPSEEK_TEXT_MODELS = frozenset({DEEPSEEK_FLASH_MODEL, DEEPSEEK_PRO_MODEL}) | LEGACY_DEEPSEEK_TEXT_ALIASES

DOUBAO_PRO_MODEL = "doubao-seed-2-1-pro-260628"
DOUBAO_LITE_MODEL = "doubao-seed-2-0-lite-260428"
# deepseek-flash (V4.1 Flash) is the only DeepSeek model that accepts images.
DEEPSEEK_VISION_MODELS = frozenset({DEEPSEEK_FLASH_MODEL})
# 2026-09-11 benchmark decision: midterm/final grading stays on Doubao pro,
# every other grading call uses deepseek-flash with a bounded Doubao fallback.
STANDARD_GRADING_PROFILE = "vision_grading_flash"
TEXT_ASSESSMENT_PROFILE = "text_assessment_high"
IMPORTANT_ASSESSMENT_KINDS = frozenset({"midterm", "final"})
# Trusted business fact set server-side when a teacher re-grades a student appeal.
APPEAL_SOURCE_FEATURE = "assessment_appeal"
# Profiles that earlier policy revisions could have frozen into a durable job.
LEGACY_SNAPSHOT_PROFILES = frozenset({"vision_pro_low", "vision_assessment_high", "text_deep"})
ASSESSMENT_KINDS = frozenset({"homework", "midterm", "final", "legacy_unknown"})
EDGE_FEATURES = frozenset({"chat", "classroom_chat", "discussion", "private_message", "blog", "ocr"})
OPERATIONS = frozenset({"grading", "adjudication", "generation", "chat", "document", "ocr"})


@dataclass(frozen=True)
class AIBusinessContext:
    operation: str = ""
    source_feature: str = ""
    assessment_kind: str | None = None
    intended_assessment_kind: str | None = None
    classification_source: str = ""
    classification_status: str = ""
    assessment_kind_version: int = 0
    assignment_id: int | None = None
    class_offering_id: int | None = None
    job_id: str = ""
    logical_call_id: str = ""
    expected_question_count: int | None = None
    policy_version: str = AI_EXECUTION_POLICY_VERSION

    @classmethod
    def from_mapping(cls, value: Any = None) -> "AIBusinessContext":
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if not isinstance(value, Mapping):
            raise ValueError("AI business context must be an object")
        unknown = set(value) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError("Unsupported AI business context fields: " + ", ".join(sorted(unknown)))
        fields = dict(value)
        for field in ("operation", "source_feature", "classification_source", "classification_status", "job_id", "logical_call_id"):
            fields[field] = str(fields.get(field) or "").strip()[:160]
        if fields["operation"] and fields["operation"] not in OPERATIONS:
            raise ValueError("Unsupported AI business operation")
        for field in ("assessment_kind", "intended_assessment_kind"):
            fields[field] = str(fields.get(field) or "").strip() or None
            if fields[field] is not None and fields[field] not in ASSESSMENT_KINDS:
                raise ValueError("Unsupported AI assessment kind")
        for field in ("assignment_id", "class_offering_id"):
            if fields.get(field) is not None:
                fields[field] = int(fields[field])
                if fields[field] <= 0:
                    raise ValueError("AI business resource id must be positive")
        fields["assessment_kind_version"] = max(0, int(fields.get("assessment_kind_version") or 0))
        count = fields.get("expected_question_count")
        if count is not None and (isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 10000):
            raise ValueError("Expected question count must be a positive integer")
        fields["policy_version"] = str(fields.get("policy_version") or AI_EXECUTION_POLICY_VERSION)
        if fields["policy_version"] != AI_EXECUTION_POLICY_VERSION:
            raise ValueError("Unsupported AI execution policy version")
        return cls(**fields)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AIExecutionPlan:
    profile_id: str
    provider: str
    model: str
    capability: str
    task_type: str
    operation: str
    thinking_type: str
    reasoning_effort: str | None
    max_output_tokens_total: int
    api_style: str = "chat_completions"
    policy_version: str = AI_EXECUTION_POLICY_VERSION
    quality_floor: str = "standard"
    allowed_fallbacks: tuple[str, ...] = ()
    output_schema: str = ""
    expected_question_count: int | None = None
    output_size_tier: str = ""

    @property
    def route_id(self) -> str:
        return ":".join((self.profile_id, self.provider, self.model, self.reasoning_effort or "none", str(self.max_output_tokens_total), self.api_style, self.policy_version))

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "allowed_fallbacks": list(self.allowed_fallbacks), "route_id": self.route_id}

    def for_api(self, api_style: str) -> "AIExecutionPlan":
        if api_style not in {"chat_completions", "responses"}:
            raise ValueError("Unsupported AI API style")
        return replace(self, api_style=api_style)


def _operation_for_task(task_type: str) -> str:
    if task_type == AI_TASK_MULTIMODAL_GRADING:
        return "grading"
    if task_type == AI_TASK_MULTIMODAL_ADJUDICATION:
        return "adjudication"
    if task_type == AI_TASK_VISION_OCR:
        return "ocr"
    if task_type in {AI_TASK_DOCUMENT_MULTIMODAL, AI_TASK_DEEP_MULTIMODAL}:
        return "document"
    return "chat"


def _vision_model_from_env(env: Mapping[str, str], *, edge: bool) -> str:
    expected = DOUBAO_LITE_MODEL if edge else DOUBAO_PRO_MODEL
    model = env.get("AI_VISION_LITE_MODEL" if edge else "AI_VISION_PRO_MODEL") or expected
    if model != expected:
        raise ValueError("Vision model is outside the business operation allowlist")
    return model


def _standard_grading_plan(task: str, operation: str, env: Mapping[str, str]) -> AIExecutionPlan:
    """Non-important grading: deepseek-flash by default, Doubao pro low on rollback."""
    provider = str(env.get("AI_GRADING_STANDARD_PROVIDER") or "deepseek").strip().lower()
    if provider == "volcengine":
        return AIExecutionPlan("vision_pro_low", "volcengine", _vision_model_from_env(env, edge=False), "vision", task,
            operation, "enabled", "low", 8192, quality_floor="grading")
    if provider != "deepseek":
        raise ValueError("Standard grading provider must be deepseek or volcengine")
    model = env.get("AI_GRADING_STANDARD_MODEL") or DEEPSEEK_FLASH_MODEL
    if model not in DEEPSEEK_VISION_MODELS:
        raise ValueError("Standard grading model is outside the verified DeepSeek vision allowlist")
    return AIExecutionPlan(STANDARD_GRADING_PROFILE, "deepseek", model, "vision", task, operation, "enabled", "max", 32768,
        quality_floor="grading", allowed_fallbacks=("volcengine",))


def deepseek_makeup_workdays(environ: Mapping[str, str] | None = None) -> frozenset[str]:
    """Comma-separated YYYY-MM-DD statutory makeup workdays treated as DeepSeek peak days."""
    env = os.environ if environ is None else environ
    raw = str(env.get("DEEPSEEK_MAKEUP_WORKDAYS") or "").strip()
    if not raw:
        return frozenset()
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def is_deepseek_peak_interval(
    start_local: Any,
    end_local: Any,
    *,
    environ: Mapping[str, str] | None = None,
    makeup_workdays: frozenset[str] | None = None,
) -> bool:
    """Return True if [start_local, end_local] (Asia/Shanghai) overlaps DeepSeek peak hours."""
    from datetime import timedelta

    if start_local > end_local or (end_local - start_local).days >= 7:
        return True
    workdays = deepseek_makeup_workdays(environ) if makeup_workdays is None else makeup_workdays
    day = start_local.replace(hour=0, minute=0, second=0, microsecond=0)
    while day <= end_local:
        if (day.weekday() < 5 or day.date().isoformat() in workdays) and any(
            start_local < day.replace(hour=end_h) and end_local >= day.replace(hour=start_h)
            for start_h, end_h in ((9, 12), (14, 18))
        ):
            return True
        day += timedelta(days=1)
    return False


def is_wanderer_context(
    business_context: AIBusinessContext | Mapping[str, Any] | None = None,
    *,
    wanderer_attributed: bool = False,
) -> bool:
    """True for any wanderer or Heavenly Dao call subject to the daily CNY hard budget."""
    if wanderer_attributed:
        return True
    if business_context is None:
        return False
    if isinstance(business_context, AIBusinessContext):
        source_feature = business_context.source_feature
        logical_call_id = business_context.logical_call_id
    elif isinstance(business_context, Mapping):
        source_feature = str(business_context.get("source_feature") or "").strip()
        logical_call_id = str(business_context.get("logical_call_id") or "").strip()
    else:
        return False
    return source_feature == "wanderer" or logical_call_id.startswith(("wanderer:", "dao:", "wake:", "platform:"))


def _wanderer_text_overrides(
    operation: str,
    logical_call_id: str,
    env: Mapping[str, str],
) -> tuple[str, int]:
    """Return (reasoning_effort, max_output_tokens_total) for deep-text wanderer/Dao calls."""
    call_id = str(logical_call_id or "")
    if call_id.startswith("dao:"):
        parts = call_id.split(":", 2)
        dao_kind = parts[1] if len(parts) >= 2 else ""
        if dao_kind == "mention":
            return "medium", WANDERER_DAO_LIGHT_OUTPUT_CAP
        if dao_kind in WANDERER_DAO_LIGHT_KINDS:
            return "max", WANDERER_DAO_LIGHT_OUTPUT_CAP
        return "max", WANDERER_DAO_MAIN_OUTPUT_CAP
    if operation in {"grading", "adjudication", "generation"}:
        return "max", WANDERER_DAO_MAIN_OUTPUT_CAP
    if ":reflection:" in call_id or call_id.startswith("wake:reflection:") or ":memory_compact:" in call_id:
        return "high", WANDERER_REFLECTION_OUTPUT_CAP
    raw_effort = str(env.get("WANDERER_ROUTINE_REASONING_EFFORT") or "medium").strip().lower()
    effort = raw_effort if raw_effort in {"low", "medium", "high"} else "medium"
    return effort, WANDERER_ROUTINE_OUTPUT_CAP


def _text_plan(task: str, operation: str, kind: str | None, env: Mapping[str, str],
               *, appeal: bool = False, source_feature: str = "", logical_call_id: str = "") -> AIExecutionPlan:
    deep = task == AI_TASK_DEEP_TEXT
    important = deep and operation == "grading" and (kind in IMPORTANT_ASSESSMENT_KINDS or appeal)
    if important and str(env.get("AI_TEXT_ASSESSMENT_PROVIDER") or "volcengine").strip().lower() == "volcengine":
        return AIExecutionPlan(TEXT_ASSESSMENT_PROFILE, "volcengine", _vision_model_from_env(env, edge=False), "thinking", task,
            operation, "enabled", "high", 16384, quality_floor="assessment")
    profile = "text_deep" if deep else "text_fast"
    model = (env.get("DEEPSEEK_MODEL_DEEP_TEXT" if deep else "DEEPSEEK_MODEL_FAST_TEXT")
             or env.get("DEEPSEEK_MODEL_THINKING" if deep else "DEEPSEEK_MODEL_STANDARD") or DEEPSEEK_FLASH_MODEL)
    if model not in DEEPSEEK_TEXT_MODELS:
        raise ValueError("Text model is outside the verified DeepSeek allowlist")
    if deep and (source_feature == "wanderer" or str(logical_call_id or "").startswith(("wanderer:", "dao:", "wake:"))):
        effort, max_tokens = _wanderer_text_overrides(operation, logical_call_id, env)
        return AIExecutionPlan(profile, "deepseek", model, "thinking", task, operation,
            "enabled", effort, max_tokens)
    effort = ("max" if operation in {"grading", "adjudication", "generation"} else "high") if deep else None
    return AIExecutionPlan(profile, "deepseek", model, "thinking" if deep else "standard", task, operation,
        "enabled" if deep else "disabled", effort, 16384 if deep else 4096)


def _vision_plan(task: str, operation: str, context: AIBusinessContext, kind: str | None, env: Mapping[str, str]) -> AIExecutionPlan:
    edge = operation in {"chat", "ocr"} or context.source_feature in EDGE_FEATURES
    if edge and operation in {"grading", "adjudication"}:
        raise ValueError("An edge feature cannot perform authoritative grading")
    # A student appeal re-grade is teacher-initiated and must use the strongest
    # authoritative tier regardless of the assessment kind.
    important = kind in IMPORTANT_ASSESSMENT_KINDS or context.source_feature == APPEAL_SOURCE_FEATURE
    if edge:
        return AIExecutionPlan("vision_edge_low", "volcengine", _vision_model_from_env(env, edge=True), "vision", task,
            operation, "enabled", "low", 4096)
    if operation == "grading" and not important:
        return _standard_grading_plan(task, operation, env)
    high = (
        operation == "adjudication"
        or context.source_feature == "personal_stage"
        or (operation in {"grading", "generation"} and important)
    )
    profile = "vision_assessment_high" if high else "vision_pro_low"
    return AIExecutionPlan(profile, "volcengine", _vision_model_from_env(env, edge=False), "vision", task, operation, "enabled",
        "high" if high else "low", 16384 if high else 8192,
        quality_floor="assessment" if high else ("grading" if operation == "grading" else "standard"))


# Cross-vendor failover (2026-10-15). When a provider's breaker is open the
# router runs the same business tier on the peer vendor's equivalent model.
# The peer plan is derived at call time and never frozen into a job snapshot.
FAILOVER_PEERS = {"deepseek": "volcengine", "volcengine": "deepseek"}
FAILOVER_PROFILE_SUFFIX = ":failover"


def failover_plan(
    plan: AIExecutionPlan,
    environ: Mapping[str, str] | None = None,
    *,
    wanderer_scope: bool = False,
    task_priority: str = "default",
) -> AIExecutionPlan | None:
    """The peer vendor's equivalent of ``plan`` (same operation, capability and output budget).

    deepseek → Doubao: pro for grading/adjudication/deep text (effort high; max is a
    DeepSeek-only level), lite for fast chat. Doubao → deepseek-flash, the only
    DeepSeek model that accepts images; ``high`` becomes ``max`` so an assessment
    tier keeps its reasoning depth. Returns None when there is no peer.

    In wanderer/Dao scope Doubao Pro is strictly forbidden: background/Dao calls
    never fail over across vendors, and interactive human replies may only fail
    over to Doubao Lite (capped at 4096 output tokens).
    """
    env = os.environ if environ is None else environ
    if plan.profile_id.endswith(FAILOVER_PROFILE_SUFFIX):
        return None
    peer = FAILOVER_PEERS.get(plan.provider)
    if not peer:
        return None
    if wanderer_scope:
        if peer != "volcengine" or str(task_priority or "").strip().lower() != "interactive":
            return None
        return replace(
            plan,
            profile_id=plan.profile_id + FAILOVER_PROFILE_SUFFIX,
            provider="volcengine",
            model=DOUBAO_LITE_MODEL,
            capability="vision" if plan.capability == "vision" else "thinking",
            thinking_type="enabled",
            reasoning_effort="low",
            max_output_tokens_total=min(int(plan.max_output_tokens_total or WANDERER_FAILOVER_LITE_OUTPUT_CAP), WANDERER_FAILOVER_LITE_OUTPUT_CAP),
            api_style="chat_completions",
            allowed_fallbacks=(),
        )
    if peer == "volcengine":
        # Canonical Doubao ids: the env allowlist check belongs to primary plans.
        model = DOUBAO_LITE_MODEL if plan.profile_id in {"text_fast", "vision_edge_low"} else DOUBAO_PRO_MODEL
        effort = "high" if plan.reasoning_effort in {"max", "high"} else (plan.reasoning_effort or "low")
        thinking = plan.thinking_type if plan.thinking_type in {"enabled", "disabled"} else "enabled"
        capability = "vision" if plan.capability == "vision" else ("thinking" if plan.thinking_type == "enabled" else "standard")
    else:
        model = env.get("AI_GRADING_STANDARD_MODEL") or DEEPSEEK_FLASH_MODEL
        if model not in DEEPSEEK_VISION_MODELS:
            model = DEEPSEEK_FLASH_MODEL
        effort = "max" if plan.reasoning_effort == "high" else plan.reasoning_effort
        thinking = "enabled" if plan.thinking_type == "enabled" or plan.reasoning_effort else "disabled"
        capability = plan.capability
    return replace(plan, profile_id=plan.profile_id + FAILOVER_PROFILE_SUFFIX, provider=peer, model=model,
                   capability=capability, thinking_type=thinking, reasoning_effort=effort, api_style="chat_completions",
                   allowed_fallbacks=())


_SNAPSHOT_IMMUTABLE_FIELDS = ("profile_id", "provider", "model", "capability", "operation", "thinking_type",
    "reasoning_effort", "policy_version", "quality_floor")


def _plan_from_legacy_snapshot(plan: AIExecutionPlan, snapshot: Mapping[str, Any]) -> AIExecutionPlan | None:
    """Honour a job frozen under the previous tier table so in-flight work finishes on its original provider.

    Only the documented old profiles are trusted, and only when the new plan is the
    revised tier for the same operation; a snapshot can never lower an important
    assessment or leave the model allowlists.
    """
    old_profile = str(snapshot.get("profile_id") or "")
    if old_profile not in LEGACY_SNAPSHOT_PROFILES or snapshot.get("policy_version") != plan.policy_version:
        return None
    provider, model = str(snapshot.get("provider") or ""), str(snapshot.get("model") or "")
    if provider == "volcengine" and model not in {DOUBAO_PRO_MODEL, DOUBAO_LITE_MODEL}:
        return None
    if provider == "deepseek" and model not in DEEPSEEK_TEXT_MODELS:
        return None
    revised = (
        (plan.profile_id == STANDARD_GRADING_PROFILE and old_profile in {"vision_pro_low", "vision_assessment_high"})
        or (plan.profile_id in {"text_deep", TEXT_ASSESSMENT_PROFILE} and old_profile == "text_deep")
    )
    if not revised or snapshot.get("operation") != plan.operation or snapshot.get("capability") not in {"vision", "thinking"}:
        return None
    return replace(plan, profile_id=old_profile, provider=provider, model=model, capability=str(snapshot["capability"]),
        thinking_type=str(snapshot.get("thinking_type") or plan.thinking_type),
        reasoning_effort=snapshot.get("reasoning_effort"), quality_floor=str(snapshot.get("quality_floor") or plan.quality_floor),
        allowed_fallbacks=())


def resolve_execution_plan(
    task_type: str | None,
    capability: str = "standard",
    business_context: AIBusinessContext | Mapping[str, Any] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    execution_snapshot: Mapping[str, Any] | None = None,
) -> AIExecutionPlan:
    """Resolve only trusted business facts; titles and prompt text never select tiers."""
    env = os.environ if environ is None else environ
    context = AIBusinessContext.from_mapping(business_context)
    task = normalize_ai_task_type(task_type, capability)
    operation = context.operation or _operation_for_task(task)
    kind = context.assessment_kind or context.intended_assessment_kind
    if task in MULTIMODAL_TASK_TYPES:
        plan = _vision_plan(task, operation, context, kind, env)
    else:
        plan = _text_plan(
            task,
            operation,
            kind,
            env,
            appeal=context.source_feature == APPEAL_SOURCE_FEATURE,
            source_feature=context.source_feature,
            logical_call_id=context.logical_call_id,
        )
    limit_name = "AI_PROFILE_" + plan.profile_id.upper() + "_MAX_OUTPUT_TOKENS"
    raw_limit = env.get(limit_name)
    if raw_limit:
        limit = int(raw_limit)
        if not 1 <= limit <= 32768:
            raise ValueError("AI profile output limit must be between 1 and 32768")
        plan = replace(plan, max_output_tokens_total=limit)
    if execution_snapshot:
        if any(execution_snapshot.get(field) != getattr(plan, field) for field in _SNAPSHOT_IMMUTABLE_FIELDS):
            legacy = _plan_from_legacy_snapshot(plan, execution_snapshot)
            if legacy is None or any(execution_snapshot.get(field) != getattr(legacy, field) for field in _SNAPSHOT_IMMUTABLE_FIELDS):
                raise ValueError("AI execution snapshot is incompatible with trusted business context")
            plan = legacy
        limit = int(execution_snapshot.get("max_output_tokens_total") or 0)
        if not 1 <= limit <= 32768:
            raise ValueError("Invalid AI execution snapshot output limit")
        plan = replace(plan, max_output_tokens_total=limit)
        if execution_snapshot.get("output_schema"):
            plan = replace(plan, output_schema=str(execution_snapshot["output_schema"]),
                expected_question_count=execution_snapshot.get("expected_question_count"),
                output_size_tier=str(execution_snapshot.get("output_size_tier") or ""))
    return plan


class AIOutputSizeError(ValueError):
    """The known structured task cannot fit the configured or frozen output tier."""


def structured_output_size_tier(schema: str, question_count: int | None) -> str:
    """Shared pre-enqueue admission check; reads no model configuration or prose."""
    thresholds = {"grading_v1": (20, 40, 80), "exam_generation_v1": (10, 20, 40)}
    if schema not in thresholds:
        raise ValueError("Unsupported structured output schema")
    if question_count is not None and (isinstance(question_count, bool) or not isinstance(question_count, int) or question_count < 1):
        raise ValueError("Expected question count must be a positive integer")
    small, medium, largest = thresholds[schema]
    if question_count is not None and question_count > largest:
        raise AIOutputSizeError(f"本次结构化任务共{question_count}题，单次上限为{largest}题；请人工处理或按完整题组拆分后重试")
    return "unknown" if question_count is None else (
        "base" if question_count <= small else "medium" if question_count <= medium else "large")


def size_structured_execution_plan(plan: AIExecutionPlan, *, schema: str,
    question_count: int | None, execution_snapshot: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None) -> AIExecutionPlan:
    """Use server-validated counts, never task prose, to bound structured output.

    Compact grading gets 20/40/80-question tiers; full question generation gets
    10/20/40. These are admission heuristics, not token-count guarantees.
    Existing sized snapshots survive configuration changes unchanged.
    """
    if plan.operation not in {"grading", "adjudication", "generation"}:
        raise ValueError("Unsupported structured output schema or operation")
    tier = structured_output_size_tier(schema, question_count)
    if execution_snapshot and execution_snapshot.get("output_schema"):
        if (execution_snapshot.get("output_schema") != schema
                or execution_snapshot.get("expected_question_count") != question_count):
            raise AIOutputSizeError("任务题量或输出结构与已冻结计划不一致，请检查后重新发起任务")
        return plan
    env = os.environ if environ is None else environ
    medium_cap = int(env.get("AI_STRUCTURED_OUTPUT_MEDIUM_MAX_TOKENS", "16384"))
    large_cap = int(env.get("AI_STRUCTURED_OUTPUT_LARGE_MAX_TOKENS", "32768"))
    if not 1 <= medium_cap <= large_cap <= 32768:
        raise ValueError("Structured output caps must satisfy 1 <= medium <= large <= 32768")
    required = {"medium": medium_cap, "large": large_cap}.get(tier, plan.max_output_tokens_total)
    if execution_snapshot and required > plan.max_output_tokens_total:
        raise AIOutputSizeError("任务题量超过旧计划已冻结的输出上限，请人工处理或拆分后重新发起，不能自动增加额度")
    return replace(plan, max_output_tokens_total=max(plan.max_output_tokens_total, required),
        output_schema=schema, expected_question_count=question_count, output_size_tier=tier)


class AIExecutionBudgetExceeded(RuntimeError):
    """The logical operation has exhausted its physical inference allowance."""


class AIExecutionStateError(RuntimeError):
    """Execution state could not be safely persisted; never send another request."""


class AIExecutionBudget:
    """Small serial attempt ledger, persisted before sending any model request.

    Pending attempts survive a worker crash and count as potentially billed
    generations. A definite HTTP rejection releases only the generation slot.
    """

    def __init__(self, state=None, *, logical_call_id="", persist=None, single_attempt=False):
        import copy
        import uuid
        self.state = copy.deepcopy(state or {
            "version": 1, "revision": 0,
            "logical_call_id": logical_call_id or uuid.uuid4().hex,
            "primary_plan": None, "attempts": [],
        })
        if self.state.get("version") != 1 or not isinstance(self.state.get("attempts"), list):
            raise AIExecutionStateError("Unsupported AI execution ledger")
        self.single_attempt = single_attempt
        self.persist = persist
        self.failed_persistence = False
        self.before_dispatch = None

    @property
    def exhausted(self):
        # At most two attempts the provider may have billed; rejected/never-processed
        # attempts are free, but a hard cap still bounds retries across both vendors.
        return (self.failed_persistence or bool(self.state.get("legacy_history_unknown"))
                or len(self.state["attempts"]) >= (1 if self.single_attempt else 6)
                or sum(a.get("status") != "rejected" for a in self.state["attempts"]) >= 2)

    def snapshot(self):
        import copy
        return copy.deepcopy(self.state)

    def audit_snapshot(self):
        """Usage logs/callback metadata need attempts, not student result bodies."""
        state = self.snapshot()
        for key in ("primary_result", "review_result", "repair_candidate"):
            if key in state:
                state["has_" + key] = True
                state.pop(key)
        return state

    async def _save(self):
        revision = int(self.state.get("revision") or 0)
        self.state["revision"] = revision + 1
        if self.persist:
            try:
                await self.persist(self.snapshot(), revision)
            except Exception as exc:
                self.failed_persistence = True
                raise AIExecutionStateError("AI execution ledger persistence failed") from exc

    async def begin(self, plan):
        import uuid
        from datetime import datetime, timezone
        if self.exhausted:
            raise AIExecutionBudgetExceeded("AI execution budget exhausted; manual review required")
        if self.state.get("primary_plan") is None:
            self.state["primary_plan"] = dict(plan)
        entry = {
            "attempt_id": uuid.uuid4().hex,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "route_id": plan.get("route_id"), "profile_id": plan.get("profile_id"),
            "provider": plan.get("provider"), "model": plan.get("model"),
            "operation": plan.get("operation"), "task_type": plan.get("task_type"), "api_style": plan.get("api_style"),
            "reasoning_effort": plan.get("reasoning_effort"),
            "max_output_tokens_total": plan.get("max_output_tokens_total"),
            "status": "pending", "usage": None, "usage_known": False,
            "cost_estimate_cny": None, "cost_known": False,
        }
        self.state["attempts"].append(entry)
        await self._save()
        if self.before_dispatch:
            await self.before_dispatch(plan, entry["attempt_id"])
        return entry["attempt_id"]

    async def finish(self, attempt_id, *, usage=None, finish_reason=None, error=None, cost=None, billable=None):
        """Close an attempt. ``billable=False`` marks a failure the provider never processed
        (connection refused, 5xx/429 answer) so it releases the generation slot like a 4xx."""
        from datetime import datetime, timezone
        entry = next(a for a in self.state["attempts"] if a["attempt_id"] == attempt_id)
        status_code = getattr(error, "status_code", None)
        if status_code is None:
            status_code = getattr(getattr(error, "response", None), "status_code", None)
        rejected = status_code in {400, 401, 403, 404, 405, 413, 415, 422, 429} or (error is not None and billable is False)
        entry.update({
            "status": "rejected" if rejected else ("unknown" if error and not usage else "completed"),
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "finish_reason": finish_reason, "usage": usage,
            "usage_known": bool(usage), "cost_estimate_cny": cost.get("estimated_cost") if isinstance(cost, dict) else cost,
            "cost_basis": cost if isinstance(cost, dict) else None,
            "cost_known": cost is not None,
            "error_code": (error if isinstance(error, str) else error.__class__.__name__) if error else None,
            "http_status": status_code,
        })
        await self._save()


def configured_provider_order(environ: Mapping[str, str] | None = None) -> list[str]:
    """Return a stable union of providers referenced by any task policy."""
    result: list[str] = []
    seen: set[str] = set()
    for policy in TASK_POLICIES.values():
        for provider in provider_order_for_task(policy.task_type, policy.capability, environ=environ):
            if provider in seen:
                continue
            seen.add(provider)
            result.append(provider)
    return result


def public_policy_snapshot(environ: Mapping[str, str] | None = None) -> list[dict[str, object]]:
    """Safe health/debug representation. It intentionally contains no keys or base URLs."""
    return [
        {
            "task_type": policy.task_type,
            "capability": policy.capability,
            "route_group": policy.route_group,
            "quality_tier": policy.quality_tier,
            "providers": provider_order_for_task(
                policy.task_type,
                policy.capability,
                environ=environ,
            ),
        }
        for policy in TASK_POLICIES.values()
    ]
