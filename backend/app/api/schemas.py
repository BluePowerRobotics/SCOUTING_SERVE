"""请求体模型（只做「有没有、是不是这个类型」，业务校验在 core/validation.py）。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TeamPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    team_name: str | None = None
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


class MemoUpdate(BaseModel):
    """修改备忘录正文（PATCH /api/memos/{id}，仅管理员）。

    只允许改 body；``team_key`` / ``created_by`` / ``created_at`` 都不动。
    与 ``MemoCreate`` 同一风格：extra="ignore"，空地/超长由 ``memos._clean_body`` 校验。
    """

    model_config = ConfigDict(extra="ignore")

    body: str


class MemberCreate(BaseModel):
    """新增队员（POST /api/admin/members，仅管理员）。密码文字由业务层归一化后再校验。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=40)
    code: str = Field(max_length=64)


class MemberUpdate(BaseModel):
    """管理员手输改队员登录码（PATCH /api/admin/members/{key}，仅管理员）。"""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(max_length=64)


class VerdictSet(BaseModel):
    """写入/改判一条冲突裁决（PUT /api/admin/verdicts，仅管理员）。

    ``value`` 的类型由 forms.json 字段定义决定，业务层用现有 validation 机制校验；
    未知 body 字段按现有风格拒绝 400（extra="forbid"）。
    """

    model_config = ConfigDict(extra="forbid")

    team_key: str
    form_type: str
    match_label: str | None = None
    field: str
    value: Any
    custom: bool = False


class ReloadResult(BaseModel):
    ok: bool
    config_ver: str
    forms: int
    members: int
    errors: list[str] = Field(default_factory=list)
