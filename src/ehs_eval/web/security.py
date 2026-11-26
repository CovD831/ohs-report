"""Web 工作台访问鉴权与昂贵写接口防刷限流中间件 (`ehs_eval.web.security`)。

提供两层零侵入生产防护（均由环境变量驱动，默认完全兼容本地开发与全部单元测试）：
1. HTTP Basic Auth 访问保护：
   - 读取 `EHS_WEB_AUTH_USER`（默认 `"ehs"`）与 `EHS_WEB_AUTH_PASSWORD`（默认空 `""`）；
   - 当 `EHS_WEB_AUTH_PASSWORD` 未设置或为空时，全站鉴权透明放行；
   - 当配置非空口令时，除免鉴权健康探针 `/api/healthz` 外，所有页面与 `/api/*` 接口均校验
     标准 HTTP Basic Auth（使用 `secrets.compare_digest` 防止时序侧信道泄露），失败返回
     `401 Unauthorized` + `WWW-Authenticate: Basic realm="EHS Internal Workbench"`。
2. 滑动窗口防刷限流（Rate Limiter）：
   - 仅针对触发模型或大文件解析消耗的写接口生效：
     `POST /api/projects/upload`、`POST /api/projects/{pid}/generate`、`POST /api/projects/{pid}/sections/{sec_code}/rewrite`；
   - 按客户端真实 IP（优先解析反代注入的 `X-Forwarded-For` 首跳，回退 `X-Real-IP` / `request.client.host`）
     执行 60 秒滑动窗口计数；
   - 读取 `EHS_RATE_LIMIT_WRITE_RPM`（默认 `30` 次/分钟；设为 `<= 0` 可关闭），超限返回 `HTTP 429` 中文提示。
"""
from __future__ import annotations

import base64
import binascii
import math
import os
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

HEALTHZ_PATH = "/api/healthz"
BASIC_AUTH_REALM = 'Basic realm="EHS Internal Workbench"'
DEFAULT_AUTH_USER = "ehs"
DEFAULT_WRITE_RPM = 30
RATE_LIMIT_WINDOW_SECONDS = 60.0

_EXPENSIVE_WRITE_PATH_RE = re.compile(
    r"^/api/projects/(?:upload|[^/]+/generate|[^/]+/sections/[^/]+/rewrite)$"
)


@dataclass(frozen=True)
class WebSecuritySettings:
    """从环境变量读取的运行时安全配置。"""

    auth_user: str = DEFAULT_AUTH_USER
    auth_password: str = ""
    write_rpm: int = DEFAULT_WRITE_RPM

    @classmethod
    def from_env(cls) -> WebSecuritySettings:
        raw_user = os.environ.get("EHS_WEB_AUTH_USER", DEFAULT_AUTH_USER)
        auth_user = raw_user.strip() or DEFAULT_AUTH_USER
        auth_password = os.environ.get("EHS_WEB_AUTH_PASSWORD", "")

        raw_rpm = os.environ.get("EHS_RATE_LIMIT_WRITE_RPM", "").strip()
        if not raw_rpm:
            write_rpm = DEFAULT_WRITE_RPM
        else:
            try:
                write_rpm = int(raw_rpm)
            except ValueError:
                write_rpm = DEFAULT_WRITE_RPM

        return cls(
            auth_user=auth_user,
            auth_password=auth_password,
            write_rpm=write_rpm,
        )


def is_expensive_write_request(method: str, path: str) -> bool:
    """判断当前请求是否属于需要防刷保护的昂贵写接口。"""
    return method.upper() == "POST" and bool(_EXPENSIVE_WRITE_PATH_RE.fullmatch(path))


