# -*- coding: utf-8 -*-
"""窗口模式入口：exe 打包用，开发模式亦可直接运行（python workbench/launcher.py）。

双击 exe 的完整流程：
  1. 先获取窗口互斥量：已有窗口时只激活它，不重复创建原生窗口
  2. 检测端口是否已有工作台实例监听：有则不开新服务，窗口直接复用现有实例（秒开）
  3. 无实例时在后台线程启动 uvicorn 服务（Server 对象 + should_exit 优雅停止）
  4. pywebview 打开独立原生窗口（Windows 端为 Edge WebView2 内核）加载页面
  5. 窗口关闭 → 服务默认常驻后台（WORKBENCH_KEEP_ALIVE=0 可关闭），下次打开秒开；
     彻底退出用页面侧边栏「退出服务」按钮（优雅停机 + 进程收尾）

纯服务模式（不开窗口）：python -m workbench.app；或设置环境变量 WORKBENCH_WINDOW=0。
"""
from __future__ import annotations

import hashlib
import logging
import multiprocessing
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

# 直接以脚本方式运行（python workbench/launcher.py）时，把项目根加入 sys.path
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_LAUNCHER_LOG = "launcher.log"
_WINDOW_TITLE = "B站 AI 测试工程化工作台"


def _log_to_file(message: str) -> None:
    """写入 launcher 文件日志（exe windowed 模式无控制台，启动过程要可追溯）。"""
    try:
        from workbench import config
        log_dir = Path(config.DIR_JOB_LOGS)
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / _LAUNCHER_LOG).open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}\n")
    except Exception:
        pass  # 日志失败不影响启动流程


def _ensure_streams() -> None:
    """windowed exe（console=False）下 sys.stdout/stderr 为 None，部分库会因此崩溃
    （如 uvicorn 的 DefaultFormatter 初始化调用 sys.stdout.isatty()）。
    重定向到 launcher 日志文件（普通文件 isatty()=False；注意不能用 nul 设备，
    其 isatty() 在 Windows 上返回 True 会被误判为终端），须在 uvicorn/gradio 导入前执行。"""
    if sys.stdout is None or sys.stderr is None:
        try:
            from workbench import config
            log_dir = Path(config.DIR_JOB_LOGS)
            log_dir.mkdir(parents=True, exist_ok=True)
            stream = open(log_dir / _LAUNCHER_LOG, "a", encoding="utf-8", buffering=1)
        except Exception:
            stream = open(os.devnull, "w", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream


def _setup_file_logging() -> None:
    """exe（windowed）模式下把 root logger 重定向到文件（uvicorn/gradio 报错可见）。"""
    if not getattr(sys, "frozen", False):
        return
    try:
        from workbench import config
        log_dir = Path(config.DIR_JOB_LOGS)
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(log_dir / _LAUNCHER_LOG, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
        logging.basicConfig(level=logging.INFO, handlers=[handler])
        # Timer 每 2 秒 5-6 个轮询事件，queue/join 访问日志会无限膨胀（曾 2 小时 257KB），
        # 落盘只留 WARNING 以上（启动器排错靠 uvicorn.error / 应用 Traceback，均已覆盖）
        logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    except Exception:
        pass


def _print(message: str) -> None:
    """Windows GBK 控制台打印兜底；windowed 模式 print 静默，靠文件日志留痕。"""
    try:
        print(message)
    except UnicodeEncodeError:
        print(message.encode("ascii", "replace").decode("ascii"))
    _log_to_file(message)


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1)
        return sock.connect_ex((host, port)) == 0


def _window_mutex_name() -> str:
    from workbench import config

    source = f"{config.PROJECT_ROOT}\0{config.HOST}:{config.PORT}".encode("utf-8")
    digest = hashlib.sha256(source).hexdigest()[:20]
    return f"Local\\BilibiliAIWorkbenchWindow-{digest}"


class _WindowInstance:
    """Windows 命名互斥量：窗口打开期间阻止第二个 launcher 创建窗口。"""

    def __init__(self) -> None:
        self._handle = None

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.CreateMutexW(None, False, _window_mutex_name())
        if not handle:
            _print(f"无法创建工作台窗口互斥量：{ctypes.get_last_error()}；继续尝试打开窗口")
            return True
        result = kernel32.WaitForSingleObject(handle, 0)
        if result in (0, 0x80):
            self._handle = handle
            return True
        error = ctypes.get_last_error()
        kernel32.CloseHandle(handle)
        if result == 0xFFFFFFFF:
            _print(f"等待工作台窗口互斥量失败：{error}；继续尝试打开窗口")
            return True
        return False

    def release(self) -> None:
        if self._handle is None:
            return
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.ReleaseMutex(self._handle)
        kernel32.CloseHandle(self._handle)
        self._handle = None


def _find_window(title: str) -> int | None:
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    found: int | None = None

    def callback(hwnd: int, _param: int) -> bool:
        nonlocal found
        if not user32.IsWindowVisible(hwnd):
            return True
        class_name = ctypes.create_unicode_buffer(256)
        window_title = ctypes.create_unicode_buffer(512)
        user32.GetClassNameW(hwnd, class_name, len(class_name))
        user32.GetWindowTextW(hwnd, window_title, len(window_title))
        # WebView2 会创建大量同标题 TabProxyWindow；pywebview 主窗口是 WinForms 顶层窗口。
        if class_name.value.startswith("WindowsForms10.Window") and window_title.value == title:
            found = int(hwnd)
            return False
        return True

    user32.EnumWindows(enum_proc(callback), 0)
    return found


def _restore_and_activate(hwnd: int) -> None:
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.ShowWindowAsync(hwnd, 9)
    # WM_SYSCOMMAND / SC_RESTORE：避免同步 ShowWindow 跨进程等待窗口线程。
    user32.PostMessageW(hwnd, 0x0112, 0xF120, 0)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)


