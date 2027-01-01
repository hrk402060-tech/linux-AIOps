"""Standalone local management API. No discovery, collectors, or original ASGI app."""
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import secrets

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from src import management_accounts, management_audit, management_backups, management_catalog
from src import management_settings
from src.auth import AuthPrincipal, require_admin, require_system_admin
from src.config import Settings
from src.database import Base, create_session_factory, get_session
from src.models.auth import User
from src.models.platform_setting import PlatformSetting
from src.schemas.auth import UserCreate
from src.services import auth, auth_policy
from src.services.cmdb_common import CmdbConflictError, CmdbReferenceError
from src.services.crypto import CredentialVault
from src.services.settings_repository import SettingsConflictError

logger = logging.getLogger(__name__)
REVISION = "20261231_61"
LOCAL_TABLES = (
    "users", "auth_sessions", "login_audits", "user_access_audits", "platform_settings",
    "platform_data_jobs", "cmdb_businesses", "cmdb_applications", "cmdb_services",
    "cmdb_service_apis", "cmdb_change_audits",
)


def _revision(session: Session) -> str | None:
    if session.get_bind().dialect.name == "sqlite":
        return None
    return session.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def _bootstrap(session: Session, config: Settings) -> None:
    if session.get_bind().dialect.name == "sqlite":
        if config.auto_create_schema:
            Base.metadata.create_all(session.get_bind(), tables=[Base.metadata.tables[name] for name in LOCAL_TABLES])
    elif _revision(session) != REVISION:
        raise RuntimeError("管理数据库版本不匹配，请先完成初始化")
    if session.scalar(select(User.id).limit(1)) is None:
        try:
            user = UserCreate(username=config.auth_bootstrap_username,
                              password=config.auth_bootstrap_password.get_secret_value(), role="admin")
        except ValidationError:
            raise RuntimeError("新管理库需要有效的初始管理员名称和临时密码") from None
        auth.ensure_bootstrap_admin(session, user.username, user.password)
    management_backups.recover_interrupted(session)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    state = application.state
    config = state.runtime_settings
    state.credential_vault = CredentialVault(config.credential_master_key, config.credential_key_version)
    state.session_factory = create_session_factory(config.database_url)
    try:
        with state.session_factory() as session:
            try:
                _bootstrap(session, config)
            except SQLAlchemyError as error:
                session.rollback()
                logger.error("Management database startup failed: %s", type(error).__name__)
                raise RuntimeError("管理数据库初始化失败") from None
        yield
    finally:
        state.session_factory.kw["bind"].dispose()


