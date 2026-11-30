# -*- coding: utf-8 -*-
"""Qoder CN SDK 流式适配：异步客户端桥接为工作台同步事件流。"""
from __future__ import annotations

import asyncio
import os
import queue
import re
import threading
from typing import Callable, Iterator, Optional

from . import config


def _sdk():
    try:
        import qodercn_agent_sdk as sdk
    except ImportError as exc:
        raise RuntimeError("未安装 qodercn-agent-sdk，请按 requirements.txt 安装") from exc
    return sdk


def _secret_values() -> list[str]:
    values = []
    secret_keys = {config.QODERCN_PAT_ENV.upper()}
    for key, value in os.environ.items():
        if value and len(value) >= 4 and (
            key.upper() in secret_keys
            or any(word in key.upper() for word in ("TOKEN", "SECRET", "PASSWORD", "API_KEY", "CREDENTIAL"))
        ):
            values.append(value)
    return sorted(values, key=len, reverse=True)


def sanitize_error(value: object, limit: int = 600) -> str:
    text = str(value or "未知错误")
    for secret in _secret_values():
        text = text.replace(secret, "***")
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer ***", text)
    text = re.sub(r"(?i)(access[_-]?token|personal[_-]?access[_-]?token|api[_-]?key)\s*[:=]\s*\S+", r"\1=***", text)
    return text[:limit] + ("…" if len(text) > limit else "")


def resolve_auth():
    sdk = _sdk()
    if config.QODERCN_AUTH_MODE == "cli":
        return sdk.qodercli_auth()
    if config.QODERCN_AUTH_MODE == "env":
        if not os.environ.get(config.QODERCN_PAT_ENV):
            raise RuntimeError(f"环境变量 {config.QODERCN_PAT_ENV} 未设置")
        return sdk.access_token_from_env(config.QODERCN_PAT_ENV)
    if os.environ.get(config.QODERCN_PAT_ENV):
        return sdk.access_token_from_env(config.QODERCN_PAT_ENV)
    if os.environ.get(sdk.DEFAULT_ACCESS_TOKEN_ENV_VAR):
        return sdk.access_token_from_env(sdk.DEFAULT_ACCESS_TOKEN_ENV_VAR)
    return sdk.qodercli_auth()


def build_options(model: str | None = None, resume_session: str | None = None, stderr: Callable[[str], None] | None = None):
    sdk = _sdk()
    return sdk.QoderAgentOptions(
        cwd=str(config.PROJECT_ROOT),
        model=config.normalize_model(model),
        resume=resume_session,
        auth=resolve_auth(),
        permission_mode=config.QODERCN_PERMISSION_MODE,
        allow_dangerously_skip_permissions=config.QODERCN_PERMISSION_MODE == "bypassPermissions",
        system_prompt={"type": "preset", "preset": "qodercli"},
        setting_sources=["user", "project", "local"],
        include_partial_messages=True,
        cli_path=config.QODERCN_CLI_PATH or None,
        stderr=stderr,
    )


