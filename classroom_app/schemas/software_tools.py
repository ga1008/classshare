"""Transport contracts. File identity and organizational attributes are server-owned."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..config import MAX_UPLOAD_SIZE_BYTES

Key = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
PLATFORMS = ("Windows", "macOS", "Linux", "Android", "iOS", "跨平台", "其他")
SUFFIXES = (
    ".zip", ".7z", ".rar", ".tar", ".tgz", ".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst",
    ".exe", ".msi", ".msix", ".msixbundle", ".appx", ".dmg", ".pkg", ".deb", ".rpm",
    ".appimage", ".apk", ".ipa", ".jar", ".whl", ".iso",
)
SCOPES = {"private": "私有", "class": "班级", "department": "系部", "college": "学院", "school": "学校", "public": "公开"}


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("*", mode="before")
    @classmethod
    def safe_text(cls, v):
        if isinstance(v, str) and re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]", v):
            raise ValueError("请去掉不可见控制字符")
        return v


class Prepare(Contract):
    filename: str = Field(min_length=1, max_length=180)
    size: int = Field(gt=0, le=MAX_UPLOAD_SIZE_BYTES)
    digest: Digest
    challenge: str = Field(pattern=r"^\d{10,12}\.[0-9a-f]{32}\.[0-9a-f]{64}$")
    proof: Digest

    @field_validator("filename")
    @classmethod
    def safe_package(cls, name):
        if (name.startswith(".") or re.search(r'[\\/:*?"<>|\r\n\t]', name)
                or len(name.encode()) > 240 or not name.lower().endswith(SUFFIXES)
                or re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9]) *\.", name)):
            raise ValueError("请选择有效的安装包或压缩包")
        return name


class Description(Contract):
    name: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=48)
    platform: str
    introduction: str = Field(min_length=1, max_length=3000)
    instructions: str = Field(default="", max_length=8000)
    scope_level: Literal["private", "class", "department", "college", "school", "public"] = "private"
    class_ids: list[Annotated[int, Field(gt=0, le=2**63-1)]] = Field(default_factory=list, max_length=100)
    organization: str = Field(default="", max_length=64)

    @model_validator(mode="after")
    def valid_options(self):
        if self.platform not in PLATFORMS:
            raise ValueError("请选择适用系统")
        if bool(self.class_ids) != (self.scope_level == "class") or len(self.class_ids) != len(set(self.class_ids)):
            raise ValueError("请核对开放班级")
        if bool(self.organization) != (self.scope_level in ("school", "college", "department")):
            raise ValueError("请核对开放组织")
        return self


class Publish(Description):
    upload_id: Key


class Edit(Description):
    revision: int = Field(ge=1, lt=2**63-1)
