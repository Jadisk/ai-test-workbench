# -*- coding: utf-8 -*-
"""统一后台任务管理：AI SKILL 任务与 pytest 任务。

设计要点：
- 本地 JSON 落盘（workbench/data/jobs/*.json），无数据库；日志实时写入 data/logs/{id}.log
- 同类任务互斥：AI 任务同时仅 1 个、pytest 任务同时仅 1 个（避免产物目录交叉污染）
- 工作台重启时将残留 running 状态标记为 interrupted（执行器已随退出死亡）
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import claude_api, config, pytest_api, qoder_api


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ts() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


class Job:
    """单个后台任务的运行状态（内存 + JSON 双份）。"""

    def __init__(self, kind: str, title: str, meta: Optional[dict] = None,
                 provider: str = "claude", model: str | None = None):
        self.id = f"job_{_ts()}_{uuid.uuid4().hex[:6]}"
        self.kind = kind              # analysis | cases | scripts | skill | pytest | ...
        self.title = title
        self.status = "running"       # running | done | error | stopped | interrupted
        self.created_at = _now()
        self.finished_at: Optional[str] = None
        self.exit_code: Optional[int] = None
        self.result_text: Optional[str] = None
        self.provider = provider
        self.model = model
        self.agent_session_id: Optional[str] = None
        self.claude_session_id: Optional[str] = None
        self.meta: dict = meta or {}
        # 结构化事件流（仅内存，供聊天主面板渲染工具调用与输出；不落盘）
        self.events: list[dict] = []
        self._save_lock = threading.Lock()

    # -- 持久化 --------------------------------------------------------------
    @property
    def json_path(self) -> Path:
        return config.DIR_JOBS / f"{self.id}.json"

    @property
    def log_path(self) -> Path:
        return config.DIR_JOB_LOGS / f"{self.id}.log"

    def save(self) -> None:
        with self._save_lock:
            temporary = self.json_path.with_name(f".{self.json_path.name}.{uuid.uuid4().hex}.tmp")
            try:
                with temporary.open("x", encoding="utf-8", newline="\n") as stream:
                    json.dump(self.to_dict(), stream, ensure_ascii=False, indent=2)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                temporary.replace(self.json_path)
            finally:
                temporary.unlink(missing_ok=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "title": self.title,
            "status": self.status, "created_at": self.created_at,
            "finished_at": self.finished_at, "exit_code": self.exit_code,
            "result_text": self.result_text,
            "provider": self.provider,
            "model": self.model,
            "agent_session_id": self.agent_session_id,
            "claude_session_id": self.claude_session_id,
            "meta": self.meta,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Job":
        job = cls.__new__(cls)
        job.id = data["id"]
        job.kind = data.get("kind", "claude")
        job.title = data.get("title", "")
        job.status = data.get("status", "interrupted")
        job.created_at = data.get("created_at", "")
        job.finished_at = data.get("finished_at")
        job.exit_code = data.get("exit_code")
        job.result_text = data.get("result_text")
        job.provider = data.get("provider", "claude")
        job.model = data.get("model")
        job.agent_session_id = data.get("agent_session_id") or data.get("claude_session_id")
        job.claude_session_id = data.get("claude_session_id")
        job.meta = data.get("meta") or {}
        job.events = []
        job._save_lock = threading.Lock()
        return job

    # -- 日志 ----------------------------------------------------------------
    def log(self, line: str) -> None:
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.now().strftime('%H:%M:%S')}] {line}\n")

    def log_event(self, event: dict) -> None:
        """将 claude 流事件写成可读日志行。"""
        kind = event.get("kind")
        if kind == "init":
            self.log(f"[init] 会话启动 model={event.get('model', '?')} session={event.get('session_id')}")
        elif kind == "tool":
            detail = f"：{event['detail']}" if event.get("detail") else ""
            self.log(f"[tool] {event.get('name')}{detail}")
        elif kind == "tool_error":
            self.log(f"[tool_error] {event.get('name')}：{event.get('detail')}")
        elif kind == "fatal":
            self.log(f"[fatal] {event.get('line', '')}")
        elif kind == "text":
            self.log("── assistant ──")
            for text_line in event.get("text", "").splitlines() or [""]:
                self.log(text_line)
        elif kind == "stderr":
            self.log(f"[stderr] {event.get('line', '')}")
        elif kind == "result":
            usage = f"credits={event.get('credits')}" if event.get("credits") is not None else f"cost={event.get('cost_usd')}"
            self.log(f"■ 结果 is_error={event.get('is_error')} {usage}")
            self.log(event.get("text", ""))


class JobManager:
    """进程级单例。启动 claude / pytest 任务并跟踪其生命周期。"""

    def __init__(self):
        config.DIR_JOBS.mkdir(parents=True, exist_ok=True)
        config.DIR_JOB_LOGS.mkdir(parents=True, exist_ok=True)
        config.DIR_REPORTS.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, Job] = {}
        self._procs: dict[str, object] = {}   # job_id → AgentStream / Popen / 子进程 holder
        self._locks = {
            "agent": threading.Lock(),
            "pytest": threading.Lock(),
            "mutation": threading.Lock(),
            "review-generate": threading.Lock(),
            "review-register": threading.Lock(),
        }
        self._load_history()

    # -- 历史恢复 --------------------------------------------------------------
    def _load_history(self) -> None:
        for path in sorted(config.DIR_JOBS.glob("*.json")):
            try:
                job = Job.from_dict(json.loads(path.read_text(encoding="utf-8")))
            except (json.JSONDecodeError, KeyError):
                continue
            if job.status == "running":
                job.status = "interrupted"   # 工作台重启，子进程已死
                job.meta["business_status"] = "interrupted"
                job.save()
            self._jobs[job.id] = job

    # -- 查询 ------------------------------------------------------------------
    def get(self, job_id: str) -> Optional[Job]:
        return self._jobs.get(job_id)

    def list(self, kind: Optional[str] = None) -> list[Job]:
        jobs = [j for j in self._jobs.values() if kind is None or j.kind == kind]
        return sorted(jobs, key=lambda j: j.id, reverse=True)  # 新任务在前

    def running(self, kind: Optional[str] = None) -> list[Job]:
        return [j for j in self.list(kind) if j.status == "running"]

    def log_tail(self, job_id: str, lines: int = config.LOG_TAIL_LINES) -> str:
        job = self.get(job_id)
        if job is None or not job.log_path.exists():
            return ""
        text = job.log_path.read_text(encoding="utf-8", errors="replace")
        return "\n".join(text.splitlines()[-lines:])

    # -- 启动任务 --------------------------------------------------------------
    def start_agent(self, prompt: str, title: str, kind: str = "skill",
                    provider: str = config.AI_PROVIDER, model: str | None = None) -> Job:
        if provider not in {"claude", "qoder"}:
            raise ValueError("provider 仅允许 claude 或 qoder")
        if not self._locks["agent"].acquire(blocking=False):
            busy = [job for job in self._jobs.values()
                    if job.status == "running" and job.kind in {"claude", "analysis", "cases", "scripts", "skill"}]
            raise RuntimeError(f"已有 AI 任务在运行：{busy[0].title if busy else '未知'}，请先等待或停止")
        job = Job(kind=kind, title=title, provider=provider, model=config.normalize_model(model))
        self._register(job)
        threading.Thread(target=self._run_agent, args=(job, prompt), daemon=True).start()
        return job

    def start_claude(self, prompt: str, title: str, kind: str = "claude") -> Job:
        """兼容旧调用方：显式启动 Claude 任务。"""
        return self.start_agent(prompt, title, kind, provider="claude")

    def start_pytest(self, targets: list[str], marker: str = "", headed: bool = False,
                     channel: str = "msedge") -> Job:
        """启动一个 pytest 任务（独立于 claude 任务的互斥锁）。"""
        if not self._locks["pytest"].acquire(blocking=False):
            busy = self.running("pytest")
            raise RuntimeError(f"已有 pytest 任务在运行：{busy[0].title if busy else '未知'}，请先等待或停止")
        junitxml = config.DIR_REPORTS / f"junit_{_ts()}_{uuid.uuid4().hex[:6]}.xml"
        job = Job(
            kind="pytest",
            title="pytest " + (" ".join(targets) if targets else "pipeline/04-test-scripts/"),
            meta={
                "targets": targets, "marker": marker, "headed": headed, "channel": channel,
                "junitxml": str(junitxml),
            },
        )
        self._register(job)
        threading.Thread(target=self._run_pytest, args=(job,), daemon=True).start()
        return job

    def start_external(self, kind: str, lock_key: str, title: str, meta: dict, worker) -> Job:
        if not self._locks[lock_key].acquire(blocking=False):
            raise RuntimeError(f"已有同类任务在运行：{title}")
        job = Job(kind=kind, title=title, meta=meta)
        self._register(job)
        threading.Thread(target=self._run_external, args=(job, lock_key, worker), daemon=True).start()
        return job

    def _run_external(self, job: Job, lock_key: str, worker) -> None:
        try:
            job.log(f"启动任务：{job.title}")
            worker(job)
            business = job.meta.get("business_status")
            if job.status != "stopped":
                if business in {"passed", "killed", "registered", "draft_generated", "no_new"}:
                    job.status = "done"
                elif business in {"cancelled", "forced", "cleanup_unknown"}:
                    job.status = "stopped"
                elif business == "interrupted":
                    job.status = "interrupted"
                else:
                    job.status = "error"
            job.log(
                f"任务结束 status={job.status} business={job.meta.get('business_status', 'unknown')} "
                f"exit={job.exit_code}"
            )
        except Exception as exc:
            if job.status != "stopped":
                job.status = "error"
            job.meta["business_status"] = job.meta.get("business_status") or "exception"
            job.log(f"任务异常：{type(exc).__name__}")
        finally:
            job.finished_at = _now()
            job.save()
            self._procs.pop(job.id, None)
            self._locks[lock_key].release()

    def _register(self, job: Job) -> None:
        self._jobs[job.id] = job
        job.save()

    # -- AI 任务线程 ------------------------------------------------------------
    def _run_agent(self, job: Job, prompt: str) -> None:
        if job.provider == "qoder":
            stream = qoder_api.QoderStream(prompt, model=job.model)
        else:
            stream = claude_api.ClaudeStream(prompt)
        self._procs[job.id] = stream
        saw_error = False
        try:
            job.log(f"启动 {job.provider} 任务：{job.title}")
            for event in stream:
                job.events.append(event)
                job.log_event(event)
                if event["kind"] == "result":
                    saw_error = bool(event.get("is_error"))
                    job.result_text = event.get("text") or ""
                    job.agent_session_id = event.get("session_id")
                    if job.provider == "claude":
                        job.claude_session_id = job.agent_session_id
                    job.save()
            proc = getattr(stream, "proc", None)
            job.exit_code = getattr(stream, "exit_code", None)
            if job.exit_code is None and proc is not None:
                job.exit_code = proc.returncode
            if job.status == "stopped":
                pass
            elif saw_error or job.result_text is None or job.exit_code not in (0, None):
                job.status = "error"
            else:
                job.status = "done"
            job.log(f"任务结束 status={job.status} exit={job.exit_code}")
        except Exception as exc:
            job.status = "error"
            job.log(f"任务异常：{qoder_api.sanitize_error(exc)}")
        finally:
            stderr_tail = stream.stderr_lines()
            if stderr_tail:
                job.log(f"{job.provider} stderr（尾部）：\n" + "\n".join(stderr_tail[-10:]))
            job.finished_at = _now()
            job.save()
            self._procs.pop(job.id, None)
            self._locks["agent"].release()

    # -- pytest 任务线程 ----------------------------------------------------------
    def _run_pytest(self, job: Job) -> None:
        try:
            cmd = pytest_api.build_pytest_cmd(
                targets=job.meta["targets"],
                marker=job.meta.get("marker", ""),
                headed=job.meta.get("headed", False),
                channel=job.meta.get("channel", "msedge"),
                junitxml=Path(job.meta["junitxml"]),
            )
            job.log("启动 pytest：" + " ".join(cmd))
            proc_holder: dict = {}
            self._procs[job.id] = proc_holder

            def on_line(line: str) -> None:
                job.log(line)

            # 先注册真实句柄，再逐行读取；停止按钮可立即定位进程。
            job.exit_code = pytest_api.run_pytest_stream(
                cmd,
                on_line,
                on_process=lambda proc: proc_holder.__setitem__("proc", proc),
            )
            proc_holder.clear()

            summary = pytest_api.parse_junitxml(Path(job.meta["junitxml"]))
            job.meta["summary"] = summary
            if job.status != "stopped":  # 手动停止：保持 stopped，不覆盖为 error
                job.status = "done" if job.exit_code in (0, 1) else "error"
            # 退出码 0=全过 1=有用例失败（属正常完成）；2+=收集/中断错误
            job.log(
                f"任务结束 status={job.status} exit={job.exit_code} "
                f"通过 {summary['passed']} / 失败 {summary['failed']} / "
                f"错误 {summary['error']} / 跳过 {summary['skipped']}"
            )
        except Exception as exc:
            job.status = "error"
            job.log(f"任务异常：{exc}")
        finally:
            job.finished_at = _now()
            # 运行结果落盘 pipeline/05-results/reports/（项目约定目录）：完整输出 + 摘要 JSON
            try:
                config.DIR_RESULTS.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(job.log_path, config.DIR_RESULTS / f"{job.id}_pytest_console.log")
                summary_snapshot = job.meta.get("summary") or {}
                (config.DIR_RESULTS / f"{job.id}_pytest_summary.json").write_text(
                    json.dumps(
                        {"job": job.to_dict(), "summary": summary_snapshot},
                        ensure_ascii=False, indent=2,
                    ),
                    encoding="utf-8",
                )
            except OSError as exc:
                job.log(f"运行结果落盘 pipeline/05-results/reports/ 失败：{exc}")
            job.save()
            self._procs.pop(job.id, None)
            self._locks["pytest"].release()

    # -- 停止 -----------------------------------------------------------------
    def stop(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None or job.status != "running":
            return False
        holder = self._procs.get(job_id)
        if isinstance(holder, (claude_api.ClaudeStream, qoder_api.QoderStream)):
            if isinstance(holder, claude_api.ClaudeStream) and holder.proc is None:
                return False
            holder.stop()
        elif isinstance(holder, dict) and "proc" in holder:
            proc = holder["proc"]
            cancel = holder.get("cancel")
            if callable(cancel):
                try:
                    cancel()
                except (OSError, ValueError):
                    pass
                try:
                    proc.wait(timeout=float(job.meta.get("cancel_grace_seconds", 2.0)))
                except subprocess.TimeoutExpired:
                    claude_api.kill_process_tree(proc.pid)
                    job.meta["cleanup_unknown"] = True
            else:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    claude_api.kill_process_tree(proc.pid)
                    job.meta["cleanup_unknown"] = True
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                job.meta["cleanup_unknown"] = True
            except OSError:
                if proc.poll() is None:
                    return False
        else:
            return False
        job.status = "stopped"   # 中性终态：收尾线程见到 stopped 不再覆盖为 error
        job.log("⚠ 收到停止指令")
        job.save()
        return True


# 模块级单例（Gradio 各 Tab 与 FastAPI 路由共用）
_manager: Optional[JobManager] = None
_manager_lock = threading.Lock()


def get_job_manager() -> JobManager:
    global _manager
    if _manager is None:
        with _manager_lock:
            if _manager is None:
                _manager = JobManager()
    return _manager


def format_summary_md(summary: dict) -> str:
    """junitxml 摘要 → 统计 Markdown。"""
    if not summary or not summary.get("total"):
        return "暂无结果数据"
    total = summary["total"]
    passed, failed = summary["passed"], summary["failed"]
    error, skipped = summary["error"], summary["skipped"]
    rate = f"{passed / total * 100:.0f}%" if total else "-"
    return (
        f"**总计 {total}** ｜ 通过 **{passed}** ｜ 失败 **{failed}** ｜ "
        f"错误 **{error}** ｜ 跳过 **{skipped}** ｜ "
        f"通过率 **{rate}** ｜ 耗时 **{summary.get('duration', 0)}s**"
    )


def status_badge(status: str) -> str:
    """任务状态 → 中文文案。"""
    mapping = {
        "running": "运行中",
        "done": "完成",
        "error": "出错",
        "stopped": "已停止",
        "interrupted": "已中断",
    }
    return mapping.get(status, status)


def utc_now_iso() -> str:
    """兼容保留：返回当前时间戳（ISO）。"""
    return time.strftime("%Y-%m-%dT%H:%M:%S")
