"""Strict, version-one JSON contracts. No client-supplied user, role on actions or binary attachment fields."""

import re
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    model_validator,
)

Key = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
Positive = Annotated[int, Field(ge=1, le=2**53 - 1)]
Label = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=32,
        pattern=r"^[\p{L}\p{N} ._-]+$",
    ),
]
Capability = Literal[
    "watch",
    "comment",
    "poll",
    "discussion",
    "share_request",
    "submit",
    "group_transfer",
    "resource",
]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class LessonCitation(Payload):
    material: Positive
    ordinal: int = Field(ge=0, le=2**31-1)
    revision: Key


class LessonFrame(Payload):
    epoch: Positive
    version: Positive


class LessonSearch(LessonFrame):
    query: str = Field(min_length=2, max_length=80)


class LessonClip(Payload):
    kind: Literal["caption", "marker", "page", "web", "document"]
    text: str = Field(min_length=1, max_length=1500)
    revision: Key


class LessonAsk(LessonFrame):
    request_id: Key
    intent: Literal["hint", "example", "explain", "review", "diagram"]
    question: str = Field(min_length=1, max_length=400)
    anchor_ms: int = Field(ge=0, le=2**53-1)
    reviewed: bool
    clips: list[LessonClip] = Field(default_factory=list, max_length=3)
    citations: list[LessonCitation] = Field(default_factory=list, max_length=3)
    image: str = Field(default="", max_length=349528)
    masked: bool = False
    activity: Positive | None = None
    aggregate_revision: Key | None = None

    @model_validator(mode="after")
    def validate_sources(self):
        count = len(self.clips) + len(self.citations) + bool(self.activity) + bool(self.image)
        if (not self.reviewed or not 1 <= count <= 3 or self.masked != bool(self.image) or (self.intent == "diagram") != bool(self.image)
                or bool(self.activity) != bool(self.aggregate_revision)
                or sum(len(item.text) for item in self.clips) > 3000):
            raise ValueError("请核对本次引用")
        return self


class ReviewUnlock(Payload):
    password: SecretStr = Field(min_length=1, max_length=128)


class RemoteClaim(Payload):
    password: SecretStr | None = Field(default=None, min_length=1, max_length=128)
    code: Annotated[str, StringConstraints(pattern=r"^[0-9]{10}$")]


class RemoteConfirm(LessonFrame):
    check: Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]


class DrawCommand(Payload):
    """All actor, device, course and student choices come from the authorized run."""

    op: Literal["status", "open", "refresh", "draw", "cancel", "revoke", "extend", "resend",
                "confirm", "correct", "fetch", "received", "shown", "ready", "more", "skip"]
    epoch: Positive
    version: Positive
    command_id: Key
    mode: Literal["oral", "online"] | None = None
    remote_pair: Key | None = None
    round_id: Key | None = None
    target: Key | None = None
    history_before: Key | None = None
    result_id: Key | None = None
    revision: Positive | None = None
    relay: bool = False
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] | None = None

    @model_validator(mode="after")
    def scope(self):
        import unicodedata

        fields = self.model_fields_set - {"op", "epoch", "version", "command_id"}
        allowed = {
            "status": {"history_before", "target"}, "open": {"mode", "round_id"},
            "refresh": {"round_id"}, "draw": {"round_id", "question", "relay", "remote_pair"},
            "cancel": {"target"}, "resend": {"result_id", "revision", "question", "relay"},
            "fetch": set(),
        }.get(self.op, {"result_id", "revision"})
        required = allowed - {"question", "relay", "remote_pair"}
        if self.op == "open":
            required = {"mode"}
        if self.op == "status":
            required = set()
        if not required <= fields <= allowed or any(getattr(self, k) is None for k in fields):
            raise ValueError("操作字段不匹配")
        if self.relay != bool(self.question) or (
            self.question and any(unicodedata.category(ch).startswith("C") for ch in self.question)
        ):
            raise ValueError("请核对本次题目和短时中转授权")
        return self


class Locate(Payload):
    offering: Positive
    lesson: Positive
    channel: Key


class SurfaceScope(Payload):
    offering: Positive
    lesson: Positive


class SurfacePage(SurfaceScope):
    page: Digest


class SurfaceHello(SurfacePage):
    channel: Key


class SurfaceSearch(SurfacePage):
    query: str = Field(min_length=2, max_length=80)


class SurfaceReserve(SurfaceHello):
    intent: Literal["openAssistant", "focusInteraction"]


class SurfaceQuote(SurfaceHello):
    intent: Literal["openAssistant"]
    citation: LessonCitation


class SurfaceRedeem(SurfaceReserve):
    ticket: Key


class SurfaceReceipt(SurfaceHello):
    ticket: Key


class SurfaceReturn(SurfaceScope):
    run_id: Key
    epoch: Positive
    version: Positive


class Prepare(Locate):
    proof_digest: Digest


