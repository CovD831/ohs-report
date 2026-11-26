"""针对通用大模型客户端抽象与结构化 Schema 输出守卫的测试。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from pydantic import BaseModel

from ehs_eval.llm import (
    LLMConfig,
    LLMNotConfiguredError,
    LLMResponseError,
    MockLLMClient,
    OpenAICompatibleLLMClient,
)


class _DummyExtraction(BaseModel):
    unit_name: str
    headcount: int


class _FakeStreamResponse:
    def __init__(self, status_code: int, lines: list[str], body_text: str = "") -> None:
        self.status_code = status_code
        self._lines = lines
        self._body_text = body_text
        self.request = httpx.Request("POST", "https://example.test/v1/chat/completions")

    def __enter__(self) -> _FakeStreamResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def iter_lines(self):
        yield from self._lines

    def read(self) -> bytes:
        return self._body_text.encode("utf-8")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=self.request,
                response=httpx.Response(self.status_code, request=self.request, text=self._body_text),
            )


class TestLLMClientAbstraction(unittest.TestCase):
    def test_unconfigured_api_key_raises_explicit_error(self) -> None:
        client = OpenAICompatibleLLMClient(
            LLMConfig(api_key="", cache_enabled=False)
        )
        with self.assertRaises(LLMNotConfiguredError):
            client.complete_text("测试提示词")

    def test_empty_response_is_strictly_rejected(self) -> None:
        """防止旧系统 HTTP 200 空串静默落库导致章节空白的事故重演。"""
        mock = MockLLMClient(["   \n  "])
        with self.assertRaises(LLMResponseError):
            mock.complete_text("生成第3章")

    def test_structured_output_parses_fenced_json_and_validates_schema(self) -> None:
        mock = MockLLMClient(
            [
                '```json\n{"unit_name": "不饱和聚酯树脂车间", "headcount": 46}\n```',
                '{"unit_name": "错误类型", "headcount": "not_an_int"}',
            ]
        )
        parsed = mock.complete_structured("提取单元定员", _DummyExtraction)
        self.assertEqual(parsed.unit_name, "不饱和聚酯树脂车间")
        self.assertEqual(parsed.headcount, 46)

        with self.assertRaises(Exception):
            mock.complete_structured("提取损坏JSON", _DummyExtraction)

    def test_streaming_sse_aggregates_content_reasoning_and_excludes_stream_options(self) -> None:
        captured_payloads: list[dict] = []
        sse_lines = [
            "",
            "data: " + json.dumps({"model": "Doubao-Seed-2.1-Pro-max", "choices": [{"delta": {"reasoning_content": "先思考"}}]}),
            "data: " + json.dumps({"choices": [{"delta": {"reasoning_content": "标准"}}]}),
            "data: " + json.dumps({"choices": [{"delta": {"content": "{\"ok\": "}}]}),
            "data: " + json.dumps({
                "choices": [{"delta": {"content": "true}"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 35},
            }),
            "data: [DONE]",
        ]

        def fake_stream(self_client, method, url, *, json=None, headers=None):
            captured_payloads.append(json or {})
            return _FakeStreamResponse(200, sse_lines)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = LLMConfig(
                base_url="https://example.test/v1",
                api_key="sk-test-secret",
                model="Doubao-Seed-2.1-Pro-max",
                max_retries=1,
                cache_enabled=True,
                cache_dir=Path(tmp) / "cache",
                stream=True,
            )
            cli = OpenAICompatibleLLMClient(cfg)
            with patch.object(httpx.Client, "stream", fake_stream):
                resp = cli.complete_text("测试流式", bypass_cache=True, write_cache=True)

            self.assertEqual(resp.content, '{"ok": true}')
            self.assertEqual(resp.reasoning_chars, 5)
            self.assertEqual(resp.prompt_tokens, 120)
            self.assertEqual(resp.completion_tokens, 35)
            self.assertEqual(resp.finish_reason, "stop")
            self.assertFalse(resp.from_cache)
            self.assertEqual(len(captured_payloads), 1)
            self.assertTrue(captured_payloads[0]["stream"])
            self.assertNotIn("stream_options", captured_payloads[0])

            # 验证命中缓存（即使不触发网络请求也直接读回一致结果）
            cached = cli.complete_text("测试流式", bypass_cache=False)
            self.assertTrue(cached.from_cache)
            self.assertEqual(cached.content, '{"ok": true}')
            self.assertEqual(cached.reasoning_chars, 5)

    def test_streaming_rejects_empty_length_and_http_error(self) -> None:
        def empty_stream(self_client, method, url, *, json=None, headers=None):
            return _FakeStreamResponse(200, [
                "data: " + json_dumps({"choices": [{"delta": {"reasoning_content": "仅思考无正文"}, "finish_reason": "stop"}]}),
                "data: [DONE]",
            ])

        json_dumps = json.dumps
        cfg = LLMConfig(base_url="https://example.test/v1", api_key="sk-test", model="m", max_retries=1, cache_enabled=False, stream=True)
        cli = OpenAICompatibleLLMClient(cfg)

        with patch.object(httpx.Client, "stream", empty_stream):
            with self.assertRaises(LLMResponseError):
                cli.complete_text("空内容")

        def length_stream(self_client, method, url, *, json=None, headers=None):
            return _FakeStreamResponse(200, [
                "data: " + json_dumps({"choices": [{"delta": {"content": "截断文本"}, "finish_reason": "length"}]}),
                "data: [DONE]",
            ])

        with patch.object(httpx.Client, "stream", length_stream):
            with self.assertRaises(LLMResponseError):
                cli.complete_text("截断")

        def error_stream(self_client, method, url, *, json=None, headers=None):
            return _FakeStreamResponse(404, [], '{"error":"model_not_found"}')

        with patch.object(httpx.Client, "stream", error_stream):
            with self.assertRaises(LLMResponseError):
                cli.complete_text("404模型不存在")


if __name__ == "__main__":
    unittest.main()
