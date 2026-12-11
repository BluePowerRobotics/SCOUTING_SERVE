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
    # 契约 §10.2（v0.2）：每题「+」补充文字。形状 {"字段key": "文字"}，空串=删除。
    field_notes: dict[str, Any] | None = None
    # 契约未定义「是否还有图片待传」的入参；前端可在提交时声明，便于报表提示缺图
    expect_images: bool = False
    pending_media: bool = False


class ResponsePatch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    payload: dict[str, Any]
    edited_by: str
    # 契约 §10.3：整对象浅合并，null 删 key，未出现不动。
    field_notes: dict[str, Any] | None = None


class RefillRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    submitter: str | None = None
    payload: dict[str, Any] | None = None
    # 契约 §10.3：refill 同样支持 field_notes 浅合并。
    field_notes: dict[str, Any] | None = None


class PickUpdate(BaseModel):
    """PUT /api/report/pick/{team_key}（契约 §10.7）。三键全空 = 清除该队标记。"""

    model_config = ConfigDict(extra="ignore")

    status: str | None = None
    stars: int | None = None
    note: str | None = None
    updated_by: str | None = None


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
