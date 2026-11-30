# -*- coding: utf-8 -*-
"""回流评审视图：只读快照、授权输入预览、草稿与确定性登记。"""
from __future__ import annotations

import json

import gradio as gr

from ..review_service import ReviewService, ReviewServiceError
from .common import make_poll_outputs

_service = ReviewService()


def _snapshot_md() -> str:
    snapshot = _service.snapshot()
    lines = [
        f"### 台账快照（{'完整' if snapshot['complete'] else '存在解析错误'}）",
        f"- 活跃记录：{snapshot['total_active']}",
    ]
    for name, row in snapshot["files"].items():
        state = "缺失" if not row["exists"] else "存在"
        digest = row["sha256"][:12] if row["sha256"] else "—"
        lines.append(f"- `{name}`：{state}｜SHA256 `{digest}`｜{row['status_counts']}")
    if snapshot["errors"]:
        lines.append("- 错误：" + "、".join(f"`{row['code']}`" for row in snapshot["errors"]))
    return "\n".join(lines)


def _input_choices() -> list[str]:
    return [row["path"] for row in _service.available_inputs()]


def _preview_md(preview: dict | None) -> str:
    if not preview:
        return "请选择明确批准的输入文件并点击“预览授权范围”。"
    public = {
        key: preview[key]
        for key in (
            "inputs", "input_manifest_sha256", "total_text_bytes", "criteria", "skill",
            "documents", "rules", "missing_rule_stages",
            "registration_ready", "registration_blockers",
        )
    }
    return "```json\n" + json.dumps(public, ensure_ascii=False, indent=2) + "\n```"


def _draft_choices() -> list[tuple[str, str]]:
    return [
        (
            f"{row['generated_at']} ｜ {row['item_count']} 项 ｜ "
            f"{'可登记' if row['registration_ready'] else '不可登记'}",
            row["draft_id"],
        )
        for row in _service.list_drafts()
    ]


def _draft_md(draft_id: str | None) -> str:
    if not draft_id:
        return "请选择草稿。草稿只含总评与元数据，不含输入正文。"
    try:
        draft = _service.read_draft(draft_id)
    except ReviewServiceError as exc:
        return f"草稿读取失败：{exc}"
    public = {
        key: draft.get(key)
        for key in (
            "draft_id", "generated_at", "expires_at", "authorization_order",
            "authorization_scope", "input_manifest_sha256", "documents",
            "model", "review", "registration_ready", "registration_blockers",
        )
    }
    return "```json\n" + json.dumps(public, ensure_ascii=False, indent=2) + "\n```"


def build_review_view(timer: gr.Timer) -> gr.Group:
    with gr.Group(visible=False, elem_classes=["review-view", "view-panel"]) as view:
        gr.Markdown(
            "### 知识回流评审\n\n"
            "仅读取六个台账与明确勾选的流水线产物；百炼 API 直调，生成草稿后才可单独授权登记。"
            "登记只写 `optimization-ledger/review-ledger.md`，并生成不可覆盖回执。"
        )
        with gr.Row():
            with gr.Column(scale=1, elem_classes=["review-module", "review-inputs-module"]):
                btn_snapshot = gr.Button("刷新台账快照", size="sm")
                snapshot_md = gr.Markdown(_snapshot_md())
                inputs = gr.CheckboxGroup(
                    label="批准发送的输入文件（最多 20 个）",
                    choices=_input_choices(),
                    interactive=True,
                    elem_classes="review-inputs",
                )
                authorization = gr.Textbox(
                    label="授权单号",
                    placeholder="例如：REVIEW-20261129-001",
                    interactive=True,
                )
                btn_preview = gr.Button("预览授权范围", size="sm")
                preview_md = gr.Markdown(_preview_md(None), elem_classes="review-scroll")
                preview_state = gr.State(None)
                btn_generate = gr.Button("生成总评草稿", variant="primary", interactive=False)
            with gr.Column(scale=2, elem_classes="review-module"):
                btn_drafts = gr.Button("刷新草稿", size="sm")
                drafts = gr.Dropdown(label="总评草稿", choices=_draft_choices(), interactive=True)
                draft_md = gr.Markdown(_draft_md(None), elem_classes="review-scroll")
                register_authorization = gr.Textbox(
                    label="登记授权单号（须与草稿一致）",
                    interactive=True,
                )
                btn_register = gr.Button("确认并登记", variant="primary", interactive=False)
                btn_stop = gr.Button("停止任务", variant="stop", interactive=False)
                job_id = gr.State(None)
                status_md = gr.Markdown("暂无回流任务")
                log = gr.Code(label="任务与协议日志", lines=12, language=None, elem_classes="review-log")

        def refresh_snapshot():
            return _snapshot_md(), gr.update(choices=_input_choices())

        def preview(paths):
            try:
                result = _service.preview(paths)
            except ReviewServiceError as exc:
                return None, f"预览被拒绝：{exc}", gr.update(interactive=False)
            return result, _preview_md(result), gr.update(interactive=True)

        def generate(paths, order, preview_value):
            if not preview_value:
                return None, "请先预览授权范围", gr.update(interactive=False)
            try:
                job = _service.generate(
                    paths,
                    preview_value["criteria"]["version"],
                    preview_value["skill"]["version"],
                    order,
                )
            except (ReviewServiceError, RuntimeError) as exc:
                return None, f"生成被拒绝：{exc}", gr.update(interactive=False)
            return job.id, f"已启动：{job.title}", gr.update(interactive=True)

        def register(draft_id_value, order):
            if not draft_id_value:
                return None, "请先选择草稿", gr.update(interactive=False)
            try:
                job = _service.register(draft_id_value, order)
            except (ReviewServiceError, RuntimeError) as exc:
                return None, f"登记被拒绝：{exc}", gr.update(interactive=False)
            return job.id, f"已启动：{job.title}", gr.update(interactive=True)

        def stop(job_id_value):
            from .common import stop_task_message
            return stop_task_message(job_id_value)

        def select_draft(draft_id_value):
            enabled = False
            if draft_id_value:
                try:
                    enabled = bool(_service.read_draft(draft_id_value).get("registration_ready"))
                except ReviewServiceError:
                    pass
            return _draft_md(draft_id_value), gr.update(interactive=enabled)

        btn_snapshot.click(refresh_snapshot, outputs=[snapshot_md, inputs])
        inputs.change(lambda: gr.update(interactive=False), outputs=[btn_generate])
        btn_preview.click(preview, inputs=[inputs], outputs=[preview_state, preview_md, btn_generate])
        btn_generate.click(
            generate,
            inputs=[inputs, authorization, preview_state],
            outputs=[job_id, status_md, btn_stop],
        )
        btn_drafts.click(lambda: gr.update(choices=_draft_choices()), outputs=[drafts])
        drafts.change(select_draft, inputs=[drafts], outputs=[draft_md, btn_register])
        btn_register.click(
            register,
            inputs=[drafts, register_authorization],
            outputs=[job_id, status_md, btn_stop],
        )
        btn_stop.click(stop, inputs=[job_id], outputs=[status_md])
        timer.tick(
            make_poll_outputs(
                job_id,
                status_md,
                log,
                extra_fn=lambda job: (
                    gr.update(interactive=bool(job and job.status == "running")),
                    gr.update(choices=_draft_choices()),
                ),
            ),
            inputs=[job_id],
            outputs=[status_md, log, btn_stop, drafts],
            show_progress="hidden",
        )
    return view