class Approve(Locate):
    ticket: Key


class Redeem(Approve):
    proof: Digest


ClassroomAction = Literal["login","create","join","pause","resume","end","leave","logout"]


class ReserveAction(Payload):
    action: ClassroomAction
    offering: Positive
    lesson: Positive
    password: SecretStr | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def require_login_check(self):
        if (self.action == "login") != (self.password is not None):
            raise ValueError("请核对登录方式")
        return self


class ActionRef(Payload):
    intent: Key


class StageAction(Locate):
    intent: Key
    action: ClassroomAction
    proof_digest: Digest


class ConfirmAction(Approve):
    intent: Key
    action: ClassroomAction


class ApplyAction(ConfirmAction):
    proof: Digest


LessonKind = Literal["studio", "bookmark", "archive", "review"]


class LessonRequest(Payload):
    offering: Positive
    lesson: Positive
    action: LessonKind
    rec: Key | None = None
    rev: Positive | None = None
    seq: Positive | None = None

    @model_validator(mode="after")
    def scoped_review(self):
        for value in (self.rec, self.rev, self.seq):
            if (self.action == "review") != (value is not None):
                raise ValueError("请从当前封存版本选择片段")
        return self


class LessonClaim(Payload):
    preview: bool = False
    intent: Key
    action: LessonKind
    offering: Positive
    lesson: Positive


class LessonArchive(Payload):
    intent: Key
    rec: Key | None = None
    rev: Positive | None = None
    after: int = Field(0, ge=0, le=1000000)


class LessonReminder(Payload):
    epoch: Positive
    version: Positive
    request_id: Key
    kind: Literal["discussion", "remind", "stop"]
    target: Key | None = None


class LessonVisit(Payload):
    epoch: Positive
    version: Positive
    kind: Literal["discussion", "poll", "quiz", "qna"]
    ref: Key


class ActivitySample(Payload):
    kind: Literal["enter", "refresh", "control", "open_lan", "open_studio", "lan_click", "studio_click", "heartbeat"]
    at: Positive
    duration_ms: int = Field(default=0, ge=0, le=60_000)
    idle_seconds: int = Field(default=0, ge=0, le=150)

    @model_validator(mode="after")
    def measured_interval(self):
        if self.kind == "heartbeat":
            if not self.duration_ms:
                raise ValueError("缺少实测时段")
        elif self.duration_ms or self.idle_seconds:
            raise ValueError("操作不携带时长")
        return self


class ActivityBatch(Payload):
    batch_id: Key
    epoch: Positive
    events: list[ActivitySample] = Field(min_length=1, max_length=20)


class Challenge(Payload):
    label: Label


class Password(Challenge):
    identifier: str = Field(min_length=1, max_length=150)
    password: SecretStr = Field(min_length=1, max_length=128)
    role: Literal["student", "teacher"]
    public_device: bool = True


class StationPassword(Password):
    station: SecretStr = Field(min_length=64, max_length=64)


class StationPin(Payload):
    station: SecretStr = Field(min_length=64, max_length=64)
    code: SecretStr = Field(min_length=6, max_length=6)


class StationSetup(StationPin):
    repeat: SecretStr = Field(min_length=6, max_length=6)
    setup: SecretStr = Field(min_length=64, max_length=64)


class Ticket(Payload):
    ticket: str = Field(pattern=r"^[a-zA-Z0-9_-]{32}$")


class Proof(Ticket):
    proof: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")


class Approval(Ticket):
    pin: str = Field(default="", pattern=r"^([0-9]{6})?$")
    allow: bool
    password: SecretStr | None = Field(default=None, max_length=128)


class Revoke(Payload):
    device_id: Key


class Create(Payload):
    command_id: Key
    offering: Positive
    lesson: Positive
    deadline: Positive


class Command(Payload):
    command_id: Key
    epoch: Positive
    version: Positive
    deadline: Positive


class InstantCreate(Payload):
    command_id: Key
    deadline: Positive
    title: Annotated[str, StringConstraints(
        strip_whitespace=True, max_length=100, pattern=r"^[^\p{Cc}\p{Cf}\p{Zl}\p{Zp}]*$"
    )] = ""


class InstantDelete(Command):
    confirmed: bool


class Policy(Command):
    capabilities: list[Capability] = Field(max_length=8)
    seconds: int = Field(ge=10, le=3600)


class Transfer(Command):
    target: Key


class Admission(Command):
    allow_join: bool


class ResourceIntent(Payload):
    kind: Literal["software_tool"]
    resource_id: Key
    revision: Positive
    purpose: Literal["save", "share"]


class ResourceGrant(Payload):
    run_id: Key
    epoch: Positive
    version: Positive
    node: Key | None = None
    intent: Key | None = None
    offer: Key | None = None


