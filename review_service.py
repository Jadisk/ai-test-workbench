# -*- coding: utf-8 -*-
"""工作台回流评审服务：只读预览、固定入口任务与脱敏状态协议。"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import threading
import uuid
import hashlib
from pathlib import Path
from typing import Any

from src.review_core.parser import parse_ledger_bytes, scan_ledgers
from src.review_core.registry import REVIEW_SPEC
from src.review_inputs import (
    ALLOWED_EXTENSIONS,
    ALLOWED_INPUT_ROOTS,
    BLOCKED_EXTENSIONS,
    ReviewInputError,
    load_review_inputs,
)

from . import config
from .jobs import Job, get_job_manager

_ENTRY = config.PROJECT_ROOT / ".agents" / "skills" / "feedback-review" / "scripts" / "workbench_entry.py"
_ID = re.compile(r"^[0-9a-f]{32}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_MAX_JSON_BYTES = 4 * 1024 * 1024
_TERMINAL = {
    "generate": {"draft_generated", "blocked", "failed", "cancelled"},
    "register": {"registered", "no_new", "blocked", "failed", "cancelled", "cleanup_unknown"},
}
_RESULT_KEYS = {
    "operation", "status", "reason", "job_id", "draft_id", "registration_ready",
    "item_count", "receipt_id", "record_ids", "record_count", "before_sha256",
    "after_sha256", "cursor", "manual_action_list",
}


class ReviewServiceError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _load_entry():
    try:
        spec = importlib.util.spec_from_file_location("_feedback_review_workbench_entry", _ENTRY)
        if spec is None or spec.loader is None:
            raise ImportError
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (OSError, ImportError):
        raise ReviewServiceError("review_entry_unavailable") from None


_entry = _load_entry()


def _redact(text: str) -> str:
    secrets = [
        os.environ.get("WORKBENCH_BAILIAN_API_KEY", ""),
        os.environ.get("WORKBENCH_TOKEN", ""),
        os.environ.get("SESSION_TOKEN", ""),
        config.SESSION_TOKEN,
    ]
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    return text[:1000]


def _write_once(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if temporary.read_bytes() != data:
            raise OSError("temporary verification failed")
        os.link(temporary, path)
        if path.read_bytes() != data:
            raise OSError("published verification failed")
    except FileExistsError:
        raise ReviewServiceError("immutable_target_exists") from None
    except OSError:
        raise ReviewServiceError("atomic_write_failed") from None
    finally:
        temporary.unlink(missing_ok=True)


def _single_line(value: Any, *, limit: int = 500) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\n" not in value and "\r" not in value and len(value) <= limit


def _read_json(path: Path) -> Any:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_JSON_BYTES:
            raise ReviewServiceError("fixed_file_invalid")
        data = path.read_bytes()
        return json.loads(
            data.decode("utf-8"),
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_object,
        )
    except ReviewServiceError:
        raise
    except (OSError, UnicodeError, ValueError):
        raise ReviewServiceError("invalid_json") from None


def _sha(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _reject_constant(value: str) -> None:
    raise ValueError(value)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


class ReviewService:
    def snapshot(self) -> dict[str, Any]:
        return scan_ledgers(config.FILE_REVIEW_LEDGER.parent).to_dict()

    def available_inputs(self) -> list[dict[str, Any]]:
        root = config.PROJECT_ROOT.resolve()
        rows: list[dict[str, Any]] = []
        for relative_root in ALLOWED_INPUT_ROOTS:
            directory = (root / relative_root).resolve()
            if not directory.is_relative_to(root) or not directory.is_dir():
                continue
            for path in directory.rglob("*"):
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    resolved = path.resolve(strict=True)
                    suffix = resolved.suffix.lower()
                    if suffix in BLOCKED_EXTENSIONS or suffix not in ALLOWED_EXTENSIONS or not resolved.is_relative_to(directory):
                        continue
                    relative = resolved.relative_to(root).as_posix()
                    data = resolved.read_bytes()
                except OSError:
                    continue
                rows.append({
                    "path": relative,
                    "sha256": _entry._sha(data),
                    "size_bytes": len(data),
                    "kind": suffix.lstrip("."),
                })
        return sorted(rows, key=lambda row: row["path"])

    def preview(self, paths: list[str]) -> dict[str, Any]:
        if not isinstance(paths, list) or not paths or any(not isinstance(path, str) for path in paths):
            raise ReviewServiceError("invalid_paths")
        try:
            inputs = load_review_inputs(paths, project_root=config.PROJECT_ROOT)
        except ReviewInputError as exc:
            raise ReviewServiceError(getattr(exc, "code", "invalid_review_input")) from None
        documents = _entry._fixed_documents()
        stages = {_entry._stage_for_source(item.relative_path) for item in inputs.artifacts}
        rules, missing = _entry._rule_metadata(stages)
        public_documents = {
            key: {field: documents[key][field] for field in ("path", "version", "sha256")}
            for key in ("criteria", "blindspot_destination", "skill")
        }
        return {
            "inputs": [{"path": item.relative_path, "sha256": item.sha256, "kind": item.kind} for item in inputs.artifacts],
            "input_manifest_sha256": inputs.total_sha256,
            "total_text_bytes": sum(len(item.text.encode("utf-8")) for item in inputs.artifacts),
            **public_documents,
            "rules": rules,
            "missing_rule_stages": [row["stage"] for row in rules if not row["exists"] or not row["types"]],
            "registration_ready": not missing,
            "registration_blockers": missing,
        }

    def generate(
        self,
        paths: list[str],
        criteria_version: str,
        skill_version: str,
        authorization_order: str,
    ) -> Job:
        if (
            not _single_line(criteria_version)
            or not _single_line(skill_version)
            or not _single_line(authorization_order)
            or _redact(authorization_order) != authorization_order
        ):
            raise ReviewServiceError("invalid_authorization")
        preview = self.preview(paths)
        if criteria_version != preview["criteria"]["version"] or skill_version != preview["skill"]["version"]:
            raise ReviewServiceError("version_changed")
        request = {
            "paths": [row["path"] for row in preview["inputs"]],
            "criteria_version": criteria_version,
            "skill_version": skill_version,
            "authorization_order": authorization_order,
        }
        manager = get_job_manager()
        return manager.start_external(
            "review-generate",
            "review-generate",
            "回流评审草稿生成",
            {
                "business_status": "unknown",
                "draft_id": None,
                "operation": "generate",
                "criteria_version": criteria_version,
                "skill_version": skill_version,
                "authorization_order": authorization_order,
                "input_manifest_sha256": preview["input_manifest_sha256"],
            },
            lambda job: self._worker(job, "generate", request),
        )

    def list_drafts(self) -> list[dict[str, Any]]:
        directory = config.DIR_REVIEW_DRAFTS
        if not directory.is_dir():
            return []
        rows = []
        for path in sorted(directory.glob("*.json")):
            if not _ID.fullmatch(path.stem) or path.is_symlink():
                continue
            try:
                draft = _read_json(path)
            except ReviewServiceError:
                continue
            if not isinstance(draft, dict) or draft.get("draft_id") != path.stem:
                continue
            review = draft.get("review")
            rows.append({
                "draft_id": path.stem,
                "generated_at": draft.get("generated_at"),
                "expires_at": draft.get("expires_at"),
                "authorization_order": draft.get("authorization_order"),
                "criteria_version": (draft.get("criteria") or {}).get("version") if isinstance(draft.get("criteria"), dict) else None,
                "skill_version": (draft.get("skill") or {}).get("version") if isinstance(draft.get("skill"), dict) else None,
                "item_count": len(review.get("items", [])) if isinstance(review, dict) and isinstance(review.get("items"), list) else None,
                "registration_ready": draft.get("registration_ready"),
                "registration_blockers": draft.get("registration_blockers"),
            })
        return sorted(rows, key=lambda row: row["generated_at"] or "", reverse=True)

    def read_draft(self, draft_id: str) -> dict[str, Any]:
        if not isinstance(draft_id, str) or not _ID.fullmatch(draft_id):
            raise ReviewServiceError("draft_id_invalid")
        draft = _read_json(config.DIR_REVIEW_DRAFTS / f"{draft_id}.json")
        if not isinstance(draft, dict) or draft.get("draft_id") != draft_id:
            raise ReviewServiceError("draft_schema_invalid")
        return draft

    def register(self, draft_id: str, authorization_order: str) -> Job:
        if (
            not _single_line(authorization_order)
            or _redact(authorization_order) != authorization_order
        ):
            raise ReviewServiceError("invalid_authorization")
        draft = self.read_draft(draft_id)
        if draft.get("authorization_order") != authorization_order:
            raise ReviewServiceError("authorization_order_mismatch")
        manager = get_job_manager()
        return manager.start_external(
            "review-register",
            "review-register",
            "回流评审确定性登记",
            {
                "business_status": "unknown",
                "draft_id": draft_id,
                "operation": "register",
                "authorization_order": authorization_order,
            },
            lambda job: self._worker(job, "register", {"draft_id": draft_id, "authorization_order": authorization_order}),
        )

    @staticmethod
    def _decode_result(line: str, operation: str, job_id: str) -> dict[str, Any]:
        try:
            if len(line.encode("utf-8")) > _MAX_JSON_BYTES:
                raise ValueError
            event = json.loads(line, parse_constant=_reject_constant, object_pairs_hook=_unique_object)
        except (ValueError, UnicodeError):
            raise ReviewServiceError("invalid_status_json") from None
        if not isinstance(event, dict) or not set(event).issubset(_RESULT_KEYS):
            raise ReviewServiceError("invalid_status_schema")
        if event.get("operation") != operation or event.get("job_id") != job_id or event.get("status") not in _TERMINAL[operation]:
            raise ReviewServiceError("status_mismatch")
        reason = event.get("reason")
        if reason is not None and (not isinstance(reason, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,80}", reason)):
            raise ReviewServiceError("status_mismatch")
        if event.get("status") in {"draft_generated", "registered", "no_new"}:
            if not isinstance(event.get("draft_id"), str) or not _ID.fullmatch(event["draft_id"]):
                raise ReviewServiceError("status_mismatch")
        if operation == "generate" and event["status"] == "draft_generated":
            if not isinstance(event.get("registration_ready"), bool) or type(event.get("item_count")) is not int or event["item_count"] < 0:
                raise ReviewServiceError("status_mismatch")
        if operation == "register" and event["status"] in {"registered", "no_new"}:
            if not isinstance(event.get("receipt_id"), str) or not _ID.fullmatch(event["receipt_id"]):
                raise ReviewServiceError("status_mismatch")
            if not isinstance(event.get("record_ids"), list) or any(not isinstance(value, str) or not re.fullmatch(r"R-[0-9]{3,}", value) for value in event["record_ids"]):
                raise ReviewServiceError("status_mismatch")
            if type(event.get("record_count")) is not int or event["record_count"] != len(event["record_ids"]):
                raise ReviewServiceError("status_mismatch")
        if event.get("cursor") is not None and (not isinstance(event["cursor"], str) or not re.fullmatch(r"R-[0-9]{3,}", event["cursor"])):
            raise ReviewServiceError("status_mismatch")
        actions = event.get("manual_action_list")
        if actions is not None:
            if not isinstance(actions, list) or len(actions) > 50:
                raise ReviewServiceError("status_mismatch")
            for action in actions:
                if not isinstance(action, dict) or not set(action).issubset({"file", "action", "reason", "record_ids", "cursor", "append_block"}):
                    raise ReviewServiceError("status_mismatch")
                if not _single_line(action.get("file"), limit=4096) or not _single_line(action.get("action"), limit=500):
                    raise ReviewServiceError("status_mismatch")
                if "append_block" in action and (not isinstance(action["append_block"], str) or len(action["append_block"]) > _MAX_JSON_BYTES):
                    raise ReviewServiceError("status_mismatch")
                if not isinstance(action.get("reason"), str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,80}", action["reason"]):
                    raise ReviewServiceError("status_mismatch")
                ids = action.get("record_ids", [])
                if not isinstance(ids, list) or any(not isinstance(value, str) or not re.fullmatch(r"R-[0-9]{3,}", value) for value in ids):
                    raise ReviewServiceError("status_mismatch")
        for field in ("before_sha256", "after_sha256"):
            if event.get(field) is not None and (not isinstance(event[field], str) or not _SHA.fullmatch(event[field])):
                raise ReviewServiceError("status_mismatch")
        return event

    def _verify_result(self, result: dict[str, Any], job: Job) -> None:
        if result["status"] == "draft_generated":
            draft = self.read_draft(result["draft_id"])
            review = draft.get("review")
            items = review.get("items") if isinstance(review, dict) else None
            if (
                draft.get("authorization_order") != job.meta.get("authorization_order")
                or draft.get("input_manifest_sha256") != job.meta.get("input_manifest_sha256")
                or draft.get("registration_ready") is not result["registration_ready"]
                or not isinstance(items, list)
                or len(items) != result["item_count"]
            ):
                raise ReviewServiceError("draft_verification_failed")
            return

        receipt = _read_json(config.DIR_REVIEW_RECEIPTS / f"{result['receipt_id']}.json")
        ledger_path = config.FILE_REVIEW_LEDGER
        ledger = ledger_path.read_bytes() if ledger_path.exists() else None
        before_sha = _sha(ledger)
        receipt_ledger = receipt.get("ledger") if isinstance(receipt, dict) else None
        authorization = receipt.get("authorization") if isinstance(receipt, dict) else None
        if (
            not isinstance(receipt, dict)
            or receipt.get("receipt_id") != result["receipt_id"]
            or receipt.get("draft_id") != result["draft_id"]
            or receipt.get("status") != result["status"]
            or not isinstance(authorization, dict)
            or authorization.get("order") != job.meta.get("authorization_order")
            or not isinstance(receipt_ledger, dict)
            or receipt_ledger.get("after_sha256") != result["after_sha256"]
            or receipt_ledger.get("after_sha256") != before_sha
            or receipt_ledger.get("record_ids") != result["record_ids"]
            or receipt_ledger.get("record_count") != result["record_count"]
            or receipt_ledger.get("cursor") != result["cursor"]
        ):
            raise ReviewServiceError("receipt_verification_failed")
        if result["status"] == "no_new":
            if result["record_count"] or receipt_ledger.get("before_sha256") != before_sha:
                raise ReviewServiceError("receipt_verification_failed")
            return
        parsed = parse_ledger_bytes(ledger or b"", REVIEW_SPEC, ledger_path)
        count = result["record_count"]
        records = parsed.records[-count:] if count else []
        if (
            parsed.errors
            or len(records) != count
            or [record.id for record in records] != result["record_ids"]
            or any(record.status != "活跃" for record in records)
            or parsed.cursor != result["cursor"]
            or receipt_ledger.get("before_sha256") != result["before_sha256"]
        ):
            raise ReviewServiceError("ledger_verification_failed")

    def _worker(self, job: Job, operation: str, payload: dict[str, Any]) -> None:
        request_path: Path | None = None
        proc: subprocess.Popen[str] | None = None
        manager = get_job_manager()
        try:
            if operation == "generate":
                request_path = config.DIR_TMP / "review-requests" / f"generate-{uuid.uuid4().hex}.json"
                data = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
                _write_once(request_path, data)
                command = [str(config.PYTEST_PYTHON), "-u", str(_ENTRY), "generate", "--request", str(request_path)]
            else:
                command = [
                    str(config.PYTEST_PYTHON), "-u", str(_ENTRY), "register",
                    "--draft-id", payload["draft_id"],
                    f"--authorization-order={payload['authorization_order']}",
                ]
            env = {
                **os.environ,
                "PYTHONIOENCODING": "utf-8",
                "PYTHONUNBUFFERED": "1",
                "WORKBENCH_REVIEW_JOB_ID": job.id,
            }
            proc = subprocess.Popen(
                command,
                cwd=str(config.PROJECT_ROOT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                shell=False,
            )

            cancelled = False

            def cancel() -> None:
                nonlocal cancelled
                # 同步 OpenAI 流无法协作取消；两类任务都向真实子进程发送 terminate。
                cancelled = True
                if proc.poll() is None:
                    proc.terminate()

            holder = {"proc": proc, "cancel": cancel}
            manager._procs[job.id] = holder
            job.log(f"启动回流评审固定入口：{operation}")

            def read_stderr() -> None:
                if proc.stderr is None:
                    return
                for line in proc.stderr:
                    cleaned = _redact(line.rstrip())
                    if cleaned:
                        job.log("[entry-stderr] " + cleaned)

            stderr_thread = threading.Thread(target=read_stderr, daemon=True)
            stderr_thread.start()
            result: dict[str, Any] | None = None
            protocol_error = False
            if proc.stdout is None:
                raise ReviewServiceError("stdout_unavailable")
            for line in proc.stdout:
                if not line.strip():
                    continue
                try:
                    if "<redacted>" in _redact(line):
                        raise ReviewServiceError("sensitive_status")
                    event = ReviewService._decode_result(line.rstrip("\r\n"), operation, job.id)
                except ReviewServiceError:
                    protocol_error = True
                    job.log("固定入口状态协议错误；已终止结果接收")
                    if proc.poll() is None:
                        proc.terminate()
                    break
                if result is not None:
                    protocol_error = True
                    result = None
                    job.log("固定入口返回重复终态；结果无效并终止")
                    if proc.poll() is None:
                        proc.terminate()
                    break
                result = event
            job.exit_code = proc.wait()
            stderr_thread.join()
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()
            successful = result is not None and result["status"] in {"draft_generated", "registered", "no_new"}
            verified_result = result is not None and not protocol_error and (not successful or job.exit_code == 0)
            if verified_result:
                try:
                    self._verify_result(result, job)
                except ReviewServiceError as exc:
                    verified_result = False
                    result = None
                    job.meta["reason"] = exc.code
                    job.log(f"固定入口终态回读校验失败：{exc.code}")
            if verified_result:
                job.meta["result"] = result
                job.meta["business_status"] = result["status"]
                job.meta["draft_id"] = result.get("draft_id") or job.meta.get("draft_id")
                job.result_text = _redact(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
                job.log(f"固定入口终态：{result['status']}")
            elif cancelled or job.status == "stopped":
                job.meta["business_status"] = "cleanup_unknown" if job.meta.get("cleanup_unknown") else "forced"
                job.meta["reason"] = "stopped_without_verified_result"
            elif operation == "register":
                job.meta["business_status"] = "cleanup_unknown"
                job.meta["reason"] = "process_exit_without_verified_result"
            else:
                job.meta["business_status"] = "failed"
                job.meta["reason"] = "process_exit_without_verified_result"
        except Exception as exc:
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except (OSError, subprocess.TimeoutExpired):
                    job.meta["cleanup_unknown"] = True
            job.meta["business_status"] = "cleanup_unknown" if operation == "register" and proc is not None else "failed"
            job.meta["reason"] = getattr(exc, "code", "worker_exception")
            job.log(f"回流评审任务异常：{type(exc).__name__}")
        finally:
            if request_path is not None:
                request_path.unlink(missing_ok=True)
            manager._procs.pop(job.id, None)