async def _no_cache(request: Request, next_handler: RequestResponseEndpoint) -> Response:
    response = await next_handler(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


async def _unavailable(_request: Request, error: Exception) -> JSONResponse:
    logger.error("Management operation unavailable: %s", type(error).__name__)
    return JSONResponse({"detail": "管理服务暂时不可用，请稍后重试"}, status_code=503)


async def _invalid(_request: Request, error: Exception) -> JSONResponse:
    if isinstance(error, RequestValidationError):
        # Validation errors can include the entire submitted request, including a password.
        return JSONResponse({"detail": "输入不符合要求，请检查必填项、长度和格式"}, status_code=422)
    code = 404 if isinstance(error, CmdbReferenceError) else 409
    return JSONResponse({"detail": str(error)}, status_code=code)


def _writable(session: Session) -> bool:
    if session.get_bind().dialect.name != "postgresql":
        return session.scalar(text("SELECT 1")) == 1
    return session.scalar(text(
        "SELECT NOT pg_is_in_recovery() AND current_setting('transaction_read_only') = 'off'"
    )) is True


def _availability(session: Session) -> dict[str, object]:
    result: dict[str, object] = {"writable": False, "in_recovery": False, "synchronous_commit": None,
                                 "streaming_standbys": None, "synchronous_standbys": None}
    if session.get_bind().dialect.name != "postgresql":
        result["writable"] = _writable(session)
        return result
    row = session.execute(text("""
        SELECT pg_is_in_recovery() AS standby, current_setting('transaction_read_only') AS read_only,
               current_setting('synchronous_commit') AS commit_mode,
               pg_has_role(current_user, 'pg_read_all_stats', 'USAGE')
                AND has_table_privilege('pg_catalog.pg_stat_replication', 'SELECT') AS can_observe
    """)).one()
    result.update(writable=not row.standby and row.read_only == "off", in_recovery=row.standby,
                  synchronous_commit=row.commit_mode)
    if row.can_observe:
        observed = session.execute(text("""
            SELECT count(*) FILTER (WHERE state = 'streaming') AS streaming,
                   count(*) FILTER (WHERE state = 'streaming' AND sync_state IN ('sync','quorum')) AS synced
            FROM pg_catalog.pg_stat_replication
        """)).one()
        result.update(streaming_standbys=observed.streaming, synchronous_standbys=observed.synced)
    return result


def availability(
    request: Request, _actor: AuthPrincipal = Depends(require_system_admin), session: Session = Depends(get_session),
) -> dict[str, object]:
    database = _availability(session)
    healthy = database["writable"] and _revision(session) in {None, REVISION}
    return {"database": database, "checked_at": datetime.now(timezone.utc),
            "replica": {"id": request.app.state.replica_tag, "api_healthy": healthy},
            "evidence": "limited" if database["streaming_standbys"] is None else "database"}


def health(session: Session = Depends(get_session)) -> dict[str, str]:
    if not _writable(session) or _revision(session) not in {None, REVISION}:
        raise HTTPException(503, "管理数据库不可用")
    return {"status": "ok"}


class Relocation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_suffix: str = Field(pattern=r"^[0-9a-f]{8}$")
    backed_up_at: AwareDatetime
    restored_at: AwareDatetime
    tables: int = Field(ge=84, le=84)
    rows: int = Field(ge=1, le=2**53 - 1)
    artifacts: int = Field(ge=0, le=2048)


def _relocation(session: Session) -> dict[str, object]:
    row = session.get(PlatformSetting, "management.relocation")
    if row is None:
        return {}
    try:
        result = Relocation.model_validate_json(row.value)
        if result.backed_up_at <= result.restored_at <= datetime.now(timezone.utc) and result.artifacts <= result.rows:
            return {"relocation": result.model_dump()}
    except (ValidationError, OverflowError):
        logger.warning("Invalid management relocation receipt")
    return {"relocation": {"status": "invalid"}}


def status(
    _principal: AuthPrincipal = Depends(require_admin), session: Session = Depends(get_session),
) -> dict[str, object]:
    revision = _revision(session)
    valid = revision in {None, REVISION} and _writable(session)
    return {"status": "healthy" if valid else "degraded", "database": "ok" if valid else "error",
            "schema_revision": revision, "checked_at": datetime.now(timezone.utc), **_relocation(session)}


def create_app(settings: Settings | None = None) -> FastAPI:
    application = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    application.state.runtime_settings = settings or Settings(_env_file=None)
    application.state.api_admin_token = ""  # Local, revocable sessions only.
    application.state.replica_tag = secrets.token_hex(6)
    application.middleware("http")(_no_cache)
    for error in (SQLAlchemyError, auth_policy.AuthPolicyUnavailableError):
        application.add_exception_handler(error, _unavailable)
    for error in (RequestValidationError, SettingsConflictError, CmdbConflictError, CmdbReferenceError):
        application.add_exception_handler(error, _invalid)
    application.get("/api/health")(health)
    application.get("/api/v1/system/status", tags=["system"])(status)
    application.get("/api/v1/system/availability", tags=["system"])(availability)
    for module in (management_accounts, management_settings, management_audit,
                   management_catalog, management_backups):
        application.include_router(module.router, prefix="/api/v1")
    return application


app = create_app()