def _detail(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    for key in ("file_path", "path", "command", "url", "pattern", "description", "query"):
        value = payload.get(key)
        if value:
            text = sanitize_error(value, 160).replace("\n", " ")
            return text
    return ""


def _tool_result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [str(item.get("text", "")) for item in content if isinstance(item, dict)]
        return "\n".join(part for part in parts if part)
    return "" if content is None else str(content)


class QoderStream:
    """一次 Qoder 会话轮次，事件形状与 ClaudeStream 保持一致。"""

    def __init__(
        self,
        prompt: str,
        resume_session: Optional[str] = None,
        model: str | None = None,
        client_factory: Callable[[object], object] | None = None,
        options_factory: Callable[..., object] | None = None,
    ):
        self.prompt = prompt
        self.resume_session = resume_session
        self.model = config.normalize_model(model)
        self.session_id: Optional[str] = resume_session
        self.exit_code: Optional[int] = None
        self._client_factory = client_factory
        self._options_factory = options_factory or build_options
        self._queue: queue.Queue[dict] = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._task: Optional[asyncio.Task] = None
        self._client = None
        self._started = False
        self._stop_requested = threading.Event()
        self._pending_tools: dict[str, str] = {}
        self._streamed_messages: set[str] = set()
        self._stderr_lines: list[str] = []

    def __iter__(self) -> Iterator[dict]:
        if self._started:
            raise RuntimeError("QoderStream 不可重复迭代，请重新创建实例")
        self._started = True
        self._thread = threading.Thread(target=self._thread_main, name="qoder-sdk-stream", daemon=True)
        self._thread.start()
        while True:
            event = self._queue.get()
            yield event
            if event["kind"] == "exit":
                break

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._run())
        except Exception as exc:
            self._queue.put({"kind": "fatal", "line": sanitize_error(exc)})
            self._queue.put({"kind": "exit", "code": 1})

    def _on_stderr(self, line: str) -> None:
        safe = sanitize_error(line, 300)
        if len(self._stderr_lines) < 50:
            self._stderr_lines.append(safe)
        self._queue.put({"kind": "stderr", "line": safe})

    async def _run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.current_task()
        options = self._options_factory(model=self.model, resume_session=self.resume_session, stderr=self._on_stderr)
        sdk = _sdk()
        client = self._client_factory(options) if self._client_factory else sdk.QoderSDKClient(options)
        self._client = client
        code = 0
        saw_result = False
        try:
            if self._stop_requested.is_set():
                code = -15
            else:
                await client.connect(self.prompt)
                self.session_id = getattr(client, "session_id", None) or self.session_id
                self._queue.put({
                    "kind": "init",
                    "session_id": self.session_id,
                    "model": self.model or "account_default",
                    "provider": "qoder",
                })
                async for message in client.receive_messages():
                    self.session_id = getattr(message, "session_id", None) or self.session_id
                    for event in self._normalize(message):
                        self._queue.put(event)
                    if isinstance(message, sdk.ResultMessage):
                        saw_result = True
                        code = 1 if getattr(message, "is_error", False) else 0
                        break
            if not saw_result and not self._stop_requested.is_set():
                raise RuntimeError("Qoder 会话在返回最终结果前结束")
        except asyncio.CancelledError:
            code = -15
        except Exception as exc:
            code = 1
            self._queue.put({"kind": "fatal", "line": sanitize_error(exc)})
        finally:
            try:
                await client.disconnect()
            except Exception as exc:
                self._on_stderr(f"关闭 Qoder 会话失败：{sanitize_error(exc)}")
            self.exit_code = code
            self._queue.put({"kind": "exit", "code": code})

    def _normalize(self, message: object) -> list[dict]:
        sdk = _sdk()
        events: list[dict] = []
        if isinstance(message, sdk.SystemMessage):
            if getattr(message, "subtype", "") == "init":
                data = getattr(message, "data", {}) or {}
                events.append({
                    "kind": "init",
                    "session_id": data.get("session_id") or self.session_id,
                    "model": data.get("model") or self.model or "account_default",
                    "provider": "qoder",
                })
            return events
        if isinstance(message, sdk.StreamEvent):
            raw = getattr(message, "event", {}) or {}
            if raw.get("type") == "content_block_delta":
                delta = raw.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    message_id = ((raw.get("message") or {}).get("id"))
                    if message_id:
                        self._streamed_messages.add(message_id)
                    events.append({"kind": "text", "text": delta["text"]})
            return events
        if isinstance(message, sdk.AssistantMessage):
            message_id = getattr(message, "message_id", None)
            for block in getattr(message, "content", []) or []:
                block_kind = type(block).__name__
                if block_kind == "TextBlock" and getattr(block, "text", ""):
                    if not message_id or message_id not in self._streamed_messages:
                        events.append({"kind": "text", "text": block.text})
                elif block_kind == "ToolUseBlock":
                    self._pending_tools[getattr(block, "id", "")] = getattr(block, "name", "?")
                    events.append({
                        "kind": "tool",
                        "name": getattr(block, "name", "?"),
                        "detail": _detail(getattr(block, "input", {})),
                    })
            if getattr(message, "error", None):
                events.append({"kind": "fatal", "line": f"Qoder 模型调用失败：{sanitize_error(message.error)}"})
            return events
        if isinstance(message, sdk.UserMessage):
            for block in getattr(message, "content", []) or []:
                if type(block).__name__ == "ToolResultBlock" and getattr(block, "is_error", False):
                    tool_id = getattr(block, "tool_use_id", "")
                    detail = sanitize_error(_tool_result_text(getattr(block, "content", "")), 240).replace("\n", " ")
                    events.append({
                        "kind": "tool_error",
                        "name": self._pending_tools.get(tool_id, "?"),
                        "detail": detail or "工具执行出错，无错误详情",
                    })
            return events
        if isinstance(message, sdk.ResultMessage):
            errors = getattr(message, "errors", None) or []
            result = getattr(message, "result", None) or ""
            if errors and not result:
                result = sanitize_error("；".join(str(item) for item in errors))
            events.append({
                "kind": "result",
                "text": result,
                "session_id": getattr(message, "session_id", None) or self.session_id,
                "is_error": bool(getattr(message, "is_error", False)),
                "credits": getattr(message, "total_credits", None),
                "model_usage": getattr(message, "model_usage", None),
                "provider": "qoder",
            })
        return events

    def stop(self) -> None:
        self._stop_requested.set()
        task = self._task
        loop = self._loop
        if task is not None and loop is not None and not task.done():
            loop.call_soon_threadsafe(task.cancel)

    def stderr_lines(self) -> list[str]:
        return list(self._stderr_lines)


