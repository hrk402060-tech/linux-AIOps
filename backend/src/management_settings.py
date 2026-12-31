"""Management-only settings with revision checks and an explicit permission catalog."""
from datetime import datetime, timezone
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_authenticated, require_system_admin
from src.database import get_session
from src.models.platform_setting import PlatformSetting
from src.schemas.access_policy import AccessPolicyDocument, AccessPolicyResponse
from src.schemas.auth_policy import AuthPolicyResponse, AuthPolicyUpdate
from src.services import access_policy, auth_policy, settings_repository
from src.services.cmdb_common import add_audit, make_actor

router = APIRouter(tags=["management-settings"])
Admin = Annotated[AuthPrincipal, Depends(require_system_admin)]
DB = Annotated[Session, Depends(get_session)]
Expected = Annotated[str | None, Header(alias="If-Match", max_length=80)]
PAGES = {"cmdb", "audit-log", "system"}
KEY = "management.basic"


class Basic(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    platform_name: str = Field(min_length=1, max_length=120)
    timezone: str = Field(min_length=1, max_length=64)
    display_density: Literal["compact", "comfortable"]

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError("时区名称无效") from error
        return value


def _expected(value: str | None) -> str:
    if not value:
        raise HTTPException(428, "缺少版本号，请重新加载后再保存")
    return value


def _policy(result: AccessPolicyResponse) -> AccessPolicyResponse:
    return result.model_copy(update={"catalog": [item for item in result.catalog if item.page in PAGES]})


@router.get("/auth/access-policy")
def permissions(_actor: Admin, db: DB) -> AccessPolicyResponse:
    return _policy(access_policy.read_policy(db))


@router.put("/auth/access-policy")
def save_permissions(
    data: AccessPolicyDocument, actor: Admin, db: DB, expected: Expected = None,
) -> AccessPolicyResponse:
    revision = _expected(expected)
    if any(p.partition(":")[0] not in PAGES for row in [*data.roles, *data.users] for p in row.permissions):
        raise HTTPException(422, "包含不在管理范围内的权限")
    try:
        return _policy(access_policy.save_policy(db, data, revision, actor.username, actor.user_id))
    except settings_repository.SettingsConflictError:
        raise
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/system/auth-policy")
def auth_settings(request: Request, _actor: Admin, db: DB) -> AuthPolicyResponse:
    return auth_policy.read(db, request.app.state.runtime_settings)


@router.put("/system/auth-policy")
def save_auth_settings(payload: AuthPolicyUpdate, request: Request, actor: Admin, db: DB) -> AuthPolicyResponse:
    if payload.require_mfa:
        raise HTTPException(422, "此管理站未配置强制 MFA 注册流程")
    try:
        return auth_policy.save(db, request.app.state.runtime_settings, payload, actor.username)
    except ValueError as error:
        raise HTTPException(503, str(error)) from error


def _read_basic(record: PlatformSetting | None) -> Basic:
    if record is None:
        return Basic(platform_name="Linux 运维管理平台", timezone="Asia/Shanghai", display_density="comfortable")
    try:
        return Basic.model_validate_json(record.value)
    except ValidationError:
        raise HTTPException(503, "平台配置不可用，请联系管理员") from None


@router.get("/system/preferences")
def preferences(db: DB, actor: AuthPrincipal = Depends(require_authenticated)) -> Basic:
    if actor.auth_type != "session" or not actor.user_id or actor.must_change_password:
        raise HTTPException(403, "请先完成登录和临时密码修改")
    return _read_basic(db.get(PlatformSetting, KEY))


@router.get("/system/settings")
def settings(_actor: Admin, db: DB) -> dict[str, object]:
    basic = _read_basic(db.get(PlatformSetting, KEY))
    return {"basic": basic, "revisions": {"basic": settings_repository.revision(db, KEY)}}


@router.put("/system/settings/basic")
def save_basic(payload: Basic, actor: Admin, db: DB, expected: Expected = None) -> dict[str, object]:
    version = _expected(expected)
    settings_repository.lock(db)
    settings_repository.check_revision(db, KEY, version)
    record = settings_repository.record(db, KEY)
    before = _read_basic(record)
    if record is None:
        record = PlatformSetting(key=KEY)
        db.add(record)
    record.value = payload.model_dump_json()
    record.updated_by, record.updated_at = actor.username, datetime.now(timezone.utc)
    add_audit(db, "platform_setting", KEY, "updated", before.model_dump(), payload.model_dump(),
              make_actor(actor.user_id, actor.username, None))
    db.commit()
    return settings(actor, db)
