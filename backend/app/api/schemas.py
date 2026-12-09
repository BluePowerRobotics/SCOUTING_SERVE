"""请求体模型（只做「有没有、是不是这个类型」，业务校验在 core/validation.py）。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TeamPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    team_name: str | None = None
    city: str | None = None
    organization: str | None = None
    note: str | None = None
    is_ally: bool | None = None
    is_rival: bool | None = None


class ResponseCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    form_type: str
    team_key: str
    match_label: str | None = None
    submitter: str
    payload: dict[str, Any] = Field(default_factory=dict)
    # 契约未定义「是否还有图片待传」的入参；前端可在提交时声明，便于报表提示缺图
    expect_images: bool = False
    pending_media: bool = False


class ResponsePatch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    payload: dict[str, Any]
    edited_by: str


class RefillRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    submitter: str | None = None
    payload: dict[str, Any] | None = None


class MemoCreate(BaseModel):
    """新建备忘录（docs/04 memo 表）。created_at 由 DB 默认值生成，客户端传了忽略。"""

    model_config = ConfigDict(extra="ignore")

    team_key: str | None = None
    body: str
    created_by: str


class ReloadResult(BaseModel):
    ok: bool
    config_ver: str
    forms: int
    members: int
    errors: list[str] = Field(default_factory=list)
