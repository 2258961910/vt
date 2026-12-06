"""OpenAI 兼容接口的最小客户端（仅标准库，便于零依赖跑通）。

支持 LM Studio / Ollama(/v1) / llama.cpp(llama-server) / vLLM / 各类云 API。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass


class ApiError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body

    @property
    def retryable(self) -> bool:
        return self.status is None or self.status == 429 or (self.status or 0) >= 500

    @property
    def bad_request(self) -> bool:
        return self.status == 400


@dataclass
class ChatResult:
    content: str
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    finish_reason: str = ""
    raw: dict | None = None

    @property
    def empty(self) -> bool:
        return not (self.content or "").strip()


class OpenAICompatClient:
    def __init__(
        self,
        api_base: str,
        api_key: str = "not-needed",
        timeout: float = 120.0,
        proxy: str = "none",
        retries: int = 2,
    ):
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key or "not-needed"
        self.timeout = timeout
        self.retries = max(0, int(retries))

        if proxy in ("none", "", None):
            handlers = [urllib.request.ProxyHandler({})]
        elif proxy == "system":
            handlers = []
        else:
            handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})]
        self._opener = urllib.request.build_opener(*handlers)

    # ---------------- low level ----------------

    def _headers(self) -> dict:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }

    def _request(self, method: str, path: str, payload: dict | None = None,
                 timeout: float | None = None) -> dict:
        url = f"{self.api_base}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, headers=self._headers(), method=method)
        try:
            with self._opener.open(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            raise ApiError(f"HTTP {e.code} {url}: {body[:500]}", status=e.code, body=body) from None
        except urllib.error.URLError as e:
            raise ApiError(f"无法连接 {url}: {e.reason}") from None
        except TimeoutError:
            raise ApiError(f"请求超时 {timeout or self.timeout}s: {url}") from None

        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            raise ApiError(f"响应不是 JSON: {raw[:300]}", body=raw) from None

    def _with_retry(self, fn):
        last: ApiError | None = None
        for attempt in range(self.retries + 1):
            try:
                return fn()
            except ApiError as e:
                last = e
                if not e.retryable or attempt >= self.retries:
                    raise
                time.sleep(min(2.0 ** attempt, 8.0))
        raise last  # pragma: no cover

    # ---------------- api ----------------

    def list_models(self, timeout: float = 3.0) -> list[str]:
        data = self._request("GET", "/models", timeout=timeout)
        items = data.get("data") or data.get("models") or []
        ids = []
        for it in items:
            if isinstance(it, dict):
                mid = it.get("id") or it.get("name")
                if mid:
                    ids.append(str(mid))
        return ids

    def chat(
        self,
        messages: list[dict],
        model: str,
        temperature: float = 0.2,
        max_tokens: int = 2048,
        extra_body: dict | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        payload: dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if extra_body:
            payload.update(extra_body)

        def call():
            return self._request("POST", "/chat/completions", payload, timeout=timeout)

        data = self._with_retry(call)
        choices = data.get("choices") or []
        message = (choices[0] or {}).get("message", {}) if choices else {}
        content = message.get("content") or ""
        if isinstance(content, list):  # 少数服务返回分段结构
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        usage = data.get("usage") or {}
        return ChatResult(
            content=content,
            model=data.get("model", model),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            finish_reason=(choices[0] or {}).get("finish_reason", "") if choices else "",
            raw=data,
        )
