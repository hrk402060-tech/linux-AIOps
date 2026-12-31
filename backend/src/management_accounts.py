"""Local, cookie-based account lifecycle for the standalone management database."""
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_authenticated, require_system_admin, validate_request_origin
from src.database import get_session
from src.models.asset_access import UserAccessAudit
from src.models.auth import AuthSession, User
from src.schemas.auth import (
    AuthSessionPageResponse, AuthSessionResponse, LoginRequest, PasswordChange, PasswordReset,
    UserCreate, UserResponse, UserUpdate,
)
from src.services import auth, auth_policy, auth_sessions
from src.services.access_policy import initialize_user
from src.services.auth_user_projection import project_user

router = APIRouter(prefix="/auth", tags=["auth"])
Admin = Annotated[AuthPrincipal, Depends(require_system_admin)]
SignedIn = Annotated[AuthPrincipal, Depends(require_authenticated)]
DB = Annotated[Session, Depends(get_session)]


def _find(db: Session, user_id: str | None, lock: bool = True) -> User:
    query = select(User).where(User.id == user_id).execution_options(populate_existing=True)
    user = db.scalar(query.with_for_update() if lock else query)
    if not user:
        raise HTTPException(404, "用户不存在")
    return user


def _record(db: Session, actor: AuthPrincipal, user: User, action: str, reason: str) -> None:
    db.add(UserAccessAudit(
        user_id=user.id, username=user.username, operator_user_id=actor.user_id,
        operator_username=actor.username, action=action, reason=reason,
        after_snapshot={"role": user.role, "enabled": user.enabled, "must_change_password": user.must_change_password},
    ))


def _check_password(db: Session, request: Request, password: str) -> None:
    try:
        auth_policy.validate_new_password(db, request.app.state.runtime_settings, password)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


def _cookie(request: Request) -> str:
    return request.cookies.get(request.app.state.runtime_settings.auth_cookie_name, "")


@router.post("/login")
def login(payload: LoginRequest, request: Request, response: Response, db: DB) -> UserResponse:
    validate_request_origin(request)
    settings = request.app.state.runtime_settings
    policy = auth_policy.resolve(db, settings)
    try:
        user, token = auth.authenticate(
            db, payload.username, payload.password, request.client.host[:64] if request.client else None,
            request.headers.get("user-agent"), policy.session_ttl_seconds, policy.login_failure_threshold,
            policy.lock_duration_seconds, payload.otp_code, request.app.state.credential_vault,
            policy.require_mfa, policy.mfa_enforcement,
        )
    except auth.MfaRequiredError as error:
        raise HTTPException(401, "mfa_required") from error
    except (auth.MfaInvalidError, auth.MfaSetupRequiredError, auth.AuthenticationError) as error:
        raise HTTPException(401, "用户名、密码或验证码错误") from error
    response.set_cookie(settings.auth_cookie_name, token, max_age=policy.session_ttl_seconds,
                        httponly=True, secure=settings.auth_cookie_secure, samesite="lax", path="/")
    return project_user(db, user)


@router.post("/logout", status_code=204)
def logout(request: Request, db: DB) -> Response:
    validate_request_origin(request)
    if token := _cookie(request):
        auth.revoke_session(db, token)
    response = Response(status_code=204)
    response.delete_cookie(request.app.state.runtime_settings.auth_cookie_name, path="/")
    return response


@router.get("/me")
def me(principal: SignedIn, db: DB) -> UserResponse:
    return project_user(db, _find(db, principal.user_id, lock=False))


@router.post("/change-password")
def change_password(payload: PasswordChange, request: Request, principal: SignedIn, db: DB) -> UserResponse:
    user = _find(db, principal.user_id)
    _check_password(db, request, payload.new_password)
    _record(db, principal, user, "password_changed", "用户修改本人密码")
    try:
        auth.change_own_password(db, user, payload.current_password, payload.new_password,
                                 auth.hash_token(_cookie(request)))
    except auth.AuthenticationError as error:
        raise HTTPException(400, "当前密码错误") from error
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    return project_user(db, user)


@router.get("/users")
def list_users(_actor: Admin, db: DB) -> list[UserResponse]:
    return [project_user(db, user) for user in db.scalars(select(User).order_by(User.created_at, User.id))]


@router.post("/users", status_code=201)
def add_user(payload: UserCreate, request: Request, actor: Admin, db: DB) -> UserResponse:
    _check_password(db, request, payload.password)
    try:
        user = auth.create_user(db, payload.username, payload.password, payload.role, payload.display_name,
                                True, "assigned", commit=False)
        _record(db, actor, user, "user_created", "管理员创建账号")
        db.commit()
    except (auth.UserConflictError, IntegrityError) as error:
        db.rollback()
        raise HTTPException(409, "用户名已存在") from error
    return project_user(db, user)


