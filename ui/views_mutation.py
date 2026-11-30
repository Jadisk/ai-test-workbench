# -*- coding: utf-8 -*-
"""变异测试视图：授权门禁、固定入口运行与只读证据画廊。"""
from __future__ import annotations

import base64
import html
import json

import gradio as gr

from ..mutation_service import MutationService, MutationServiceError
from .common import make_poll_outputs

_service = MutationService()


def _binding_choices() -> list[tuple[str, str]]:
    rows = _service.bindings()["bindings"]
    return [(f"{row['binding_id']} ｜ {'可运行' if row['enabled'] else '已禁用'}", row["binding_id"]) for row in rows]


def _binding_md(binding_id: str | None) -> str:
    if not binding_id:
        return "未选择 binding。没有正式授权时运行入口保持禁用。"
    index = _service.bindings()
    row = next((item for item in index["bindings"] if item["binding_id"] == binding_id), None)
    if row is None:
        return "binding 不存在"
    binding = row.get("binding") or {}
    auth = binding.get("authorization") or {}
    lines = [
        f"### {binding_id}",
        f"- 种子：`{binding.get('seed_id', '未知')}`",
        f"- 授权单：`{auth.get('order_id', '未知')}`",
        f"- 有效期：{auth.get('valid_from', '未知')} 至 {auth.get('expires_at', '未知')}",
        f"- 目标：`{binding.get('target_url', '未知')}`",
        f"- adapter：`{binding.get('adapter', {}).get('id', '未知')}`",
        f"- 门禁：{'通过' if row['enabled'] else '未通过'}",
    ]
    if row["disabled_reasons"]:
        lines.append("- 禁用原因：" + "、".join(f"`{reason}`" for reason in row["disabled_reasons"]))
    return "\n".join(lines)


def _run_choices() -> list[tuple[str, str]]:
    choices = []
    for row in _service.runs(limit=100):
        key = f"{row['run_id']}/{row['seed_id']}"
        choices.append((f"{row['started_at']} ｜ {row['seed_id']} ｜ {row['status']}", key))
    return choices


def _run_detail(key: str | None) -> tuple[str, str]:
    if not key:
        return "请选择历史运行。", "<p>请选择历史运行。</p>"
    run_id, seed_id = key.split("/", 1)
    try:
        row = _service.detail(run_id, seed_id)
    except (FileNotFoundError, ValueError):
        return "运行证据不存在或路径无效。", "<p>无可用证据图。</p>"
    proof_html = "<p>无可用证据图。</p>"
    proof = row.get("proof")
    if proof:
        try:
            image = _service.proof(run_id, seed_id, proof["path"])
            source = f"data:{image.media_type};base64,{base64.b64encode(image.data).decode('ascii')}"
            caption = html.escape(f"{row['status']} ｜ SHA256 {proof['sha256']}")
            proof_html = f'<figure><img src="{source}" alt="{caption}" style="max-width:100%;height:auto"/><figcaption>{caption}</figcaption></figure>'
        except (FileNotFoundError, ValueError):
            pass
    details = {
        "run_id": row["run_id"], "seed_id": row["seed_id"], "status": row["status"],
        "reason": row["reason"], "stages": row["stages"], "job_id": row["job_id"],
        "history_semantics": row["history_semantics"], "summary_sha256": row["summary"]["sha256"],
    }
    return f"```json\n{json.dumps(details, ensure_ascii=False, indent=2)}\n```", proof_html


def build_mutation_view(timer: gr.Timer) -> gr.Group:
    with gr.Group(visible=False, elem_classes=["mutation-view", "view-panel"]) as view:
        gr.Markdown(
            "### 变异测试\n\n"
            "只读取正式冻结种子与人工授权 binding；工作台仅调用 SKILL 固定入口。"
            "证据根固定为 `mutation-testing/results/`，未通过门禁时禁止运行。"
        )
        with gr.Row():
            with gr.Column(scale=1):
                refresh = gr.Button("刷新 binding 与运行", size="sm")
                binding_dd = gr.Dropdown(label="授权 binding", choices=_binding_choices(), interactive=True)
                binding_md = gr.Markdown(_binding_md(None))
                btn_start = gr.Button("运行变异", variant="primary", interactive=False)
                btn_stop = gr.Button("停止任务", variant="stop", interactive=False)
                job_id = gr.State(None)
                status_md = gr.Markdown("暂无变异任务")
                log = gr.Code(label="协议与诊断日志", lines=12, language=None, elem_classes="review-log")
            with gr.Column(scale=2, elem_classes="scroll-area"):
                runs_dd = gr.Dropdown(label="历史运行", choices=_run_choices(), interactive=True)
                detail_md = gr.Markdown("请选择历史运行。")
                proof_html = gr.HTML("<p>请选择历史运行。</p>", label="证据图")

        def refresh_all():
            return (
                gr.update(choices=_binding_choices()),
                gr.update(choices=_run_choices()),
                gr.update(interactive=False),
            )

        def select_binding(binding_id):
            enabled = any(row["binding_id"] == binding_id and row["enabled"] for row in _service.bindings()["bindings"])
            return _binding_md(binding_id), gr.update(interactive=enabled)

        def start(binding_id):
            if not binding_id:
                return None, "请先选择 binding", gr.update(interactive=False)
            try:
                job = _service.start(binding_id)
            except (MutationServiceError, RuntimeError) as exc:
                return None, f"启动被拒绝：{exc}", gr.update(interactive=False)
            return job.id, f"已启动：{job.title}", gr.update(interactive=True)

        def stop(job_id_value):
            from .common import stop_task_message
            return stop_task_message(job_id_value)

        def select_run(key):
            return _run_detail(key)

        refresh.click(refresh_all, outputs=[binding_dd, runs_dd, btn_start])
        binding_dd.change(select_binding, inputs=[binding_dd], outputs=[binding_md, btn_start])
        btn_start.click(start, inputs=[binding_dd], outputs=[job_id, status_md, btn_stop])
        btn_stop.click(stop, inputs=[job_id], outputs=[status_md])
        runs_dd.change(select_run, inputs=[runs_dd], outputs=[detail_md, proof_html])
        timer.tick(
            make_poll_outputs(job_id, status_md, log, extra_fn=lambda job: gr.update(interactive=bool(job and job.status == "running"))),
            inputs=[job_id], outputs=[status_md, log, btn_stop], show_progress="hidden",
        )
    return view
