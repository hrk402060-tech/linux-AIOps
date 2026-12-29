"""Classify monitoring failures without persisting SSH or command output."""

from cryptography.exceptions import InvalidTag
from paramiko import AuthenticationException, SSHException

from src.schemas.monitoring_fleet import FailureKind
from src.services.crypto import CredentialCryptoError
from src.services.scan_engine import ScanCollectionError, _connection_error_message

AUTH = ("SSH 登录认证失败", "SSH 私钥格式无效", "SSH 凭据不可用")
TRANSPORT = ("SSH 端口无法连接", "SSH 连接超时", "SSH 网络连接失败", "SSH 连接中断")
COLLECTION = "只读 SSH 采集失败"


def failure_message(error: Exception) -> str:
    if isinstance(error, (CredentialCryptoError, InvalidTag)):
        return "SSH 凭据不可用，请重新检查认证信息"
    if isinstance(error, EOFError):
        return "SSH 连接中断，未取得本次监控指标"
    if isinstance(error, (AuthenticationException, OSError, SSHException)):
        return _connection_error_message(error)
    if isinstance(error, ScanCollectionError):
        cause = error.__cause__
        if isinstance(cause, (OSError, SSHException, ValueError)):
            safe_message = _connection_error_message(cause)
            if str(error) == safe_message:
                return safe_message
        # Support callers that pass only the sanitized connection error.
        for prefix in (*AUTH, *TRANSPORT, "SSH 连接失败"):
            if str(error).startswith(prefix):
                return prefix
    return f"{COLLECTION}：{type(error).__name__}"


def failure_kind(message: str | None) -> FailureKind | None:
    if message and message.startswith(AUTH):
        return "authentication"
    if message and message.startswith((*TRANSPORT, "SSH 连接失败")):
        return "ssh"
    if message and message.startswith(COLLECTION):
        return "collection"
    return None
