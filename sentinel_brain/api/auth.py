"""Authentication and roles (Phase 5, D-010, D-045; contract in docs/API.md "Auth").

`POST /api/auth/login` checks the single seeded user (`ADMIN_USERNAME` / `ADMIN_PASSWORD`, role
`admin`, D-002) and returns an HS256 JWT with claims `sub`, `role`, `iat`, `exp`. Routes declare
the minimum role with `require_viewer` / `require_operator` / `require_admin`
(viewer < operator < admin). `/ws` validates `?token=` with `ws_user`.

When auth is disabled (`JWT_SECRET` or `ADMIN_PASSWORD` unset, D-045) every request acts as the
admin user and login answers 501.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Final, Literal, cast

import jwt
from fastapi import APIRouter, Depends, Request, WebSocket
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.state import AppState, get_state, get_ws_state
from sentinel_brain.settings import BrainSettings

log = logging.getLogger(__name__)

Role = Literal["viewer", "operator", "admin"]
ROLE_RANK: Final[dict[str, int]] = {"viewer": 0, "operator": 1, "admin": 2}
JWT_ALGORITHM: Final = "HS256"
REQUIRED_CLAIMS: Final = ("sub", "role", "iat", "exp")
JWT_LEEWAY_S: Final = 10  # clock skew tolerance for exp/iat
# Login rate limit per client IP (docs/API.md: "Rate-limited per client IP").
LOGIN_MAX_FAILURES: Final = 5
LOGIN_WINDOW_S: Final = 60.0
LOGIN_MAX_TRACKED_CLIENTS: Final = 10_000
BAD_CREDENTIALS: Final = "invalid username or password"


@dataclass(frozen=True, slots=True)
class User:
    username: str
    role: Role


def admin_user(settings: BrainSettings) -> User:
    return User(username=settings.admin_username, role="admin")


def log_auth_mode(settings: BrainSettings) -> None:
    """Call once at startup: warns when auth is disabled (D-045)."""
    if settings.auth_enabled:
        log.info("auth enabled: JWT login required for every /api route but /api/health")
    else:
        log.warning(
            "AUTH DISABLED: JWT_SECRET or ADMIN_PASSWORD not set; every request acts as admin "
            "user %r (D-045). Never run like this outside localhost.",
            settings.admin_username,
        )


# ---- tokens -------------------------------------------------------------------------------------


def issue_token(settings: BrainSettings, user: User, now: float | None = None) -> str:
    if not settings.jwt_secret:
        raise RuntimeError("issue_token needs JWT_SECRET")
    iat = int(time.time() if now is None else now)
    claims = {
        "sub": user.username,
        "role": user.role,
        "iat": iat,
        "exp": iat + settings.token_ttl_s,
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=JWT_ALGORITHM)


def decode_token(settings: BrainSettings, token: str) -> User | None:
    """The token's user, or None when it is malformed, badly signed, expired or has an unknown
    role. Never raises."""
    if not settings.jwt_secret or not token:
        return None
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[JWT_ALGORITHM],
            options={"require": list(REQUIRED_CLAIMS)},
            leeway=JWT_LEEWAY_S,
        )
    except jwt.PyJWTError as exc:
        log.debug("rejected token: %s", type(exc).__name__)
        return None
    sub, role = claims.get("sub"), claims.get("role")
    if not isinstance(sub, str) or not sub or role not in ROLE_RANK:
        return None
    return User(username=sub, role=cast(Role, role))


# ---- dependencies -------------------------------------------------------------------------------

_bearer = HTTPBearer(auto_error=False, description="JWT from POST /api/auth/login")


def _unauthenticated(message: str) -> StarletteHTTPException:
    # The error handler turns this into {"error": {"code": "unauthenticated", ...}} and keeps the
    # WWW-Authenticate header.
    return StarletteHTTPException(401, detail=message, headers={"WWW-Authenticate": "Bearer"})


async def current_user(
    state: Annotated[AppState, Depends(get_state)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    """The caller: admin when auth is disabled, else the user of a valid Bearer token (401)."""
    settings = state.settings
    if not settings.auth_enabled:
        return admin_user(settings)
    if credentials is None:
        raise _unauthenticated("missing bearer token")
    user = decode_token(settings, credentials.credentials)
    if user is None:
        raise _unauthenticated("invalid or expired token")
    return user


def require_role(minimum: Role) -> Callable[[User], Awaitable[User]]:
    """Dependency factory: the current user if their role is at least `minimum`, else 403."""

    async def dependency(user: Annotated[User, Depends(current_user)]) -> User:
        if ROLE_RANK[user.role] < ROLE_RANK[minimum]:
            raise ApiError(
                403,
                "forbidden",
                f"role {user.role!r} may not do this; {minimum!r} or higher required",
                {"required_role": minimum, "role": user.role},
            )
        return user

    dependency.__name__ = f"require_{minimum}"
    return dependency


require_viewer = require_role("viewer")
require_operator = require_role("operator")
require_admin = require_role("admin")

ViewerDep = Annotated[User, Depends(require_viewer)]
OperatorDep = Annotated[User, Depends(require_operator)]
AdminDep = Annotated[User, Depends(require_admin)]


def ws_user(websocket: WebSocket) -> User | None:
    """The WebSocket caller from `?token=<JWT>`; admin when auth is disabled; None if invalid."""
    settings = get_ws_state(websocket).settings
    if not settings.auth_enabled:
        return admin_user(settings)
    return decode_token(settings, websocket.query_params.get("token", ""))


# ---- login rate limit ---------------------------------------------------------------------------


class LoginRateLimiter:
    """At most `max_failures` failed logins per client within `window_s`; then 429 until the
    oldest failure leaves the window. A successful login clears the client's failures."""

    def __init__(
        self,
        max_failures: int = LOGIN_MAX_FAILURES,
        window_s: float = LOGIN_WINDOW_S,
        clock: Callable[[], float] = time.monotonic,
        max_clients: int = LOGIN_MAX_TRACKED_CLIENTS,
    ) -> None:
        self.max_failures = max_failures
        self.window_s = window_s
        self._clock = clock
        self._max_clients = max_clients
        self._failures: dict[str, deque[float]] = {}

    def _recent(self, client: str, now: float) -> deque[float] | None:
        q = self._failures.get(client)
        if q is None:
            return None
        while q and now - q[0] >= self.window_s:
            q.popleft()
        if not q:
            del self._failures[client]
            return None
        return q

    def retry_after(self, client: str) -> float | None:
        """Seconds until the client may try again, or None when not limited."""
        now = self._clock()
        q = self._recent(client, now)
        if q is None or len(q) < self.max_failures:
            return None
        return max(0.0, self.window_s - (now - q[0]))

    def failure(self, client: str) -> None:
        now = self._clock()
        if client not in self._failures and len(self._failures) >= self._max_clients:
            self._prune(now)
        q = self._recent(client, now)
        if q is None:
            q = self._failures[client] = deque(maxlen=self.max_failures)
        q.append(now)

    def success(self, client: str) -> None:
        self._failures.pop(client, None)

    def _prune(self, now: float) -> None:
        for client in list(self._failures):
            self._recent(client, now)
        if len(self._failures) >= self._max_clients:  # still full: forget the oldest entries
            for client in sorted(self._failures, key=lambda c: self._failures[c][-1])[
                : len(self._failures) // 2
            ]:
                del self._failures[client]


