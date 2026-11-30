# -*- coding: utf-8 -*-
"""FastAPI JSON 路由：任务查询/停止、产物文件列表、项目上下文。

Gradio UI 直接同进程调用 Python 函数；本路由层供外部脚本 / 后续扩展使用。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Response

from . import config
from .jobs import get_job_manager, status_badge
from .mutation_service import MutationService, MutationServiceError
from .review_service import ReviewService, ReviewServiceError

router = APIRouter(prefix="/api", tags=["workbench"])


@router.get("/jobs")
def list_jobs(kind: str | None = None):
    """任务列表（新任务在前）。kind 可选：claude | pytest。"""
    jobs = get_job_manager().list(kind)
    return [
        {**j.to_dict(), "status_badge": status_badge(j.status)}
        for j in jobs
    ]


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    job = get_job_manager().get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    tail = get_job_manager().log_tail(job_id, lines=100)
    return {**job.to_dict(), "status_badge": status_badge(job.status), "log_tail": tail}


@router.post("/jobs/{job_id}/stop")
def stop_job(job_id: str):
    ok = get_job_manager().stop(job_id)
    if not ok:
        raise HTTPException(status_code=409, detail="任务不存在或已结束")
    return {"ok": True}


# 文件类目 → 目录 + 扩展名（kind 即 URL 路径段）
_FILE_KINDS: dict[str, tuple[Path, tuple[str, ...]]] = {
    "test-points": (config.DIR_TEST_POINTS, (".md",)),
    "test-cases": (config.DIR_TEST_CASES, (".xlsx",)),
    "tests": (config.DIR_TESTS, (".py",)),
    "pages": (config.DIR_PAGES, (".py",)),
    "results": (config.DIR_RESULTS, (".log",)),
    "failures": (config.DIR_SHOT_FAILURES, (".png", ".jpg")),
}


@router.get("/files/{kind}")
def list_files(kind: str):
    """列出某类产物文件（新文件在前），路径相对项目根。"""
    if kind not in _FILE_KINDS:
        raise HTTPException(status_code=404, detail=f"未知文件类目：{kind}")
    directory, exts = _FILE_KINDS[kind]
    if not directory.exists():
        return []
    files = [p for p in directory.iterdir() if p.suffix.lower() in exts and p.is_file()]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"name": p.name, "path": str(p.relative_to(config.PROJECT_ROOT))} for p in files]


_mutation_service = MutationService()
_review_service = ReviewService()


@router.get("/mutations/bindings")
def mutation_bindings():
    return _mutation_service.bindings()


@router.get("/mutations/seeds")
def mutation_seeds():
    return _mutation_service.seeds()


@router.get("/mutations/runs")
def mutation_runs(
    run_id: str | None = None,
    seed_id: str | None = None,
    status: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = Query(default=50, ge=0, le=100),
    offset: int = Query(default=0, ge=0),
):
    try:
        return _mutation_service.runs(
            run_id=run_id, seed_id=seed_id, status=status,
            since=since, until=until, limit=limit, offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/mutations/runs/{run_id}/{seed_id}")
def mutation_run_detail(run_id: str, seed_id: str):
    try:
        return _mutation_service.detail(run_id, seed_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="运行证据不存在") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/mutations/runs/{run_id}/{seed_id}/proof/{proof_path:path}")
def mutation_proof(run_id: str, seed_id: str, proof_path: str):
    try:
        proof = _mutation_service.proof(run_id, seed_id, proof_path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="证据图不存在") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return Response(
        content=proof.data,
        media_type=proof.media_type,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/mutations/run")
def mutation_run(payload: dict):
    binding_id = payload.get("binding_id")
    try:
        job = _mutation_service.start(binding_id)
    except MutationServiceError as exc:
        status = 400 if str(exc) == "binding_id_invalid" else 409
        raise HTTPException(status_code=status, detail=str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {**job.to_dict(), "status_badge": status_badge(job.status)}


@router.get("/review/snapshot")
def review_snapshot():
    return _review_service.snapshot()


@router.get("/review/inputs")
def review_inputs():
    return _review_service.available_inputs()


@router.post("/review/preview")
def review_preview(payload: dict):
    try:
        return _review_service.preview(payload.get("paths"))
    except ReviewServiceError as exc:
        raise HTTPException(status_code=400, detail=exc.code) from None


@router.post("/review/generate")
def review_generate(payload: dict):
    try:
        job = _review_service.generate(
            payload.get("paths"),
            payload.get("criteria_version"),
            payload.get("skill_version"),
            payload.get("authorization_order"),
        )
    except ReviewServiceError as exc:
        raise HTTPException(status_code=400, detail=exc.code) from None
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {**job.to_dict(), "status_badge": status_badge(job.status)}


@router.get("/review/drafts")
def review_drafts():
    return _review_service.list_drafts()


@router.get("/review/drafts/{draft_id}")
def review_draft(draft_id: str):
    try:
        return _review_service.read_draft(draft_id)
    except ReviewServiceError as exc:
        status = 404 if exc.code in {"fixed_file_invalid", "invalid_json"} else 400
        raise HTTPException(status_code=status, detail=exc.code) from None


@router.post("/review/register")
def review_register(payload: dict):
    try:
        job = _review_service.register(payload.get("draft_id"), payload.get("authorization_order"))
    except ReviewServiceError as exc:
        raise HTTPException(status_code=400, detail=exc.code) from None
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {**job.to_dict(), "status_badge": status_badge(job.status)}


@router.get("/context")
def project_context():
    """项目上下文摘要（CLAUDE.md 状态、目录存在性、任务统计）。"""
    manager = get_job_manager()
    jobs = manager.list()
    try:
        claude_exe = config.resolve_claude_exe()
        claude_error = None
    except FileNotFoundError as exc:
        claude_exe = None
        claude_error = str(exc)
    return {
        "project_root": str(config.PROJECT_ROOT),
        "claude_md_exists": config.FILE_CLAUDE_MD.exists(),
        "pytest_python_exists": config.PYTEST_PYTHON.exists(),
        "claude_exe": claude_exe,
        "claude_error": claude_error,
        "permission_mode": config.CLAUDE_PERMISSION_MODE,
        "ai_provider": config.AI_PROVIDER,
        "qoder": {
            "auth_mode": config.QODERCN_AUTH_MODE,
            "permission_mode": config.QODERCN_PERMISSION_MODE,
            "model": config.normalize_model(config.QODERCN_MODEL) or "account_default",
        },
        "dirs": {
            name: str(path) for name, path in {
                "test-points": config.DIR_TEST_POINTS,
                "test-cases": config.DIR_TEST_CASES,
                "tests": config.DIR_TESTS,
                "pages": config.DIR_PAGES,
                "results": config.DIR_RESULTS,
                "failures": config.DIR_SHOT_FAILURES,
            }.items()
        },
        "jobs_total": len(jobs),
        "jobs_running": len(manager.running()),
    }
