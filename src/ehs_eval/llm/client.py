"""通用 OpenAI 兼容大模型客户端抽象层（支持结构化 Pydantic Schema 校验与本地审计缓存）。

设计约束：
1. 与具体模型厂商解耦：通过 `EHS_LLM_BASE_URL` / `EHS_LLM_API_KEY` / `EHS_LLM_MODEL` 可无缝接入任意强模型。
2. 严防旧版静默空响应事故：HTTP 200 但 `content` 为空或被截断 (`finish_reason == 'length'`) 一律显式捕获并重试/报错。
3. 原生支持 `complete_structured(response_model=...)`，自动剥离代码块围栏并通过 Pydantic v2 严格校验返回结构。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ehs_eval.config import WORKSPACE_DIR, load_dotenv_file

ModelT = TypeVar("ModelT", bound=BaseModel)


class LLMNotConfiguredError(RuntimeError):
    """当未配置 API Key 但尝试发起真实外部模型调用时抛出。"""


class LLMResponseError(RuntimeError):
    """当模型返回空内容、被截断或无法通过结构化 Schema 校验时抛出。"""


@dataclass(frozen=True)
class LLMConfig:
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4.1"
    timeout_seconds: float = 180.0
    max_retries: int = 3
    temperature: float = 0.2
    cache_enabled: bool = True
    cache_dir: Path = WORKSPACE_DIR / "llm_cache"
    stream: bool = False

    @classmethod
    def from_env(cls, dotenv_path: Path | None = None) -> LLMConfig:
        load_dotenv_file(dotenv_path)
        return cls(
            base_url=os.environ.get("EHS_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            api_key=os.environ.get("EHS_LLM_API_KEY", "").strip(),
            model=os.environ.get("EHS_LLM_MODEL", "gpt-4.1").strip(),
            timeout_seconds=float(os.environ.get("EHS_LLM_TIMEOUT_SECONDS", "180")),
            max_retries=int(os.environ.get("EHS_LLM_MAX_RETRIES", "3")),
            temperature=float(os.environ.get("EHS_LLM_TEMPERATURE", "0.2")),
            cache_enabled=os.environ.get("EHS_LLM_CACHE_ENABLED", "1").strip() not in ("0", "false", "no"),
            stream=os.environ.get("EHS_LLM_STREAM", "0").strip().lower() in ("1", "true", "yes"),
        )

    @classmethod
    def auditor_from_env(cls, dotenv_path: Path | None = None) -> LLMConfig | None:
        """读取可选独立审查模型配置（EHS_AUDITOR_MODEL 未配置时返回 None）。"""
        load_dotenv_file(dotenv_path)
        auditor_model = os.environ.get("EHS_AUDITOR_MODEL", "").strip()
        if not auditor_model:
            return None
        base_url = (
            os.environ.get("EHS_AUDITOR_BASE_URL", "").strip()
            or os.environ.get("EHS_LLM_BASE_URL", "https://api.openai.com/v1")
        ).rstrip("/")
        api_key = (
            os.environ.get("EHS_AUDITOR_API_KEY", "").strip()
            or os.environ.get("EHS_LLM_API_KEY", "").strip()
        )
        return cls(
            base_url=base_url,
            api_key=api_key,
            model=auditor_model,
            timeout_seconds=float(os.environ.get("EHS_AUDITOR_TIMEOUT_SECONDS", "180")),
            max_retries=int(os.environ.get("EHS_LLM_MAX_RETRIES", "3")),
            temperature=float(os.environ.get("EHS_AUDITOR_TEMPERATURE", "0.1")),
            cache_enabled=os.environ.get("EHS_LLM_CACHE_ENABLED", "1").strip() not in ("0", "false", "no"),
            stream=os.environ.get("EHS_AUDITOR_STREAM", "0").strip().lower() in ("1", "true", "yes"),
        )


class LLMResponse(BaseModel):
    content: str
    model: str
    finish_reason: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_chars: int = 0
    from_cache: bool = False


class LLMClient(Protocol):
    def complete_text(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        temperature: float | None = None,
        bypass_cache: bool = False,
        write_cache: bool = True,
        stream: bool | None = None,
    ) -> LLMResponse: ...

    def complete_structured(
        self,
        prompt: str,
        response_model: type[ModelT],
        *,
        system_prompt: str = "",
        temperature: float | None = None,
        bypass_cache: bool = False,
        write_cache: bool = True,
    ) -> ModelT: ...

    def complete_vision_structured(
        self,
        prompt: str,
        image_data_urls: list[str],
        response_model: type[ModelT],
        *,
        system_prompt: str = "",
        vision_model: str | None = None,
    ) -> ModelT: ...


def extract_json_payload(raw_text: str) -> str:
    """从模型响应中稳健提取 JSON 主体（兼容 ```json ... ``` 围栏）。"""
    txt = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\}|\[.*\])\s*```", txt, flags=re.DOTALL)
    if fence:
        return fence.group(1).strip()
    return txt


class OpenAICompatibleLLMClient:
    """标准 OpenAI Chat Completions 兼容客户端（支持多模态识图与原子缓存写入）。"""

    def __init__(self, config: LLMConfig | None = None) -> None:
        self.config = config or LLMConfig.from_env()

    def _cache_file(self, payload: dict) -> Path:
        key_obj = {"base_url": self.config.base_url, "payload": payload}
        digest = hashlib.sha256(
            json.dumps(key_obj, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return self.config.cache_dir / f"{digest}.json"

    def _write_cache_atomic(self, cfile: Path, result: LLMResponse) -> None:
        self.config.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=cfile.parent,
                prefix=f".{cfile.stem}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp.write(result.model_dump_json(indent=2))
                tmp.flush()
                tmp_path = Path(tmp.name)
            os.replace(tmp_path, cfile)
        except Exception:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def _build_text_payload(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        temperature: float | None = None,
    ) -> dict:
        temp = self.config.temperature if temperature is None else temperature
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return {
            "model": self.config.model,
            "messages": messages,
            "temperature": temp,
        }

    def cache_text_response(
        self,
        prompt: str,
        result: LLMResponse,
        *,
        system_prompt: str = "",
        temperature: float | None = None,
    ) -> None:
        """在外部审计门禁通过后，将已验真的文本响应原子写入本地缓存。"""
        if not self.config.cache_enabled:
            return
        req_payload = self._build_text_payload(
            prompt, system_prompt=system_prompt, temperature=temperature
        )
        self._write_cache_atomic(self._cache_file(req_payload), result)

    def _send_streaming_request(
        self,
        endpoint: str,
        headers: dict[str, str],
        req_payload: dict,
    ) -> LLMResponse:
        """发送 SSE 流式请求并聚合完整正文与推理字符统计（不传 stream_options 以兼容中转网关）。"""
        wire_payload = {**req_payload, "stream": True}
        wire_payload.pop("stream_options", None)
        read_timeout = min(120.0, max(30.0, self.config.timeout_seconds))
        timeout = httpx.Timeout(connect=15.0, read=read_timeout, write=30.0, pool=15.0)

        t0 = time.monotonic()
        returned_model: str | None = None
        finish_reason: str | None = None
        usage: dict = {}
        content_parts: list[str] = []
        reasoning_chars = 0

        with httpx.Client(timeout=timeout) as client:
            with client.stream("POST", endpoint, json=wire_payload, headers=headers) as resp:
                if resp.status_code >= 400:
                    resp.read()
                    resp.raise_for_status()
                for line in resp.iter_lines():
                    if time.monotonic() - t0 > self.config.timeout_seconds:
                        raise httpx.ReadTimeout(
                            f"Streaming wall timeout exceeded ({self.config.timeout_seconds}s)"
                        )
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        obj = json.loads(data_str)
                    except Exception:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if not returned_model and obj.get("model"):
                        returned_model = str(obj["model"])
                    if isinstance(obj.get("usage"), dict):
                        usage = obj["usage"]
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0] or {}
                    if choice.get("finish_reason"):
                        finish_reason = choice.get("finish_reason")
                    delta = choice.get("delta") or {}
                    rc = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    ct = delta.get("content") or ""
                    if rc:
                        reasoning_chars += len(rc)
                    if ct:
                        content_parts.append(ct)

        content = "".join(content_parts)
        if not content.strip():
            raise LLMResponseError(
                f"模型流式返回空内容 (HTTP 200, finish_reason={finish_reason}, reasoning_chars={reasoning_chars})"
            )
        if finish_reason == "length":
            raise LLMResponseError("模型流式输出因 token 上限被截断 (finish_reason=length)")

        return LLMResponse(
            content=content,
            model=returned_model or str(req_payload.get("model") or self.config.model),
            finish_reason=finish_reason,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            reasoning_chars=reasoning_chars,
            from_cache=False,
        )

    def _post_chat_completions(
        self,
        req_payload: dict,
        *,
        bypass_cache: bool = False,
        write_cache: bool = True,
        stream: bool | None = None,
    ) -> LLMResponse:
        cfile = self._cache_file(req_payload)
        if self.config.cache_enabled and not bypass_cache and cfile.exists():
            cached = json.loads(cfile.read_text(encoding="utf-8"))
            return LLMResponse(**{**cached, "from_cache": True})

        if not self.config.api_key:
            raise LLMNotConfiguredError(
                "尚未配置 EHS_LLM_API_KEY。请在项目根目录创建 .env（参考 .env.example）填入 API Key 与模型名。"
            )

        endpoint = (
            self.config.base_url
            if self.config.base_url.endswith("/chat/completions")
            else f"{self.config.base_url}/chat/completions"
        )
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        use_stream = self.config.stream if stream is None else stream

        last_err: Exception | None = None
        for attempt in range(self.config.max_retries):
            try:
                if use_stream:
                    result = self._send_streaming_request(endpoint, headers, req_payload)
                else:
                    with httpx.Client(timeout=self.config.timeout_seconds) as client:
                        resp = client.post(endpoint, json=req_payload, headers=headers)
                        resp.raise_for_status()
                        data = resp.json()

                    choice = (data.get("choices") or [{}])[0]
                    msg = choice.get("message") or {}
                    content = msg.get("content") or ""
                    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
                    finish_reason = choice.get("finish_reason")
                    if not content.strip():
                        raise LLMResponseError(
                            f"模型返回空内容 (HTTP 200, finish_reason={finish_reason})"
                        )
                    if finish_reason == "length":
                        raise LLMResponseError("模型输出因 token 上限被截断 (finish_reason=length)")

                    usage = data.get("usage") or {}
                    result = LLMResponse(
                        content=content,
                        model=data.get("model") or str(req_payload.get("model") or self.config.model),
                        finish_reason=finish_reason,
                        prompt_tokens=usage.get("prompt_tokens"),
                        completion_tokens=usage.get("completion_tokens"),
                        reasoning_chars=len(reasoning),
                        from_cache=False,
                    )
                if self.config.cache_enabled and write_cache:
                    self._write_cache_atomic(cfile, result)
                return result
            except httpx.HTTPStatusError as exc:
                last_err = exc
                status = exc.response.status_code if exc.response is not None else None
                if status in (400, 401, 403, 404):
                    raise LLMResponseError(
                        f"LLM 调用返回不可重试 HTTP {status} 错误: {exc}"
                    ) from exc
                if attempt + 1 < self.config.max_retries:
                    time.sleep(2 ** attempt)
            except Exception as exc:
                last_err = exc
                if attempt + 1 < self.config.max_retries:
                    time.sleep(2 ** attempt)

        raise LLMResponseError(f"LLM 调用在重试 {self.config.max_retries} 次后仍失败: {last_err}") from last_err

    def complete_text(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        temperature: float | None = None,
        bypass_cache: bool = False,
        write_cache: bool = True,
        stream: bool | None = None,
    ) -> LLMResponse:
        req_payload = self._build_text_payload(
            prompt, system_prompt=system_prompt, temperature=temperature
        )
        return self._post_chat_completions(
            req_payload, bypass_cache=bypass_cache, write_cache=write_cache, stream=stream
        )

    def complete_structured(
        self,
        prompt: str,
        response_model: type[ModelT],
        *,
        system_prompt: str = "",
        temperature: float | None = None,
        bypass_cache: bool = False,
        write_cache: bool = True,
    ) -> ModelT:
        schema_json = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
        augmented_system = (
            f"{system_prompt}\n\n"
            "你必须严格输出合法的 JSON 对象，不带任何解释文字，且严格符合以下 JSON Schema：\n"
            f"{schema_json}"
        ).strip()
        resp = self.complete_text(
            prompt,
            system_prompt=augmented_system,
            temperature=temperature,
            bypass_cache=bypass_cache,
            write_cache=write_cache,
        )
        cleaned = extract_json_payload(resp.content)
        try:
            return response_model.model_validate_json(cleaned)
        except ValidationError as exc:
            raise LLMResponseError(f"模型输出未能通过 {response_model.__name__} Schema 校验: {exc}") from exc

    def complete_vision_structured(
        self,
        prompt: str,
        image_data_urls: list[str],
        response_model: type[ModelT],
        *,
        system_prompt: str = "",
        vision_model: str | None = None,
        temperature: float | None = None,
        bypass_cache: bool = False,
        write_cache: bool = True,
    ) -> ModelT:
        schema_json = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
        augmented_system = (
            f"{system_prompt}\n\n"
            "你必须严格输出合法的 JSON 对象，不带任何解释文字，且严格符合以下 JSON Schema：\n"
            f"{schema_json}"
        ).strip()
        user_content: list[dict] = [
            {"type": "text", "text": prompt},
            *[{"type": "image_url", "image_url": {"url": u}} for u in image_data_urls],
        ]
        messages = [
            {"role": "system", "content": augmented_system},
            {"role": "user", "content": user_content},
        ]
        temp = self.config.temperature if temperature is None else temperature
        primary_model = (vision_model or os.environ.get("EHS_VISION_MODEL") or "qwen3.8-flash").strip()
        candidate_models = [primary_model]
        if self.config.model and self.config.model != primary_model:
            candidate_models.append(self.config.model)

        last_err: Exception | None = None
        for idx, model_name in enumerate(candidate_models):
            req_payload = {
                "model": model_name,
                "messages": messages,
                "temperature": temp,
            }
            try:
                resp = self._post_chat_completions(
                    req_payload, bypass_cache=bypass_cache, write_cache=write_cache
                )
                cleaned = extract_json_payload(resp.content)
                try:
                    return response_model.model_validate_json(cleaned)
                except ValidationError as exc:
                    raise LLMResponseError(
                        f"视觉模型输出未能通过 {response_model.__name__} Schema 校验: {exc}"
                    ) from exc
            except LLMResponseError as exc:
                last_err = exc
                cause = exc.__cause__
                status = (
                    cause.response.status_code
                    if isinstance(cause, httpx.HTTPStatusError) and cause.response is not None
                    else None
                )
                msg_low = str(exc).lower()
                is_model_unsupported = (
                    status in (400, 404, 422)
                    or "404" in msg_low
                    or "not found" in msg_low
                    or "unsupported" in msg_low
                    or "does not exist" in msg_low
                )
                if idx == 0 and len(candidate_models) > 1 and is_model_unsupported:
                    continue
                raise

        assert last_err is not None
        raise last_err


class MockLLMClient:
    """离线单元测试用确定性桩客户端（支持文本、结构化与多模态识图调用录制）。"""

    def __init__(self, canned_responses: list[str] | None = None) -> None:
        self._queue = list(canned_responses or [])
        self.calls: list[dict] = []

    def complete_text(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        temperature: float | None = None,
        bypass_cache: bool = False,
        write_cache: bool = True,
        stream: bool | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "kind": "text",
                "prompt": prompt,
                "system_prompt": system_prompt,
                "temperature": temperature,
                "bypass_cache": bypass_cache,
                "write_cache": write_cache,
                "stream": stream,
            }
        )
        if not self._queue:
            raise LLMResponseError("MockLLMClient 队列已耗尽")
        text = self._queue.pop(0)
        if not text.strip():
            raise LLMResponseError("MockLLMClient 模拟空响应拦截")
        return LLMResponse(content=text, model="mock-model", finish_reason="stop")

    def complete_structured(
        self,
        prompt: str,
        response_model: type[ModelT],
        *,
        system_prompt: str = "",
        temperature: float | None = None,
        bypass_cache: bool = False,
        write_cache: bool = True,
    ) -> ModelT:
        resp = self.complete_text(
            prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            bypass_cache=bypass_cache,
            write_cache=write_cache,
        )
        return response_model.model_validate_json(extract_json_payload(resp.content))

    def complete_vision_structured(
        self,
        prompt: str,
        image_data_urls: list[str],
        response_model: type[ModelT],
        *,
        system_prompt: str = "",
        vision_model: str | None = None,
    ) -> ModelT:
        self.calls.append(
            {
                "kind": "vision_structured",
                "prompt": prompt,
                "system_prompt": system_prompt,
                "image_count": len(image_data_urls),
                "vision_model": vision_model,
                "response_model": response_model.__name__,
            }
        )
        if not self._queue:
            raise LLMResponseError("MockLLMClient 队列已耗尽")
        text = self._queue.pop(0)
        if not text.strip():
            raise LLMResponseError("MockLLMClient 模拟空响应拦截")
        return response_model.model_validate_json(extract_json_payload(text))