@router.patch("/users/{user_id}")
def update_user(user_id: str, payload: UserUpdate, actor: Admin, db: DB) -> UserResponse:
    values = payload.model_dump(exclude_unset=True)
    if not values:
        raise HTTPException(422, "请提供要修改的字段")
    if actor.user_id == user_id and (payload.enabled is False or payload.role not in {None, "admin"}):
        raise HTTPException(409, "不能停用当前账号或移除自身管理员角色")
    admins = list(db.scalars(select(User.id).where(User.role == "admin", User.enabled.is_(True))
                             .order_by(User.id).with_for_update()))
    if actor.user_id not in admins:
        raise HTTPException(403, "当前账号已失去管理员权限")
    user = _find(db, user_id)
    if user.role == "admin" and payload.role in {"auditor", "operator"}:
        initialize_user(db, user.id)
    for key, value in values.items():
        setattr(user, key, value)
    user.access_revision += 1
    auth.revoke_user_sessions(db, user_id, commit=False)
    _record(db, actor, user, "user_updated", "管理员更新账号并撤销会话")
    db.commit()
    return project_user(db, user)


@router.post("/users/{user_id}/reset-password")
def reset_password(user_id: str, payload: PasswordReset, request: Request, actor: Admin, db: DB) -> UserResponse:
    _check_password(db, request, payload.password)
    user = _find(db, user_id)
    auth.reset_password(db, user, payload.password, True, commit=False)
    _record(db, actor, user, "password_reset", "管理员重置密码并撤销会话")
    db.commit()
    return project_user(db, user)


@router.post("/users/{user_id}/unlock")
def unlock(user_id: str, actor: Admin, db: DB) -> UserResponse:
    user = _find(db, user_id)
    auth.unlock_user(db, user, commit=False)
    _record(db, actor, user, "user_unlocked", "管理员解除登录锁定")
    db.commit()
    return project_user(db, user)


def _sessions(request: Request, db: Session, user_id: str | None, offset: int, limit: int | None,
              ) -> tuple[list[AuthSessionResponse], int]:
    now = datetime.now(timezone.utc)
    policy = auth_policy.resolve(db, request.app.state.runtime_settings)
    query = select(AuthSession, User).join(User, User.id == AuthSession.user_id).where(
        AuthSession.revoked_at.is_(None), AuthSession.expires_at > now, User.enabled.is_(True),
        AuthSession.last_used_at > now - timedelta(seconds=policy.session_idle_timeout_seconds),
        AuthSession.created_at > now - timedelta(seconds=policy.session_ttl_seconds),
    )
    if user_id:
        query = query.where(User.id == user_id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(query.order_by(AuthSession.last_used_at.desc(), AuthSession.id).offset(offset).limit(limit))
    token_hash = auth.hash_token(_cookie(request))
    items = [AuthSessionResponse(
        id=item.id, user_id=user.id, username=user.username, display_name=user.display_name, role=user.role,
        created_at=item.created_at, last_used_at=item.last_used_at, expires_at=item.expires_at,
        client_ip=item.client_ip, user_agent=item.user_agent, status="active", is_current=item.token_hash == token_hash,
    ) for item, user in rows]
    return items, total


@router.get("/sessions")
def list_sessions(request: Request, _actor: Admin, db: DB, user_id: str | None = None) -> list[AuthSessionResponse]:
    return _sessions(request, db, user_id, 0, None)[0]


@router.get("/sessions/page")
def page_sessions(request: Request, _actor: Admin, db: DB, user_id: str | None = None,
                  offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)) -> AuthSessionPageResponse:
    items, total = _sessions(request, db, user_id, offset, limit)
    return AuthSessionPageResponse(items=items, total=total, offset=offset, limit=limit)


@router.post("/users/{user_id}/sessions/{session_id}/revoke", status_code=204)
def revoke_one(user_id: str, session_id: str, actor: Admin, db: DB) -> Response:
    result = auth_sessions.revoke_session_by_id(db, user_id, session_id)
    if not result:
        raise HTTPException(404, "活动会话不存在或已失效")
    _record(db, actor, result[1], "session_revoked", "管理员撤销单个活动会话")
    db.commit()
    return Response(status_code=204)


@router.post("/users/{user_id}/revoke-sessions", status_code=204)
def revoke_all(user_id: str, actor: Admin, db: DB) -> Response:
    user = _find(db, user_id)
    auth.revoke_user_sessions(db, user_id, commit=False)
    _record(db, actor, user, "sessions_revoked", "管理员撤销所有活动会话")
    db.commit()
    return Response(status_code=204)