def _activate_existing_window(title: str = _WINDOW_TITLE) -> bool:
    hwnd = _find_window(title)
    if hwnd is None:
        return False
    _restore_and_activate(hwnd)
    return True


def _activate_existing_or_wait(title: str = _WINDOW_TITLE, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        if _activate_existing_window(title):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)


def _wait_ready(url: str, timeout: float = 15.0) -> bool:
    """轮询服务直到可访问（pywebview 窗口加载前确保后端就绪）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return True
        except Exception:
            time.sleep(0.4)
    return False


def _start_server_thread(host: str, port: int):
    import uvicorn

    from workbench import app as app_module

    # log_config=None：禁用 uvicorn 自身的 dictConfig（其 DefaultFormatter 会调用
    # sys.stdout.isatty()，windowed exe 下 stdout 为 None 直接崩溃），
    # uvicorn 日志改为沿 root logger 落入 launcher.log
    server_config = uvicorn.Config(app=app_module.app, host=host, port=port,
                                   log_level="info", log_config=None,
                                   timeout_graceful_shutdown=5)
    server = uvicorn.Server(server_config)
    app_module.uvicorn_server = server  # 注入引用：供「退出服务」按钮优雅停机
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server, thread


def _log_claude_check() -> None:
    """启动自检：claude CLI 解析结果与存在性落日志（exe 环境差异排查锚点）。"""
    try:
        import shutil

        from workbench import config
        exe = config.resolve_claude_exe()
        resolved = shutil.which(exe) or exe
        _print(f"claude CLI 自检：{resolved}（存在={Path(resolved).exists()}）")
    except FileNotFoundError as exc:
        _print(f"claude CLI 自检失败：{exc}")
    except Exception as exc:  # noqa: BLE001  自检绝不阻断启动
        _print(f"claude CLI 自检出错：{exc}")


def main() -> None:
    multiprocessing.freeze_support()  # frozen 多进程兜底
    _ensure_streams()                 # windowed 模式 stdout/stderr 为 None 的兜底（须最先）
    _setup_file_logging()             # exe windowed 模式：日志重定向到文件

    from workbench import config

    host, port = config.HOST, config.PORT
    url = f"http://{host}:{port}/"

    window_enabled = os.environ.get("WORKBENCH_WINDOW", "1") != "0"

    server = None
    server_thread = None
    window_lease = _WindowInstance() if window_enabled else None
    try:
        if window_lease is not None and not window_lease.acquire():
            if _activate_existing_or_wait(_WINDOW_TITLE):
                _print("检测到工作台窗口已打开，已激活现有窗口（不重复创建）")
                return
            if not window_lease.acquire():
                _print("检测到工作台窗口正在启动，但未能激活；请稍后重试")
                return

        if _port_in_use(host, port):
            _print(f"检测到 {url} 已有工作台实例在运行，窗口将直接复用它（不再启动新服务）")
        elif window_enabled:
            server, server_thread = _start_server_thread(host, port)
            _print(f"服务启动中：{url}（项目根 {config.PROJECT_ROOT}）")
            _log_claude_check()
            if not _wait_ready(url):
                _print("服务启动超时，请查看上方日志排查；窗口将仍尝试打开页面")

        if window_enabled:
            _open_window(server, server_thread, url)
        else:
            # 纯服务模式（WORKBENCH_WINDOW=0）：等价于 python -m workbench.app
            if server is None:
                server, server_thread = _start_server_thread(host, port)
                _print(f"服务启动中：{url}（项目根 {config.PROJECT_ROOT}）")
                _log_claude_check()
                _wait_ready(url)
            _print("纯服务模式运行中（Ctrl+C 退出）")
            try:
                while server_thread.is_alive():
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
    finally:
        if window_lease is not None:
            window_lease.release()

    if server is not None:
        # 窗口模式默认常驻（WORKBENCH_KEEP_ALIVE=0 关闭）：关窗后服务留在后台，
        # 再次打开直接复用（约 1 秒）；彻底退出用页面「退出服务」按钮。
        keep_alive = window_enabled and os.environ.get("WORKBENCH_KEEP_ALIVE", "1") == "1"
        if keep_alive:
            _print("窗口已关闭，服务保持后台运行（再次打开秒开）；"
                   "彻底退出请用页面侧边栏「退出服务」按钮")
            try:
                while server_thread.is_alive():
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
        else:
            server.should_exit = True  # 优雅停止服务线程，进程随之退出


def _open_window(server, server_thread, url: str) -> None:
    """打开 pywebview 原生窗口（阻塞至窗口关闭）。WebView2 缺失时退化为提示。"""
    try:
        import webview
    except ImportError:
        _print("未安装 pywebview，无法打开窗口；请改用浏览器访问 " + url)
        return

    _print("正在打开应用窗口…")
    webview.create_window(
        _WINDOW_TITLE,
        url,
        width=1400,
        height=800,
        min_size=(1024, 680),
    )
    try:
        # GUI 必须占据主线程；关闭窗口后 start() 返回
        webview.start()
    except Exception as exc:
        _print(f"打开应用窗口失败（{exc}）。请改用浏览器访问：{url}")
        _print("若窗口模式持续不可用，可设置环境变量 WORKBENCH_WINDOW=0 以纯服务模式运行。")
        if server is not None:
            _print(f"服务保持运行中：{url}（Ctrl+C 或页面「退出服务」退出）")


if __name__ == "__main__":
    main()
