"""模型请求的传输错误和退避策略。每次尝试都重新解析整个响应。"""
from __future__ import annotations

import errno
import http.client
import json
import random
import socket
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from functools import wraps
from typing import Any, BinaryIO


_MAX_RETRIES = 4
_MAX_WAIT = 120  # 单个模型步骤累计退避秒数，不含推理耗时。
_TRANSIENT_HTTP = {408, 429, 500, 502, 503, 504, 529}


class RequestFailure(Exception):
    def __init__(self, detail: str, reason: str | None = None, retry_after: float | None = None):
        super().__init__(detail)
        self.reason = reason
        self.retry_after = retry_after

    @classmethod
    def from_provider(cls, error: Any) -> RequestFailure:
        # 有些接口在已经返回 HTTP 200 后，通过流内事件报告失败。
        if not isinstance(error, Mapping):
            return cls(str(error))
        reason = None
        for code in (error.get("status"), error.get("code"), error.get("type")):
            if isinstance(code, int) and code in _TRANSIENT_HTTP:
                reason = f"HTTP {code}"
            elif code in ("rate_limit_exceeded", "rate_limit_error"):
                reason = "请求限流"
            elif code in ("server_is_overloaded", "overloaded_error", "server_error", "UNAVAILABLE"):
                reason = "服务暂时不可用"
            if reason:
                break
        return cls(str(error.get("message") or error), reason)


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _network_reason(exc: BaseException | str) -> str | None:
    if isinstance(exc, urllib.error.URLError):
        return _network_reason(exc.reason)
    if isinstance(exc, socket.gaierror):
        return "DNS 暂时不可用" if exc.errno == socket.EAI_AGAIN else None
    if isinstance(exc, TimeoutError):
        return "网络超时"
    if isinstance(exc, (http.client.IncompleteRead, ssl.SSLEOFError)):
        return "响应中途断开"
    if isinstance(exc, ConnectionError) or isinstance(exc, OSError) and exc.errno in {
        errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN,
    }:
        return "网络连接失败"
    return None


@contextmanager
def post(url: str, headers: Mapping[str, str], body: Mapping[str, Any], timeout: float) -> Iterator[BinaryIO]:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            yield response
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                detail = exc.read().decode(errors="replace")
            except (OSError, http.client.IncompleteRead):
                detail = str(exc.reason)
        status = f"HTTP {exc.code}"
        raise RequestFailure(f"{status}: {detail}", status if exc.code in _TRANSIENT_HTTP else None,
                             _retry_after(exc.headers.get("Retry-After") if exc.headers else None)) from exc
    except (OSError, http.client.IncompleteRead) as exc:
        raise RequestFailure(str(exc) or type(exc).__name__, _network_reason(exc)) from exc


def json_transport(url: str, headers: Mapping[str, str], body: Mapping[str, Any], timeout: float) -> Mapping[str, Any]:
    with post(url, headers, body, timeout) as response:
        payload = response.read().decode("utf-8")
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise RequestFailure("response was not valid JSON") from exc
    if not isinstance(data, dict):
        raise RequestFailure("response JSON must be an object")
    return data


def retry_model_request(error_type: type[Exception]):
    """只捕获模型传输失败。事件写入和工具执行中的异常不触发重发。"""
    def decorate(respond):
        @wraps(respond)
        def wrapped(self, *, messages, tools, event_sink=None):
            waited = 0.0
            for attempt in range(_MAX_RETRIES + 1):
                try:
                    return respond(self, messages=messages, tools=tools, event_sink=event_sink)
                except RequestFailure as exc:
                    if not exc.reason or attempt == _MAX_RETRIES:
                        raise error_type(str(exc)) from exc
                    delay = exc.retry_after
                    if delay is None:
                        delay = round(5 * 2**attempt * random.uniform(1, 1.25), 1)
                    if waited + delay > _MAX_WAIT:
                        raise error_type(str(exc)) from exc
                    if event_sink is not None:
                        event_sink({"type": "retry", "scope": "model_request", "reason": exc.reason,
                                    "retry_count": attempt + 1, "total_allowed": _MAX_RETRIES, "delay_seconds": delay,
                                    "message": f"{exc.reason}，{delay:g} 秒后重试模型请求（{attempt + 1}/{_MAX_RETRIES}）"})
                    waited += delay
                # 工作台可在等待期间停止，取消后不能再发一次请求。
                wait = getattr(self, "wait_before_retry", time.sleep)
                wait(delay)
        return wrapped
    return decorate