def fetch_catalog(
    model: str | None = None,
    timeout: float = 45.0,
    client_factory: Callable[[object], object] | None = None,
    options_factory: Callable[..., object] | None = None,
) -> dict:
    """读取当前账号可用模型与额度摘要，不发起模型对话。"""
    result_queue: queue.Queue[dict] = queue.Queue()

    def worker() -> None:
        async def run() -> None:
            options = (options_factory or build_options)(model=model, resume_session=None, stderr=None)
            sdk = _sdk()
            client = client_factory(options) if client_factory else sdk.QoderSDKClient(options)
            try:
                await client.connect()
                models = await client.get_available_models()
                try:
                    usage = await client.get_usage_info()
                except Exception:
                    usage = None
                result_queue.put({"models": models, "usage": usage})
            finally:
                await client.disconnect()

        try:
            asyncio.run(run())
        except Exception as exc:
            result_queue.put({"error": sanitize_error(exc)})

    threading.Thread(target=worker, name="qoder-sdk-catalog", daemon=True).start()
    try:
        return result_queue.get(timeout=timeout)
    except queue.Empty as exc:
        raise TimeoutError("读取 Qoder 模型目录超时，请检查 CLI 登录态与网络") from exc


def model_choices(models: list[dict], current: str | None = None) -> list[tuple[str, str]]:
    choices = [("跟随账号默认", config.QODERCN_MODEL_DEFAULT)]
    for item in models or []:
        value = str(item.get("value") or "").strip()
        if not value or not item.get("isEnabled", True):
            continue
        label = str(item.get("displayName") or value)
        choices.append((f"{label}（{value}）", value))
    selected = config.normalize_model(current) or config.QODERCN_MODEL_DEFAULT
    values = {value for _, value in choices}
    if selected not in values:
        choices.append((f"当前配置（{selected}）", selected))
    return choices


def format_usage_md(usage: dict | None) -> str:
    if not usage:
        return "Credits：暂无额度数据"
    parts = []
    session = usage.get("session") or {}
    if isinstance(session.get("total_credits"), (int, float)):
        parts.append(f"本轮会话累计 {session['total_credits']:.4f} Credits")
    quota = usage.get("userQuota") or {}
    if isinstance(quota.get("remaining"), (int, float)):
        parts.append(f"账号剩余 {quota['remaining']:.4f} {quota.get('unit') or 'Credits'}")
    if isinstance(usage.get("totalUsagePercentage"), (int, float)):
        parts.append(f"账号额度已用 {usage['totalUsagePercentage']:.1f}%")
    return "Credits：" + (" ｜ ".join(parts) if parts else "暂无额度数据")


def result_note(event: dict) -> str:
    credits = event.get("credits")
    if isinstance(credits, (int, float)):
        return f" ｜ 消耗 {credits:.4f} Credits"
    return ""