class ResourceAction(Payload):
    grant_id: Key
    action: Literal["check", "origin", "queue", "share", "cancel", "release", "saved", "bad", "status"]
    source: Literal["cache", "lan", "origin"] | None = None
    digest: Digest | None = None


class LanPulse(Payload):
    resource_client: bool = False
    resource_grant: Key | None = None
    compact: bool = False
    projection: Key | None = None
    want_hint: bool = False
    epoch: Positive
    version: Positive
    node: Key | None = None
    address: str = Field(pattern=r"^[0-9.]{7,15}$")
    port: int = Field(ge=1024, le=65535)
    pin: str = Field(pattern=r"^[0-9a-f]{64}$")


class LanCommand(Command):
    node: Key
    action: Literal["present", "distribute", "collect", "direct", "group", "ready", "show",
                    "stop", "offer", "accept", "decline", "received", "close"]
    source: Key | None = None
    target: Key | None = None
    job: Key | None = None
    edge: Key | None = None


class Registration(Payload):
    request_id: Key
    run_id: Key
    base_rev: int = Field(ge=0, le=9999)
    storage_confirmed: bool
    model_ok: bool = False
    replace_unsealed: bool = False


class Segment(Payload):
    seq: int = Field(ge=1, le=20000)
    start_ms: int = Field(ge=0, lt=14400000)
    end_ms: int = Field(ge=1, le=14400000)
    origin: Literal["teacher", "student", "unknown", "quotation", "ai", "teacher_edit"]
    body: str = Field(min_length=1, max_length=1500)
    uncertain: bool
    prior: list[Annotated[int, Field(ge=1, le=20000)]] = Field(
        default_factory=list, max_length=16
    )

    @model_validator(mode="after")
    def check(self):
        if (
            self.start_ms >= self.end_ms
            or not self.body.strip()
            or "\x00" in self.body
            or re.search(
                r"(?i)(?:file://|[a-z]:[\\/]|\\\\[^\\\r\n]+\\|data:[\w.+/-]+;base64,)",
                self.body,
            )
            or len(set(self.prior)) != len(self.prior)
        ):
            raise ValueError("invalid segment")
        return self


class Batch(Payload):
    request_id: Key
    rev: Positive
    segments: list[Segment] = Field(min_length=1, max_length=50)


class CaptureNote(Payload):
    kind: Literal["pause", "interrupt", "excluded", "mark", "unheard"]
    start_ms: int = Field(ge=0, le=14400000)
    end_ms: int = Field(ge=0, le=14400000)


class GrantEvidence(Payload):
    rev: Positive
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    grant_version: int = Field(ge=0, le=2**31 - 1)


class EvidenceQuery(Payload):
    recording_id: Key | None = None
    rev: Positive | None = None
    after: int = Field(default=0, ge=0, le=20000)
    page: int = Field(default=0, ge=0, le=5000)

    @model_validator(mode="after")
    def reference(self):
        if bool(self.recording_id) != bool(self.rev) or (
            self.page if self.recording_id else self.after
        ):
            raise ValueError("invalid reference")
        return self


class Seal(Payload):
    notes: list[CaptureNote] = Field(default_factory=list, max_length=1000)
    request_id: Key
    rev: Positive
    total: int = Field(ge=1, le=20000)
    duration_ms: int = Field(ge=1, le=14400000)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


# Lesson drafts are private until a teacher publishes a specific revision on the web.
def _explicit_yes(value):
    if value is not True:
        raise ValueError("explicit confirmation required")
    return value


ExplicitYes = Annotated[bool, BeforeValidator(_explicit_yes)]


class QuizContent(Payload):
    title: str = Field(default="", max_length=80)
    prompt: str = Field(min_length=1, max_length=500)
    options: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(min_length=2, max_length=8)
    correct: int = Field(ge=0, le=7)
    show_results: Literal["teacher_only", "after_close", "after_submit"] = "teacher_only"


class QuizNew(LessonFrame):
    command_id: Key
    reviewed: ExplicitYes
    quiz: QuizContent | None = None
    excerpt: str = Field(default="", max_length=1500)
    parent: Positive | None = None
    origin: Literal["manual", "rule", "caption", "courseware", "activity"] = "manual"


class QuizWebNew(QuizNew):
    run_id: Key


class ReviewNew(LessonFrame):
    command_id: Key
    reviewed: ExplicitYes
    note: str = Field(default="", max_length=500)
    oral_id: Key | None = None
    decision: Literal["keep", "covered", "discard"] = "keep"


class DraftUpdate(Payload):
    revision: Positive
    action: Literal["save", "discard", "covered", "cancel"]
    quiz: QuizContent | None = None
    note: str = Field(default="", max_length=500)


class DraftPreview(Payload):
    revision: Positive


class DraftPublish(DraftPreview):
    command_id: Key
    confirmation: Key
    confirmed: ExplicitYes


class ReviewWebNew(ReviewNew):
    run_id: Key
