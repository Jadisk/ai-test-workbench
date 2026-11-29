# -*- coding: utf-8 -*-
"""变异固定入口子进程、协议事件与证据回读。"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Any

from src.mutation_core import (
    FileLock,
    ProtocolError,
    build_index,
    decode,
    list_runs,
    load_binding,
    mutation_lock_path,
    read_proof,
    read_run,
)

from . import config
from .jobs import Job, get_job_manager

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_ENTRY = config.PROJECT_ROOT / ".agents/skills/mutation-run/scripts/workbench_entry.py"


class MutationServiceError(RuntimeError):
    pass


def _redact(text: str) -> str:
    secrets = [
        os.environ.get("WORKBENCH_BAILIAN_API_KEY", ""),
        os.environ.get("WORKBENCH_TOKEN", ""),
        config.SESSION_TOKEN,
    ]
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    return text[:1000]


class MutationService:
    def bindings(self) -> dict[str, Any]:
        return build_index(config.DIR_MUTATION_BINDINGS, project_root=config.PROJECT_ROOT).to_dict()

    def seeds(self) -> list[dict[str, Any]]:
        directory = config.PROJECT_ROOT / "mutation-testing/seeds"
        rows = []
        if not directory.is_dir():
            return rows
        for path in sorted(directory.glob("*.json")):
            if not _ID.fullmatch(path.stem):
                continue
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
                seeds = document.get("seeds", [])
                if len(seeds) != 1:
                    continue
                seed = seeds[0]
                rows.append({
                    "seed_id": path.stem,
                    "frozen": bool(document.get("frozen_at")),
                    "target_url": seed.get("target_url"),
                    "inject_type": seed.get("inject_type"),
                    "selector": seed.get("selector"),
                })
            except (OSError, UnicodeError, json.JSONDecodeError, AttributeError):
                continue
        return rows

    def runs(self, **filters: Any) -> list[dict[str, Any]]:
        return [record.to_dict() for record in list_runs(config.DIR_MUTATION_RESULTS, **filters)]

    def detail(self, run_id: str, seed_id: str) -> dict[str, Any]:
        record = read_run(config.DIR_MUTATION_RESULTS, run_id, seed_id).to_dict()
        job = next(
            (item for item in get_job_manager().list("mutation")
             if item.meta.get("run_id") == run_id and item.meta.get("seed_id") == seed_id),
            None,
        )
        record["job_id"] = job.id if job else None
        return record

    def proof(self, run_id: str, seed_id: str, proof_path: str):
        return read_proof(config.DIR_MUTATION_RESULTS, run_id, seed_id, proof_path)

    def start(self, binding_id: str) -> Job:
        if not isinstance(binding_id, str) or not _ID.fullmatch(binding_id):
            raise MutationServiceError("binding_id_invalid")
        path = config.DIR_MUTATION_BINDINGS / f"{binding_id}.json"
        loaded = load_binding(path, config.PROJECT_ROOT)
        if not loaded.enabled or loaded.binding is None:
            raise MutationServiceError(loaded.disabled_reasons[0])
        binding = loaded.binding
        preflight = FileLock(mutation_lock_path(config.PROJECT_ROOT, binding.evidence_root))
        if not preflight.acquire("workbench-preflight", {"binding_id": binding_id}):
            raise MutationServiceError("mutation_lock_busy")
        preflight.release()
        manager = get_job_manager()
        return manager.start_external(
            "mutation",
            "mutation",
            f"变异运行 {binding.seed_id}",
            {
                "binding_id": binding_id,
                "seed_id": binding.seed_id,
                "evidence_root": binding.evidence_root,
                "skill_version": binding.skill_version,
                "business_status": "unknown",
                "cancel_grace_seconds": max(1.0, binding.cancellation_grace_ms / 1000 + 1.0),
            },
            lambda job: self._worker(job, path, binding.to_dict()),
        )

    def _worker(self, job: Job, binding_path: Path, binding: dict[str, Any]) -> None:
        command = [
            str(config.PYTEST_PYTHON), "-u", str(_ENTRY),
            "--binding", str(binding_path),
            "--job-id", job.id,
            "--evidence-root", binding["evidence_root"],
        ]
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        proc = subprocess.Popen(
            command,
            cwd=str(config.PROJECT_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        write_lock = threading.Lock()
        stdin_closed = False

        def cancel() -> None:
            nonlocal stdin_closed
            if stdin_closed or proc.stdin is None or proc.poll() is not None:
                return
            with write_lock:
                if stdin_closed or proc.poll() is not None:
                    return
                try:
                    proc.stdin.write('{"type":"cancel"}\n')
                    proc.stdin.flush()
                finally:
                    # Windows 下保持 stdin 打开会阻塞子进程解释器退出。
                    proc.stdin.close()
                    stdin_closed = True

        holder = {"proc": proc, "cancel": cancel}
        manager = get_job_manager()
        manager._procs[job.id] = holder
        job.log("启动变异固定入口")

        def read_stderr() -> None:
            if proc.stderr is None:
                return
            for line in proc.stderr:
                cleaned = _redact(line.rstrip())
                if cleaned:
                    job.log("[entry-stderr] " + cleaned)

        threading.Thread(target=read_stderr, daemon=True).start()
        try:
            if proc.stdout is None:
                raise MutationServiceError("stdout_unavailable")
            for line in proc.stdout:
                if not line.strip():
                    continue
                try:
                    event = decode(line)
                except ProtocolError as exc:
                    job.log(f"协议错误：{exc.reason}")
                    raise MutationServiceError(f"protocol_{exc.reason}") from None
                if event["job_id"] != job.id:
                    job.log("协议错误：job_id_mismatch")
                    raise MutationServiceError("protocol_job_id_mismatch")
                job.log(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
                if event.get("run_id"):
                    job.meta["run_id"] = event["run_id"]
                if event["type"] == "progress":
                    job.meta["stage"] = event.get("stage")
                    if event.get("stage") == "lock_rejected":
                        job.meta["business_status"] = "blocked"
                elif event["type"] == "error":
                    reason = event.get("reason")
                    job.meta["business_status"] = "blocked" if reason == "mutation_lock_busy" else "failed"
                    job.meta["reason"] = reason
                elif event["type"] == "result":
                    if "result" in job.meta:
                        raise MutationServiceError("duplicate_result")
                    try:
                        self._verify_result(job, event)
                    except (OSError, ValueError, MutationServiceError):
                        job.meta["business_status"] = "failed"
                        job.meta["reason"] = "result_verification_failed"
                        raise
            job.exit_code = proc.wait()
            if "result" not in job.meta:
                if job.status == "stopped":
                    job.meta["business_status"] = (
                        "cleanup_unknown" if job.meta.get("cleanup_unknown") else "forced"
                    )
                elif job.meta.get("business_status") != "blocked":
                    job.meta["business_status"] = "failed"
                    job.meta["reason"] = "process_exit_without_result"
        except Exception as exc:
            detail = exc.name if isinstance(exc, NameError) else type(exc).__name__
            job.log(f"变异任务异常：{detail}")
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    from .claude_api import kill_process_tree
                    kill_process_tree(proc.pid)
                    job.meta["cleanup_unknown"] = True
            job.meta["reason"] = "worker_exception"
            raise
        finally:
            if proc.poll() is None:
                cancel()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    from .claude_api import kill_process_tree
                    kill_process_tree(proc.pid)
                    job.meta["cleanup_unknown"] = True
            if proc.stdin is not None and not stdin_closed:
                try:
                    proc.stdin.close()
                except (OSError, ValueError):
                    pass

    def _verify_result(self, job: Job, event: dict[str, Any]) -> None:
        run_id = event["run_id"]
        seed_id = job.meta["seed_id"]
        if Path(event["evidence_root"]).resolve() != Path(config.DIR_MUTATION_RESULTS).resolve():
            raise MutationServiceError("evidence_root_mismatch")
        if event["skill_version"] != job.meta["skill_version"]:
            raise MutationServiceError("skill_version_mismatch")
        record = read_run(config.DIR_MUTATION_RESULTS, run_id, seed_id)
        if record.summary.sha256 != event["summary"]["sha256"]:
            raise MutationServiceError("summary_hash_mismatch")
        expected_proof = (
            {"path": f"{seed_id}/{record.proof.path}", "sha256": record.proof.sha256}
            if record.proof else None
        )
        if expected_proof != event["proof"]:
            raise MutationServiceError("proof_hash_mismatch")
        job.meta["result"] = event
        job.meta["business_status"] = record.status
        job.meta["history_semantics"] = record.history_semantics
        job.result_text = json.dumps(event, ensure_ascii=False)
