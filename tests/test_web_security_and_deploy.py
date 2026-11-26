"""Web 访问鉴权、防刷限流中间件与生产部署套件验证测试 (`tests/test_web_security_and_deploy.py`)。"""
from __future__ import annotations

import base64
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from fastapi.testclient import TestClient

from ehs_eval.web.app import create_app
from ehs_eval.web.security import (
    SlidingWindowRateLimiter,
    extract_client_ip,
    is_expensive_write_request,
    verify_basic_auth_header,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = REPO_ROOT / "deploy"


def _basic_auth_header(user: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


class TestWebSecurityMiddleware(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.workbench_dir = Path(self._tmp_dir.name) / "workbench"
        self.app = create_app(workbench_dir=self.workbench_dir, auto_seed=False)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self._tmp_dir.cleanup()

    def test_healthz_always_accessible_with_or_without_auth(self) -> None:
        # 1) 未配置密码时正常探活
        with patch.dict(os.environ, {"EHS_WEB_AUTH_PASSWORD": ""}, clear=False):
            res = self.client.get("/api/healthz")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json(), {"status": "ok", "service": "ehs-workbench"})

        # 2) 配置线上 Basic Auth 密码后，/api/healthz 仍必须免鉴权放行（供 Docker/Caddy 探活）
        with patch.dict(
            os.environ,
            {"EHS_WEB_AUTH_USER": "ehs", "EHS_WEB_AUTH_PASSWORD": "StrongProdPassword!2026"},
            clear=False,
        ):
            res = self.client.get("/api/healthz")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json(), {"status": "ok", "service": "ehs-workbench"})

    def test_basic_auth_transparent_when_password_unset_or_empty(self) -> None:
        env_without_pw = {k: v for k, v in os.environ.items() if k != "EHS_WEB_AUTH_PASSWORD"}
        with patch.dict(os.environ, env_without_pw, clear=True):
            self.assertEqual(self.client.get("/").status_code, 200)
            self.assertEqual(self.client.get("/api/projects").status_code, 200)

        with patch.dict(os.environ, {"EHS_WEB_AUTH_PASSWORD": ""}, clear=False):
            self.assertEqual(self.client.get("/").status_code, 200)
            self.assertEqual(self.client.get("/api/projects").status_code, 200)

    def test_basic_auth_enforced_when_password_set(self) -> None:
        env = {
            "EHS_WEB_AUTH_USER": "ehs_internal",
            "EHS_WEB_AUTH_PASSWORD": "Prod#Secret_9876",
        }
        with patch.dict(os.environ, env, clear=False):
            # 未携带凭据：首页与 API 均返回 401 + 标准 WWW-Authenticate realm
            for path in ("/", "/api/projects", "/api/standards/inspect?q=甲苯"):
                res = self.client.get(path)
                self.assertEqual(res.status_code, 401, f"路径 {path} 未被 Basic Auth 拦截")
                self.assertEqual(
                    res.headers.get("www-authenticate"),
                    'Basic realm="EHS Internal Workbench"',
                )

            # 错误密码 / 错误用户名 / 畸形认证头
            for bad_headers in (
                _basic_auth_header("ehs_internal", "wrong-password"),
                _basic_auth_header("wrong_user", "Prod#Secret_9876"),
                {"Authorization": "Bearer fake-token"},
                {"Authorization": "Basic !!!not-base64!!!"},
                {"Authorization": f"Basic {base64.b64encode(b'no_colon_here').decode('ascii')}"},
            ):
                res = self.client.get("/api/projects", headers=bad_headers)
                self.assertEqual(res.status_code, 401)
                self.assertEqual(
                    res.headers.get("www-authenticate"),
                    'Basic realm="EHS Internal Workbench"',
                )

            # 正确凭据放行
            ok_headers = _basic_auth_header("ehs_internal", "Prod#Secret_9876")
            self.assertEqual(self.client.get("/", headers=ok_headers).status_code, 200)
            self.assertEqual(self.client.get("/api/projects", headers=ok_headers).status_code, 200)

    def test_verify_basic_auth_header_uses_constant_time_compare_digest(self) -> None:
        with patch("ehs_eval.web.security.secrets.compare_digest", wraps=__import__("secrets").compare_digest) as spy:
            hdr = _basic_auth_header("ehs", "pass123")["Authorization"]
            self.assertTrue(verify_basic_auth_header(hdr, expected_user="ehs", expected_password="pass123"))
            self.assertGreaterEqual(spy.call_count, 2)

    def test_rate_limiter_protects_expensive_writes_per_ip(self) -> None:
        env = {
            "EHS_WEB_AUTH_PASSWORD": "",
            "EHS_RATE_LIMIT_WRITE_RPM": "2",
        }
        with patch.dict(os.environ, env, clear=False):
            ip_a = {"X-Forwarded-For": "203.0.113.10, 10.0.0.2"}
            ip_b = {"X-Forwarded-For": "203.0.113.99"}

            # 1) IP A 前两次昂贵写请求放行（即使目标项目不存在返回 404，也未被限流）
            r1 = self.client.post(
                "/api/projects/nonexistent/generate",
                json={"mode": "deterministic_only", "use_llm": False},
                headers=ip_a,
            )
            self.assertNotEqual(r1.status_code, 429)

            r2 = self.client.post(
                "/api/projects/nonexistent/sections/S01/rewrite",
                json={"instruction": "精简表述", "use_llm": False},
                headers=ip_a,
            )
            self.assertNotEqual(r2.status_code, 429)

            # 2) IP A 第 3 次触及 upload / generate / rewrite，直接返回 429 中文提示与 Retry-After
            r3 = self.client.post("/api/projects/upload", headers=ip_a)
            self.assertEqual(r3.status_code, 429)
            self.assertIn("限流", r3.json()["detail"])
            self.assertTrue(int(r3.headers.get("retry-after", "0")) >= 1)

            # 3) 独立 IP B 不受 IP A 影响
            r_b = self.client.post(
                "/api/projects/nonexistent/generate",
                json={"mode": "deterministic_only", "use_llm": False},
                headers=ip_b,
            )
            self.assertNotEqual(r_b.status_code, 429)

            # 4) 只读与常规非大模型接口不受写接口限流影响
            self.assertEqual(self.client.get("/api/projects", headers=ip_a).status_code, 200)
            self.assertEqual(self.client.get("/api/healthz", headers=ip_a).status_code, 200)

    def test_auth_runs_before_rate_limiter_so_unauthenticated_requests_do_not_consume_quota(self) -> None:
        env = {
            "EHS_WEB_AUTH_USER": "ehs",
            "EHS_WEB_AUTH_PASSWORD": "SecretPassword",
            "EHS_RATE_LIMIT_WRITE_RPM": "1",
        }
        with patch.dict(os.environ, env, clear=False):
            ip_headers = {"X-Forwarded-For": "198.51.100.50"}
            # 连续 3 次未认证攻击应均返回 401，而非耗尽该 IP 的限流配额
            for _ in range(3):
                r = self.client.post(
                    "/api/projects/nonexistent/generate",
                    json={"mode": "deterministic_only", "use_llm": False},
                    headers=ip_headers,
                )
                self.assertEqual(r.status_code, 401)

            # 携带正确认证的第一次请求仍能通过限流到达业务路由（404）
            ok_headers = {**ip_headers, **_basic_auth_header("ehs", "SecretPassword")}
            r_ok = self.client.post(
                "/api/projects/nonexistent/generate",
                json={"mode": "deterministic_only", "use_llm": False},
                headers=ok_headers,
            )
            self.assertEqual(r_ok.status_code, 404)

    def test_sliding_window_rate_limiter_window_expiry(self) -> None:
        now = [1000.0]
        limiter = SlidingWindowRateLimiter(window_seconds=60.0, clock=lambda: now[0])

        self.assertEqual(limiter.allow("1.2.3.4", 2), (True, 0))
        now[0] += 10.0
        self.assertEqual(limiter.allow("1.2.3.4", 2), (True, 0))
        allowed, retry_after = limiter.allow("1.2.3.4", 2)
        self.assertFalse(allowed)
        self.assertEqual(retry_after, 50)

        # 时间推进超过 60s 窗口后，旧记录过期恢复放行
        now[0] += 51.0
        self.assertEqual(limiter.allow("1.2.3.4", 2), (True, 0))

    def test_expensive_write_route_matcher_and_ip_extraction(self) -> None:
        self.assertTrue(is_expensive_write_request("POST", "/api/projects/upload"))
        self.assertTrue(is_expensive_write_request("POST", "/api/projects/demo/generate"))
        self.assertTrue(is_expensive_write_request("POST", "/api/projects/demo/sections/S01/rewrite"))
        self.assertFalse(is_expensive_write_request("GET", "/api/projects/demo/generate"))
        self.assertFalse(is_expensive_write_request("PUT", "/api/projects/demo/sections/S01"))
        self.assertFalse(is_expensive_write_request("POST", "/api/projects/demo/sections/S01/diff-decision"))

        class _FakeClient:
            host = "127.0.0.1"

        class _FakeReq:
            headers = {"x-forwarded-for": "198.51.100.7, 172.18.0.2"}
            client = _FakeClient()

        self.assertEqual(extract_client_ip(_FakeReq()), "198.51.100.7")  # type: ignore[arg-type]


class TestDeployBundleSuite(unittest.TestCase):
    def test_deploy_files_exist_and_meet_production_requirements(self) -> None:
        expected_files = [
            DEPLOY_DIR / "Dockerfile",
            DEPLOY_DIR / "docker-compose.yml",
            DEPLOY_DIR / "Caddyfile",
            DEPLOY_DIR / ".env.production.example",
            DEPLOY_DIR / "DEPLOY.md",
        ]
        for path in expected_files:
            self.assertTrue(path.is_file(), f"缺少生产部署文件: {path}")

        # 1. Dockerfile 检查（双阶段构建、中文字体、curl、单 worker）
        dockerfile = (DEPLOY_DIR / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("FROM node:20-alpine", dockerfile)
        self.assertIn("npm ci", dockerfile)
        self.assertIn("npm run build", dockerfile)
        self.assertIn("FROM python:3.12-slim", dockerfile)
        self.assertIn("fonts-noto-cjk", dockerfile)
        self.assertIn("curl", dockerfile)
        self.assertIn("pyproject.toml", dockerfile)
        self.assertIn("data/knowledge/", dockerfile)
        self.assertIn("src/ehs_eval/web/static/", dockerfile)
        self.assertIn("--host", dockerfile)
        self.assertIn("0.0.0.0", dockerfile)
        self.assertIn("--port", dockerfile)
        self.assertIn("8000", dockerfile)
        self.assertIn("--workers", dockerfile)
        self.assertRegex(dockerfile, r'"--workers",\s*"1"|--workers\s+1')
        self.assertIn("RLock", dockerfile)

        # 2. Caddyfile 检查
        caddyfile = (DEPLOY_DIR / "Caddyfile").read_text(encoding="utf-8")
        self.assertIn("{$EHS_DOMAIN:localhost}", caddyfile)
        self.assertIn("max_size 200MB", caddyfile)
        self.assertIn("encode zstd gzip", caddyfile)
        self.assertIn("reverse_proxy ehs-workbench:8000", caddyfile)
        self.assertIn("read_timeout 300s", caddyfile)

        # 3. docker-compose.yml YAML 结构与挂载/只读保护检查
        compose = yaml.safe_load((DEPLOY_DIR / "docker-compose.yml").read_text(encoding="utf-8"))
        services = compose["services"]
        self.assertIn("ehs-workbench", services)
        self.assertIn("caddy", services)

        wb = services["ehs-workbench"]
        self.assertEqual(wb["restart"], "unless-stopped")
        self.assertIn("healthcheck", wb)
        self.assertIn("/api/healthz", " ".join(wb["healthcheck"]["test"]))
        volumes = wb["volumes"]
        self.assertTrue(any("/app/data/workspace" in v for v in volumes))
        self.assertTrue(any("experience_flywheel.sqlite:/app/data/knowledge/experience_flywheel.sqlite" in v and not v.endswith(":ro") for v in volumes))
        self.assertTrue(any("standards_kb.sqlite:/app/data/knowledge/standards_kb.sqlite:ro" in v for v in volumes))

        caddy = services["caddy"]
        self.assertEqual(caddy["restart"], "unless-stopped")
        self.assertIn("80:80", caddy["ports"])
        self.assertIn("443:443", caddy["ports"])

        # 4. .env.production.example 绝不含真实密钥或密码
        env_example = (DEPLOY_DIR / ".env.production.example").read_text(encoding="utf-8")
        for key in (
            "EHS_DOMAIN=",
            "EHS_WEB_AUTH_USER=",
            "EHS_WEB_AUTH_PASSWORD=",
            "EHS_RATE_LIMIT_WRITE_RPM=",
            "EHS_LLM_BASE_URL=",
            "EHS_LLM_API_KEY=",
            "EHS_LLM_MODEL=",
        ):
            self.assertIn(key, env_example)
        self.assertRegex(env_example, r"(?m)^EHS_LLM_API_KEY=\s*$")
        self.assertRegex(env_example, r"(?m)^EHS_WEB_AUTH_PASSWORD=\s*$")

        # 5. DEPLOY.md 关键一键部署命令存在
        deploy_md = (DEPLOY_DIR / "DEPLOY.md").read_text(encoding="utf-8")
        self.assertIn("docker compose -f deploy/docker-compose.yml up -d --build", deploy_md)
        self.assertIn("80/TCP", deploy_md)
        self.assertIn("443/TCP", deploy_md)
        self.assertIn("A 记录", deploy_md)


if __name__ == "__main__":
    unittest.main()