def login_limiter(request: Request) -> LoginRateLimiter:
    """The app's limiter (created on first use; tests may set `app.state.login_limiter`)."""
    limiter = getattr(request.app.state, "login_limiter", None)
    if not isinstance(limiter, LoginRateLimiter):
        limiter = LoginRateLimiter()
        request.app.state.login_limiter = limiter
    return limiter


def client_ip(request: Request) -> str:
    return request.client.host if request.client is not None else "unknown"


# ---- login --------------------------------------------------------------------------------------


def _same(given: str, expected: str) -> bool:
    """Constant-time comparison that does not leak the expected length either."""
    a = hashlib.sha256(given.encode("utf-8")).digest()
    b = hashlib.sha256(expected.encode("utf-8")).digest()
    return hmac.compare_digest(a, b)


def check_credentials(settings: BrainSettings, username: str, password: str) -> User | None:
    if not settings.admin_password:
        return None
    # Both comparisons always run: unknown user and wrong password take the same time.
    user_ok = _same(username, settings.admin_username)
    password_ok = _same(password, settings.admin_password)
    return admin_user(settings) if user_ok & password_ok else None


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class UserOut(BaseModel):
    username: str
    role: Role


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - OAuth token type, not a secret
    expires_in: int
    user: UserOut


router = APIRouter(prefix="/api/auth", tags=["auth"])


class AuthConfig(BaseModel):
    auth_required: bool


@router.get("/config", response_model=AuthConfig)
async def auth_config(state: Annotated[AppState, Depends(get_state)]) -> AuthConfig:
    """Public: whether a login is needed (the dashboard probes this before signing in)."""
    return AuthConfig(auth_required=state.settings.auth_enabled)


@router.post("/login", response_model=LoginResponse)
async def login(
    body: LoginRequest,
    request: Request,
    state: Annotated[AppState, Depends(get_state)],
) -> LoginResponse:
    settings = state.settings
    if not settings.auth_enabled:
        raise ApiError(
            501,
            "not_implemented",
            "authentication is disabled on this brain (JWT_SECRET/ADMIN_PASSWORD not set); "
            "every request already acts as the admin user",
        )
    limiter = login_limiter(request)
    client = client_ip(request)
    wait = limiter.retry_after(client)
    if wait is not None:
        seconds = max(1, int(wait + 0.999))
        raise StarletteHTTPException(
            429,
            detail=f"too many failed logins; retry in {seconds} s",
            headers={"Retry-After": str(seconds)},
        )
    user = check_credentials(settings, body.username, body.password)
    if user is None:
        limiter.failure(client)
        log.warning("failed login from %s", client)
        raise _unauthenticated(BAD_CREDENTIALS)
    limiter.success(client)
    log.info("login: %s (%s) from %s", user.username, user.role, client)
    return LoginResponse(
        access_token=issue_token(settings, user),
        expires_in=settings.token_ttl_s,
        user=UserOut(username=user.username, role=user.role),
    )
