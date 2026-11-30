# -*- coding: utf-8 -*-
"""Qoder CN SDK 流式适配：异步客户端桥接为工作台同步事件流。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from contextlib import suppress
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterator, Optional

from . import config


def _sdk():
    try:
        import qodercn_agent_sdk as sdk
    except ImportError as exc:
        raise RuntimeError("未安装 qodercn-agent-sdk，请按 requirements.txt 安装") from exc
    return sdk


_DISCONNECT_TIMEOUT_SECONDS = 2.0
_STOP_JOIN_TIMEOUT_SECONDS = 3.0
_CATALOG_TIMEOUT_SECONDS = 45.0
_CATALOG_CLEANUP_TIMEOUT_SECONDS = 2.0
_CATALOG_STATUS_TIMEOUT_SECONDS = 5.0
_CATALOG_MODELS_TIMEOUT_SECONDS = 12.0
_CATALOG_CONNECT_TIMEOUT_SECONDS = 30.0
_CATALOG_USAGE_TIMEOUT_SECONDS = 5.0
_RUNTIME_VERSION_TIMEOUT_SECONDS = 2.0
_PROCESS_REAP_TIMEOUT_SECONDS = 0.2
_LOGGER = logging.getLogger(__name__)


def _creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


@lru_cache(maxsize=1)
def _no_window_transport_type():
    """Return the SDK subprocess transport with hidden Windows consoles.

    The SDK pins its transport as an internal-but-supported injection point.  We
    keep its authentication, streaming and close implementation, and override
    only the two process creation sites so neither the version probe nor the
    bundled CLI can allocate a console window.
    """
    from qodercn_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

    class NoWindowSubprocessCLITransport(SubprocessCLITransport):
        async def close(self) -> None:
            # The SDK client drops its transport reference when connect() fails
            # before Query creation.  Keep auth-payload cleanup idempotent even
            # when the base close() takes its no-process early return.
            try:
                await super().close()
            finally:
                await self._cleanup_auth_payload()

        async def connect(self) -> None:
            import anyio
            from qodercn_agent_sdk._errors import CLIConnectionError, CLINotFoundError

            if self._process:
                return

            self._auth_payload_path = self._create_auth_payload_file()
            if self._cli_path is None:
                try:
                    self._cli_path = await anyio.to_thread.run_sync(self._find_cli)
                except Exception:
                    await self._cleanup_auth_payload()
                    raise

            try:
                if not os.environ.get("QODER_SKIP_VERSION_CHECK"):
                    await self._check_runtime_version()
            except Exception:
                await self._cleanup_auth_payload()
                raise

            cmd = self._build_command()
            try:
                process_env = self._build_environment()
                should_pipe_stderr = (
                    self._options.stderr is not None
                    or "debug-to-stderr" in self._options.extra_args
                )
                stderr_dest = subprocess.PIPE if should_pipe_stderr else None
                self._process = await anyio.open_process(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=stderr_dest,
                    cwd=self._cwd,
                    env=process_env,
                    user=self._options.user,
                    creationflags=_creationflags(),
                )

                if self._process.stdout:
                    from anyio.streams.text import TextReceiveStream
                    self._stdout_stream = TextReceiveStream(self._process.stdout)
                if should_pipe_stderr and self._process.stderr:
                    from anyio.streams.text import TextReceiveStream
                    self._stderr_stream = TextReceiveStream(self._process.stderr)
                    self._stderr_task_group = anyio.create_task_group()
                    await self._stderr_task_group.__aenter__()
                    self._stderr_task_group.start_soon(self._handle_stderr)
                if self._process.stdin:
                    from anyio.streams.text import TextSendStream
                    self._stdin_stream = TextSendStream(self._process.stdin)
                self._ready = True
            except FileNotFoundError as exc:
                await self._cleanup_auth_payload()
                if self._cwd and not Path(self._cwd).exists():
                    error = CLIConnectionError(f"Working directory does not exist: {self._cwd}")
                    self._exit_error = error
                    raise error from exc
                error = CLINotFoundError(f"Qoder CLI not found at: {self._cli_path}")
                self._exit_error = error
                raise error from exc
            except Exception as exc:
                await self._cleanup_auth_payload()
                error = CLIConnectionError(f"Failed to start Qoder CLI: {exc}")
                self._exit_error = error
                raise error from exc

        async def _check_runtime_version(self) -> None:
            import logging
            import re
            import anyio
            from qodercn_agent_sdk._errors import CLINotFoundError
            from qodercn_agent_sdk._internal.transport.subprocess_cli import MINIMUM_RUNTIME_VERSION

            if self._cli_path is None:
                raise CLINotFoundError("CLI path not resolved. Call connect() first.")
            version_process = None
            deadline = time.monotonic() + _RUNTIME_VERSION_TIMEOUT_SECONDS
            try:
                with anyio.fail_after(_RUNTIME_VERSION_TIMEOUT_SECONDS):
                    version_process = await anyio.open_process(
                        [self._cli_path, "-v"],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        creationflags=_creationflags(),
                    )
                    if version_process.stdout:
                        stdout_bytes = await version_process.stdout.receive()
                        version_output = stdout_bytes.decode().strip()
                        match = re.match(r"([0-9]+\.[0-9]+\.[0-9]+)", version_output)
                        if match:
                            version_parts = [int(x) for x in match.group(1).split(".")]
                            min_parts = [int(x) for x in MINIMUM_RUNTIME_VERSION.split(".")]
                            if version_parts < min_parts:
                                logging.getLogger(__name__).warning(
                                    "Runtime version %s at %s is unsupported by the Qoder SDK. "
                                    "Minimum required version: %s.",
                                    match.group(1), self._cli_path, MINIMUM_RUNTIME_VERSION,
                                )
            except Exception:
                pass
            finally:
                if version_process:
                    with suppress(Exception):
                        version_process.terminate()
                    remaining = deadline - time.monotonic()
                    try:
                        with anyio.fail_after(max(0.01, remaining)):
                            await version_process.wait()
                    except TimeoutError:
                        with suppress(Exception):
                            version_process.kill()
                        with suppress(Exception):
                            with anyio.fail_after(_PROCESS_REAP_TIMEOUT_SECONDS):
                                await version_process.wait()

    return NoWindowSubprocessCLITransport


def _make_no_window_transport(options):
    return _no_window_transport_type()(prompt="", options=options)


def _build_client(options):
    sdk = _sdk()
    if os.name == "nt":
        return sdk.QoderSDKClient(options, transport=_make_no_window_transport(options))
    return sdk.QoderSDKClient(options)


async def _disconnect_with_timeout(client, timeout: float = _DISCONNECT_TIMEOUT_SECONDS) -> None:
    transport = getattr(client, "_custom_transport", None)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    # A connected client closes its transport through Query.  Only failed
    # connects need the injected transport closed explicitly.
    close_transport = transport is not None and getattr(client, "_query", None) is None
    try:
        await asyncio.wait_for(client.disconnect(), timeout=timeout)
    finally:
        if transport is not None and close_transport:
            remaining = deadline - loop.time()
            if remaining > 0:
                await asyncio.wait_for(transport.close(), timeout=remaining)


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
        self._cleanup_started = threading.Event()
        self.cleanup_unknown = False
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
        client = self._client_factory(options) if self._client_factory else _build_client(options)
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
            # Once cleanup starts, a later stop() must not cancel disconnect and
            # strand the iterator without its terminal event.
            self._cleanup_started.set()
            try:
                await _disconnect_with_timeout(client)
            except asyncio.TimeoutError:
                self.cleanup_unknown = True
                self._on_stderr("关闭 Qoder 会话超时，已停止等待")
            except Exception as exc:
                self.cleanup_unknown = True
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

    def _transport_process(self):
        transport = getattr(self._client, "_custom_transport", None)
        return getattr(transport, "_process", None)

    def _transport_process_running(self) -> bool:
        process = self._transport_process()
        return process is not None and getattr(process, "returncode", None) is None

    def stop(self) -> None:
        """Request cancellation and wait a bounded time for SDK cleanup."""
        self._stop_requested.set()
        task = self._task
        loop = self._loop
        if (
            task is not None
            and loop is not None
            and not task.done()
            and not self._cleanup_started.is_set()
        ):
            loop.call_soon_threadsafe(task.cancel)
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=_STOP_JOIN_TIMEOUT_SECONDS)
        process = self._transport_process()
        if process is not None and getattr(process, "returncode", None) is None:
            from .claude_api import kill_process_tree

            kill_process_tree(process.pid)
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=_PROCESS_REAP_TIMEOUT_SECONDS)
            if self._transport_process_running():
                self.cleanup_unknown = True
                self._on_stderr("停止后 Qoder 子进程仍未退出，清理状态未知")
        if not self.is_running():
            self.cleanup_unknown = False

    def wait(self, timeout: float = _PROCESS_REAP_TIMEOUT_SECONDS) -> None:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        if not self.is_running():
            self.cleanup_unknown = False

    def is_running(self) -> bool:
        thread = self._thread
        return (thread is not None and thread.is_alive()) or self._transport_process_running()

    def stderr_lines(self) -> list[str]:
        return list(self._stderr_lines)


def _resolve_cli_path() -> str:
    configured = config.QODERCN_CLI_PATH or os.environ.get("QODERCLI_PATH")
    if configured:
        return str(configured)

    sdk = _sdk()
    from qodercn_agent_sdk._internal.transport.subprocess_cli import CLI_COMMANDS

    bundled_dir = Path(sdk.__file__).parent / "_bundled"
    for command in CLI_COMMANDS:
        name = f"{command}.exe" if os.name == "nt" else command
        candidate = bundled_dir / name
        if candidate.is_file():
            return str(candidate)
    for command in CLI_COMMANDS:
        candidate = shutil.which(command)
        if candidate:
            return candidate
    raise RuntimeError("未找到 Qoder CLI，请安装 qodercn-agent-sdk 或配置 WORKBENCH_QODERCN_CLI")


def _standalone_cli_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for key in list(environment):
        if key.startswith("QODER_AGENT_SDK_") or key in {
            "QODER_ENTRYPOINT",
            "QODER_SDK_AUTH_PAYLOAD_FILE",
            "QODER_SDK_VERSION",
        }:
            environment.pop(key, None)
    if config.QODERCN_AUTH_MODE != "cli":
        token = os.environ.get(config.QODERCN_PAT_ENV)
        if token:
            environment[_sdk().DEFAULT_ACCESS_TOKEN_ENV_VAR] = token
    return environment


def _run_cli_command(arguments: list[str], timeout: float) -> subprocess.CompletedProcess:
    started = time.monotonic()
    try:
        completed = subprocess.run(
            arguments,
            cwd=str(config.PROJECT_ROOT),
            env=_standalone_cli_environment(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_creationflags(),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"Qoder CLI {arguments[0]} 执行超时（{timeout:g} 秒）") from exc
    _LOGGER.info(
        "Qoder CLI %s completed in %.2fs with exit code %s",
        arguments[0], time.monotonic() - started, completed.returncode,
    )
    if completed.returncode != 0:
        detail = sanitize_error((completed.stderr or completed.stdout or "").strip(), 300)
        if "not logged in" in detail.lower():
            detail = "Qoder CLI 未登录，请运行 qoderclicn login 后重试"
        raise RuntimeError(detail or f"Qoder CLI {arguments[0]} 退出码 {completed.returncode}")
    return completed


def _parse_json_output(output: str) -> object:
    text = output.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            try:
                return json.loads(line.strip())
            except json.JSONDecodeError:
                continue
    raise RuntimeError("Qoder CLI 返回了无法解析的 JSON 数据")


def _catalog_uses_cli_auth() -> bool:
    if config.QODERCN_AUTH_MODE == "cli":
        return True
    if config.QODERCN_AUTH_MODE == "env":
        return False
    return not (
        os.environ.get(config.QODERCN_PAT_ENV)
        or os.environ.get(_sdk().DEFAULT_ACCESS_TOKEN_ENV_VAR)
    )


def _parse_catalog_models(payload: object) -> tuple[list[dict], object]:
    usage = payload.get("usage") if isinstance(payload, dict) else None
    items = payload
    if isinstance(payload, dict):
        items = payload.get("models", payload.get("data", payload.get("items")))
    if not isinstance(items, list):
        raise RuntimeError("Qoder CLI 模型目录格式不正确")

    models = []
    for item in items:
        if not isinstance(item, dict):
            continue
        value = item.get("value") or item.get("id") or item.get("modelId") or item.get("model")
        if not value:
            continue
        models.append({
            "value": str(value),
            "displayName": str(
                item.get("displayName")
                or item.get("display_name")
                or item.get("modelName")
                or item.get("name")
                or value
            ),
            "isEnabled": bool(item.get("isEnabled", item.get("enabled", True))),
        })
    return models, usage


def _parse_catalog_output(output: str) -> tuple[list[dict], object]:
    try:
        return _parse_catalog_models(_parse_json_output(output))
    except RuntimeError:
        text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines or any(line.startswith(("{", "[")) for line in lines):
            raise
        items = []
        for line in lines:
            if line.upper() in {"MODEL", "MODELS"}:
                continue
            if line.lower().endswith(":") and "model" in line.lower():
                continue
            items.append({"value": line, "displayName": line, "isEnabled": True})
        if not items:
            raise RuntimeError("Qoder CLI 模型目录为空")
        return items, None


def _check_cli_login(command_runner=None) -> None:
    runner = command_runner or _run_cli_command
    cli = _resolve_cli_path()
    if _catalog_uses_cli_auth():
        status = _parse_json_output(runner([cli, "status", "-o", "json"], _CATALOG_STATUS_TIMEOUT_SECONDS).stdout)
        if not isinstance(status, dict) or not status.get("logged_in"):
            raise RuntimeError("Qoder CLI 未登录，请运行 qoderclicn login 后重试")


def _load_catalog_models(command_runner=None) -> tuple[list[dict], object]:
    runner = command_runner or _run_cli_command
    cli = _resolve_cli_path()
    _check_cli_login(runner)
    completed = runner(
        [cli, "--list-models", "--output-format", "json"],
        _CATALOG_MODELS_TIMEOUT_SECONDS,
    )
    return _parse_catalog_output(completed.stdout)


async def _load_catalog_with_sdk(
    *,
    client_factory: Callable[[object], object] | None = None,
    options_factory: Callable[..., object] | None = None,
    command_runner=None,
    connect_timeout: float = _CATALOG_CONNECT_TIMEOUT_SECONDS,
    usage_timeout: float = _CATALOG_USAGE_TIMEOUT_SECONDS,
) -> tuple[list[dict], object]:
    if client_factory is None:
        await asyncio.to_thread(_check_cli_login, command_runner)
    options = (options_factory or build_options)(model=None, resume_session=None, stderr=None)
    options.setting_sources = []
    factory = client_factory or _build_client
    client = factory(options)
    started = time.monotonic()
    try:
        await asyncio.wait_for(client.connect(), timeout=connect_timeout)
        connected = time.monotonic()
        models = await client.get_available_models()
        usage = None
        try:
            usage = await asyncio.wait_for(client.get_usage_info(), timeout=usage_timeout)
        except Exception as exc:
            _LOGGER.warning("读取 Qoder 额度失败：%s", sanitize_error(exc))
        _LOGGER.info(
            "Qoder 目录会话连接 %.2fs，查询 %.2fs",
            connected - started,
            time.monotonic() - connected,
        )
        return models, usage
    finally:
        await _disconnect_with_timeout(client)


async def _load_usage_with_sdk():
    options = build_options(model=None, resume_session=None, stderr=None)
    client = _build_client(options)
    try:
        await client.connect()
        return await client.get_usage_info()
    finally:
        await _disconnect_with_timeout(client)


def fetch_catalog(
    model: str | None = None,
    timeout: float = _CATALOG_TIMEOUT_SECONDS,
    client_factory: Callable[[object], object] | None = None,
    options_factory: Callable[..., object] | None = None,
    *,
    cleanup_timeout: float = _CATALOG_CLEANUP_TIMEOUT_SECONDS,
    connect_timeout: float = _CATALOG_CONNECT_TIMEOUT_SECONDS,
    usage_timeout: float = _CATALOG_USAGE_TIMEOUT_SECONDS,
    command_runner=None,
    catalog_loader=None,
    usage_loader=None,
) -> dict:
    """读取当前账号可用模型与额度摘要，不发起模型对话。"""
    result_queue: queue.Queue[dict] = queue.Queue()
    cancel_requested = threading.Event()
    state_lock = threading.Lock()
    state: dict[str, object] = {"loop": None, "task": None}

    def worker() -> None:
        async def run() -> None:
            loop = asyncio.get_running_loop()
            task = asyncio.current_task()
            with state_lock:
                state["loop"] = loop
                state["task"] = task
            if cancel_requested.is_set():
                return

            if command_runner is not None and not (client_factory or catalog_loader):
                models, usage = await asyncio.to_thread(_load_catalog_models, command_runner)
            else:
                loader = catalog_loader or _load_catalog_with_sdk
                models, usage = await loader(
                    client_factory=client_factory,
                    options_factory=options_factory,
                    command_runner=command_runner,
                    connect_timeout=connect_timeout,
                    usage_timeout=usage_timeout,
                )

            if usage is None and command_runner is not None and not (client_factory or catalog_loader):
                try:
                    loader = usage_loader or _load_usage_with_sdk
                    usage = await asyncio.wait_for(loader(), timeout=usage_timeout)
                except Exception:
                    usage = None
            if not cancel_requested.is_set():
                result_queue.put({"models": models, "usage": usage})

        try:
            asyncio.run(run())
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if not cancel_requested.is_set():
                result_queue.put({"error": sanitize_error(exc)})

    thread = threading.Thread(target=worker, name="qoder-sdk-catalog", daemon=True)
    thread.start()
    try:
        return result_queue.get(timeout=timeout)
    except queue.Empty as exc:
        cancel_requested.set()
        with state_lock:
            loop = state["loop"]
            task = state["task"]
        if isinstance(loop, asyncio.AbstractEventLoop) and isinstance(task, asyncio.Task):
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        thread.join(timeout=max(0.0, cleanup_timeout))
        if thread.is_alive():
            raise TimeoutError("读取 Qoder 模型目录超时，且客户端取消清理未确认，请重启工作台") from exc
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
    quota = usage.get("userQuota") or {}
    if isinstance(quota.get("remaining"), (int, float)):
        note = f"主额度剩余 {quota['remaining']:.4f} {quota.get('unit') or 'Credits'}"
        if isinstance(quota.get("percentage"), (int, float)):
            note += f"（已用 {quota['percentage']:.1f}%）"
        parts.append(note)
    add_on = usage.get("addOnQuota") or {}
    if isinstance(add_on.get("remaining"), (int, float)):
        parts.append(f"赠送额度剩余 {add_on['remaining']:.4f} {add_on.get('unit') or 'Credits'}")
    if isinstance(usage.get("totalUsagePercentage"), (int, float)):
        parts.append(f"总额度已用 {usage['totalUsagePercentage']:.1f}%")
    return "Credits：" + (" ｜ ".join(parts) if parts else "暂无额度数据")


def result_note(event: dict) -> str:
    credits = event.get("credits")
    if isinstance(credits, (int, float)):
        return f" ｜ 消耗 {credits:.4f} Credits"
    return ""


def result_usage_extra(event: dict) -> str:
    parts = []
    credits = event.get("credits")
    if isinstance(credits, (int, float)):
        parts.append(f"credits={credits:.6f}")
    model_usage = event.get("model_usage")
    if model_usage:
        parts.append("model_usage=" + json.dumps(model_usage, ensure_ascii=False, sort_keys=True, default=str))
    return " | ".join(parts)
