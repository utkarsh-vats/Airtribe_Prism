import hmac
import time

import jwt
from fastapi import Request
from pwdlib import PasswordHash

from app.errors import AuthenticationError, ServiceUnavailableError
from app.gateway.auth import parse_bearer
from app.settings import Settings

TOKEN_TTL_S = 30 * 60
_ALG = "HS256"
_WEAK_SECRETS = {"", "change-me"}


class AdminAuth:
    """Single admin from env; argon2 password check, HS256 JWT valid for 30 minutes."""

    def __init__(self, username: str, password_hash: str, secret: str) -> None:
        self._username = username
        self._hash = password_hash
        self._secret = secret
        self._hasher = PasswordHash.recommended()

    @classmethod
    def from_settings(cls, s: Settings) -> AdminAuth:
        return cls(
            s.admin_username,
            s.admin_password_hash.get_secret_value(),
            s.jwt_secret.get_secret_value(),
        )

    @property
    def configured(self) -> bool:
        return bool(self._hash) and self._secret not in _WEAK_SECRETS

    def login(self, username: str, password: str) -> tuple[str, int]:
        if not self.configured:
            raise ServiceUnavailableError("Admin login is not configured")
        user_ok = hmac.compare_digest(username.encode(), self._username.encode())
        pass_ok = self._hasher.verify(password, self._hash)  # always verify: constant-ish time
        if not (user_ok and pass_ok):
            raise AuthenticationError("Invalid username or password")
        now = int(time.time())
        claims = {"sub": self._username, "iat": now, "exp": now + TOKEN_TTL_S}
        return jwt.encode(claims, self._secret, algorithm=_ALG), TOKEN_TTL_S

    def verify(self, token: str) -> str:
        if not self.configured:
            raise ServiceUnavailableError("Admin login is not configured")
        try:
            claims = jwt.decode(
                token, self._secret, algorithms=[_ALG], options={"require": ["exp", "sub"]}
            )
        except jwt.PyJWTError:
            raise AuthenticationError("Invalid or expired admin token") from None
        return str(claims["sub"])


async def require_admin(request: Request) -> str:
    token = parse_bearer(request.headers.get("authorization"))
    if token is None:
        raise AuthenticationError("Missing admin token")
    admin: AdminAuth = request.app.state.admin
    return admin.verify(token)