def extract_client_ip(request: Request) -> str:
    """提取客户端 IP，兼容 Caddy 等反向代理注入的 `X-Forwarded-For`。"""
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        first_hop = xff.split(",")[0].strip()
        if first_hop:
            return first_hop

    x_real_ip = request.headers.get("x-real-ip", "").strip()
    if x_real_ip:
        return x_real_ip

    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def verify_basic_auth_header(
    authorization_header: str | None,
    *,
    expected_user: str,
    expected_password: str,
) -> bool:
    """使用常量时间比较校验 HTTP Basic Auth 请求头。"""
    if not authorization_header:
        return False

    scheme, _, token = authorization_header.strip().partition(" ")
    if scheme.lower() != "basic" or not token.strip():
        return False

    try:
        decoded_bytes = base64.b64decode(token.strip().encode("ascii"), validate=True)
        decoded_text = decoded_bytes.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False

    username, sep, password = decoded_text.partition(":")
    if sep != ":":
        return False

    user_ok = secrets.compare_digest(username.encode("utf-8"), expected_user.encode("utf-8"))
    pass_ok = secrets.compare_digest(password.encode("utf-8"), expected_password.encode("utf-8"))
    return user_ok and pass_ok


def _unauthorized_response() -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"detail": "需要内部工作台访问授权，请输入正确的账号与密码。"},
        headers={
            "WWW-Authenticate": BASIC_AUTH_REALM,
            "Cache-Control": "no-store",
        },
    )


class SlidingWindowRateLimiter:
    """线程安全的按客户端 IP 滑动窗口限流器（适用于单进程多线程 Uvicorn）。"""

    def __init__(
        self,
        *,
        window_seconds: float = RATE_LIMIT_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.window_seconds = window_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}
        self._ops_since_gc = 0

    def allow(self, client_ip: str, limit: int) -> tuple[bool, int]:
        """校验 `client_ip` 在当前窗口内是否允许通过，返回 `(allowed, retry_after_seconds)`。"""
        if limit <= 0:
            return True, 0

        now = self._clock()
        cutoff = now - self.window_seconds

        with self._lock:
            self._ops_since_gc += 1
            if self._ops_since_gc >= 256:
                self._prune_stale_buckets(cutoff)
                self._ops_since_gc = 0

            bucket = self._buckets.get(client_ip)
            if bucket is None:
                bucket = deque()
                self._buckets[client_ip] = bucket

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= limit:
                retry_after = max(1, int(math.ceil(self.window_seconds - (now - bucket[0]))))
                return False, retry_after

            bucket.append(now)
            return True, 0

    def _prune_stale_buckets(self, cutoff: float) -> None:
        stale_keys: list[str] = []
        for ip, bucket in self._buckets.items():
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                stale_keys.append(ip)
        for ip in stale_keys:
            self._buckets.pop(ip, None)


def install_security_middlewares(
    application: FastAPI,
    *,
    rate_limiter: SlidingWindowRateLimiter | None = None,
) -> SlidingWindowRateLimiter:
    """向 FastAPI 应用挂载防刷限流与 HTTP Basic Auth 中间件。

    Starlette/FastAPI HTTP 中间件按注册逆序执行，因此：
    - 先注册限流中间件（内层）
    - 后注册 Basic Auth 中间件（最外层，优先拦截未认证请求，避免未授权流量消耗限流配额）
    """
    limiter = rate_limiter or SlidingWindowRateLimiter()
    application.state.rate_limiter = limiter

    @application.middleware("http")
    async def _expensive_write_rate_limit_middleware(request: Request, call_next):
        if is_expensive_write_request(request.method, request.url.path):
            settings = WebSecuritySettings.from_env()
            client_ip = extract_client_ip(request)
            allowed, retry_after = limiter.allow(client_ip, settings.write_rpm)
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": (
                            f"操作过于频繁，已触发接口防刷限流（上限 {settings.write_rpm} 次/分钟），"
                            f"请 {retry_after} 秒后再试。"
                        )
                    },
                    headers={"Retry-After": str(retry_after)},
                )
        return await call_next(request)

    @application.middleware("http")
    async def _http_basic_auth_middleware(request: Request, call_next):
        if request.url.path == HEALTHZ_PATH:
            return await call_next(request)

        settings = WebSecuritySettings.from_env()
        if not settings.auth_password:
            return await call_next(request)

        auth_header = request.headers.get("authorization")
        if not verify_basic_auth_header(
            auth_header,
            expected_user=settings.auth_user,
            expected_password=settings.auth_password,
        ):
            return _unauthorized_response()

        return await call_next(request)

    return limiter
