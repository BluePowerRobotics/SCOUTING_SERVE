"""登录口令与会话令牌（D-122）。

安全取舍（每条都对应一条现场要求）：

- 口令只以 **scrypt 派生值**落盘（``data/auth.json``），绝不留明文；
- 会话令牌是 32 字节 ``secrets.token_urlsafe``，服务端只存 SHA-256，**内存保存**：
  进程重启即全体失效（1 小时本来也短，重启是运维动作）；
- 有效期固定 1 小时（用户裁决），前端到期自动重新输口令；
- 登录失败按 IP 限频（10 次/分钟），防在线猜口令；成功即清零；
- 用标准库，不新增依赖：现场 ``pip install`` 装不上是真实风险（E-29 同类教训）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..paths import auth_path

SESSION_TTL_SECONDS = 3600
TOKEN_BYTES = 32
MAX_ACTIVE_TOKENS = 512

# scrypt 参数：N=2^14 / r=8 / p=1 在 8G 笔记本上单次约 30~60ms，足够慢又不会卡现场
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SALT_BYTES = 16
MIN_PASSWORD_LEN = 4
MAX_PASSWORD_LEN = 128


def _b64e(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def hash_password(password: str, *, salt: bytes | None = None) -> dict[str, Any]:
    """把口令转成可落盘的记录（只含派生值，不含口令本身）。"""
    if not MIN_PASSWORD_LEN <= len(password) <= MAX_PASSWORD_LEN:
        raise ValueError(f"口令长度必须在 {MIN_PASSWORD_LEN}~{MAX_PASSWORD_LEN} 位之间")
    salt = salt or secrets.token_bytes(SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return {
        "v": 1,
        "algo": "scrypt",
        "n": SCRYPT_N,
        "r": SCRYPT_R,
        "p": SCRYPT_P,
        "salt": _b64e(salt),
        "hash": _b64e(digest),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def verify_password(password: str, record: dict[str, Any] | None) -> bool:
    """常数时间校验；记录损坏一律当失败（不抛异常，避免把内部细节带上公网）。"""
    if not record:
        return False
    try:
        salt = _b64d(str(record["salt"]))
        expected = _b64d(str(record["hash"]))
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(record.get("n", SCRYPT_N)),
            r=int(record.get("r", SCRYPT_R)),
            p=int(record.get("p", SCRYPT_P)),
            dklen=len(expected),
        )
    except (KeyError, TypeError, ValueError, OSError):
        return False
    return hmac.compare_digest(digest, expected)


def load_record(path: Path | None = None) -> dict[str, Any] | None:
    """读口令记录；文件不存在 = 还没设置口令（登录返回 503 并告诉用户怎么设）。"""
    target = path or auth_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        record = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return record if isinstance(record, dict) else None


def is_configured(path: Path | None = None) -> bool:
    return load_record(path) is not None


def write_password_hash(password: str, path: Path | None = None) -> Path:
    """写口令文件（仅 ``scripts/set-password.py`` 调用）；返回实际路径。"""
    target = path or auth_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    record = hash_password(password)
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


class TokenStore:
    """进程内会话表：只存令牌的 SHA-256，泄漏内存也拿不到可直接用的令牌。

    每条会话带可选身份（D-154：队员码登录 → ``{"key": "member_03", "name": "队员03"}``；
    公共口令登录 → ``None``）。
    """

    def __init__(self, ttl_seconds: int = SESSION_TTL_SECONDS) -> None:
        self.ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        self._tokens: dict[str, tuple[float, dict[str, Any] | None]] = {}

    @staticmethod
    def _key(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def issue(
        self,
        member: dict[str, Any] | None = None,
        *,
        now: float | None = None,
    ) -> tuple[str, float]:
        """发一枚新令牌，返回 ``(token, expires_at_epoch)``；令牌本身只在这里出现一次。"""
        token = secrets.token_urlsafe(TOKEN_BYTES)
        current = time.time() if now is None else now
        expires = current + self.ttl_seconds
        with self._lock:
            self._prune(current)
            self._tokens[self._key(token)] = (expires, member)
            while len(self._tokens) > MAX_ACTIVE_TOKENS:
                oldest = min(self._tokens, key=lambda key: self._tokens[key][0])
                self._tokens.pop(oldest, None)
        return token, expires

    def is_valid(
        self, token: str | None, *, now: float | None = None
    ) -> tuple[float, dict[str, Any] | None] | None:
        """有效返回 ``(到期时间 epoch, 身份)``，无效/过期返回 None。"""
        if not token:
            return None
        current = time.time() if now is None else now
        key = self._key(token)
        with self._lock:
            entry = self._tokens.get(key)
            if entry is None:
                return None
            expires, member = entry
            if expires <= current:
                self._tokens.pop(key, None)
                return None
            return expires, member

    def revoke(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            self._tokens.pop(self._key(token), None)

    def revoke_member(self, member_key: str) -> int:
        """撤销某成员已签发的全部令牌（改码后旧会话立即失效）；返回撤销数量。

        令牌条目里带着登录时的 ``member``（``{"key","name"}``）；公共口令令牌
        ``member=None`` 不受影响。管理员改队员码时调用，避免「旧码已废、旧令牌还能用」。
        """
        if not member_key:
            return 0
        with self._lock:
            revoked = [
                key
                for key, (_expires, member) in self._tokens.items()
                if isinstance(member, dict) and member.get("key") == member_key
            ]
            for key in revoked:
                self._tokens.pop(key, None)
        return len(revoked)

    def clear(self) -> None:
        with self._lock:
            self._tokens.clear()

    def _prune(self, now: float) -> None:
        expired = [key for key, (expires, _member) in self._tokens.items() if expires <= now]
        for key in expired:
            self._tokens.pop(key, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._tokens)


TOKENS = TokenStore()


def expires_in_seconds(expires_at: float, *, now: float | None = None) -> int:
    current = time.time() if now is None else now
    return max(0, int(round(expires_at - current)))


def utc_iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
