# -*- coding: utf-8 -*-
"""主面板（聊天中心）：

- 默认即聊天：调起 Qoder CN SDK / Claude CLI 多轮流式对话（可附截图、@ 引用文件、/ 与 @ 实时联想）
- / 命令快捷发起 SKILL 任务：聊天流精简展示（不刷工具调用，进度走状态行，完成输出概览）
- 本地历史对话：恢复供应商/模型/Agent 会话，支持新对话与删除，不同步 Qoder Desktop
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime
from pathlib import Path

import gradio as gr

from .. import chat_history, chat_log, claude_api, config, qoder_api
from ..jobs import get_job_manager, status_badge
from .common import (
    build_candidates,
    dataset_update,
    detect_trigger,
    event_to_message,
    filter_candidates,
    parse_slash_command,
    read_text,
    replace_trigger,
    resolve_refs,
    save_uploaded_images,
)

CHAT_HEIGHT_DEFAULT = 340
_LOGGER = logging.getLogger(__name__)

# 附件按内容内联进 prompt 的文本类后缀（其余按图片/文件路径引用）
_TEXT_ATTACHMENT_EXTS = {".txt", ".md", ".csv", ".json", ".log", ".py",
                        ".yaml", ".yml", ".toml", ".ini", ".xml", ".html"}


def _build_prompt_with_attachments(text: str, attachments: list[str]) -> str:
    """附件分流组装：图片类给绝对路径（模型读图），文本类直接内联内容。

    粘贴的大段文本以 paste.txt 附件形态到达，内联后模型无需再读盘；
    文本内容超长由 read_text 截断（80k）兜底。
    """
    image_paths, text_parts = [], []
    for p in attachments:
        if Path(p).suffix.lower() in _TEXT_ATTACHMENT_EXTS:
            text_parts.append(read_text(p))
        else:
            image_paths.append(p)

    prompt = text
    if image_paths:
        file_lines = "\n".join(f"- {p}" for p in image_paths)
        prompt = (prompt + "\n\n" if prompt else "") + f"[附件图片]\n{file_lines}"
    for i, content in enumerate(text_parts, 1):
        title = f"[附件文本内容 {i}]" if len(text_parts) > 1 else "[附件文本内容]"
        prompt = (prompt + "\n\n" if prompt else "") + f"{title}\n{content}"
    return prompt


def _session_info_md(session_id: str | None) -> str:
    """会话状态行：仅在已建立多轮会话时显示（初始提示文字按需求去掉）。"""
    if session_id:
        return f"当前会话：{session_id}（多轮连续）"
    return ""


def _session_id_for_provider(session_data: dict | None, provider: str) -> str | None:
    if not isinstance(session_data, dict) or session_data.get("provider") != provider:
        return None
    return session_data.get("session_id")


def _conversation_id_for_provider(session_data: dict | None, provider: str) -> str | None:
    if not isinstance(session_data, dict) or session_data.get("provider") != provider:
        return None
    return session_data.get("conversation_id")


def _session_payload(
    provider: str, session_id: str | None, conversation_id: str | None = None
) -> dict | None:
    if not session_id and not conversation_id:
        return None
    return {
        "provider": provider,
        "session_id": session_id,
        "conversation_id": conversation_id,
    }


def _ensure_conversation(session_data: dict | None, provider: str) -> dict:
    conversation_id = _conversation_id_for_provider(session_data, provider)
    if conversation_id:
        return session_data
    return _session_payload(provider, _session_id_for_provider(session_data, provider), uuid.uuid4().hex)


def _history_choices() -> list[tuple[str, str]]:
    choices = []
    for item in chat_history.list_conversations():
        updated = datetime.fromisoformat(item["updated_at"]).astimezone().strftime("%m-%d %H:%M")
        choices.append((f"{item['title']} · {item['provider']} · {updated}", item["id"]))
    return choices


def _history_update(session_data: dict | None, provider: str) -> dict:
    conversation_id = _conversation_id_for_provider(session_data, provider)
    return gr.update(choices=_history_choices(), value=conversation_id)


def stream_chat(prompt: str, display_text: str, history: list, session_data: dict | None,
                provider: str = config.AI_PROVIDER, model: str | None = None):
    """公共流式聊天生成器：yield (history, active_job_update, session_state, status_md)。"""
    session_id = _session_id_for_provider(session_data, provider)
    conversation_id = _conversation_id_for_provider(session_data, provider)
    turn_id = uuid.uuid4().hex
    session_payload = _session_payload(provider, session_id, conversation_id)
    if conversation_id:
        try:
            chat_history.append_user_turn(
                conversation_id,
                provider,
                session_id,
                display_text,
                turn_id=turn_id,
                model=model,
            )
        except Exception:
            _LOGGER.exception("写入聊天历史用户消息失败")
    chat_log.log_turn("user", prompt, session_id)
    history = list(history) + [{"role": "user", "content": display_text}]
    if provider == "qoder":
        stream = qoder_api.QoderStream(prompt, resume_session=session_id, model=model)
    else:
        stream = claude_api.ClaudeStream(prompt, resume_session=session_id)
    reply = ""
    usage_extra = ""
    history.append({"role": "assistant", "content": ""})
    tool_note = ""
    yield history, gr.update(), session_payload, f"正在连接 {provider}…"
    try:
        for event in stream:
            if event["kind"] == "text":
                reply += event["text"]
                history[-1] = {"role": "assistant", "content": reply or "…"}
                yield history, gr.update(), session_payload, tool_note
            elif event["kind"] == "tool":
                detail = f"：{event['detail']}" if event.get("detail") else ""
                tool_note = f"正在调用 {event['name']}{detail}"
                yield history, gr.update(value=None), session_payload, tool_note
            elif event["kind"] == "tool_error":
                tool_note = f"⚠ {event.get('name')} 执行出错：{event.get('detail')}"
                yield history, gr.update(value=None), session_payload, tool_note
            elif event["kind"] == "fatal":
                reply = f"⚠ {event.get('line', '')}"
                history[-1] = {"role": "assistant", "content": reply}
                yield history, gr.update(value=None), session_payload, reply
            elif event["kind"] == "result":
                if event.get("text"):
                    reply = event["text"]
                    history[-1] = {"role": "assistant", "content": reply}
                session_id = event.get("session_id") or session_id
                session_payload = _session_payload(provider, session_id, conversation_id)
                usage_extra = qoder_api.result_usage_extra(event)
                if provider == "qoder":
                    usage_note = qoder_api.result_note(event)
                else:
                    cost = event.get("cost_usd")
                    usage_note = f" ｜ 成本 ${cost:.4f}" if isinstance(cost, (int, float)) else ""
                tool_note = ""
                yield history, gr.update(value=None), session_payload, f"本轮完成{usage_note}"
            elif event["kind"] == "stderr":
                tool_note = f"{event['line'][:160]}"
                yield history, gr.update(value=None), session_payload, tool_note
    finally:
        stream.stop()
        if conversation_id:
            try:
                chat_history.append_assistant_turn(
                    conversation_id,
                    provider,
                    session_id,
                    history[-1].get("content") or reply,
                    turn_id=turn_id,
                    model=model,
                )
            except Exception:
                _LOGGER.exception("写入聊天历史助手消息失败")

    chat_log.log_turn("assistant", reply, session_id, extra=usage_extra)
    yield history, gr.update(value=None), session_payload, _session_info_md(session_id)


def build_chat_panel(timer: gr.Timer, active_job: gr.State, active_view: gr.State,
                     provider_state: gr.State, model_state: gr.State,
                     session_state: gr.State, provider_control=None,
                     model_control=None) -> tuple[gr.Group, dict]:
    """构建聊天主面板，返回 (面板 Group, 组件引用) 供侧边栏切换与外部联动。"""
    with gr.Group(elem_classes=["chat-view", "view-panel"]) as panel:
        cursor_state = gr.State(0)  # 任务事件渲染游标（持久）
        busy_state = gr.State(False)
        job_conversations = gr.State({})
        with gr.Row(elem_classes=["chat-history"]):
            history_dd = gr.Dropdown(
                label="历史对话",
                choices=_history_choices(),
                value=None,
                interactive=True,
                allow_custom_value=False,
                container=False,
                scale=7,
            )
            btn_new_chat = gr.Button("新对话", size="sm", scale=0, min_width=90)
            btn_delete_history = gr.Button("删除选中历史", variant="stop", size="sm", scale=0)
        chatbot = gr.Chatbot(
            type="messages",
            height=CHAT_HEIGHT_DEFAULT,     # 仅作 flex-basis，弹性布局下自动占满剩余空间
            label="对话",
            show_copy_button=True,
            elem_classes=["chat-fill"],     # CSS 弹性填满（见 __init__.py 聊天视图规则）
        )
        status = gr.Markdown("", container=True)  # 任务进度/会话状态（初始为空）
        msg = gr.MultimodalTextbox(
            # text 必须在白名单：粘贴大段文本时 Gradio 前端会转成 paste.txt 附件提交，
            # 只有 image 的话后端 preprocess 直接 raise Error，消息发不出去（Gradio issue #10630）
            file_types=["image", "text"],
            placeholder="输入消息，可附截图；@文件路径 引用文件（如 @pipeline/02-test-points/xxx.md）；/命令 调用 SKILL",
            label="消息",
            lines=5, max_lines=12,          # 预填讨论 prompt 时可撑开，flex 布局下对话区自动让位
        )
        with gr.Row(visible=False):
            btn_copy_context = gr.Button("生成上下文到 Qoder", size="sm", scale=0)
            qoder_context = gr.Textbox(
                label="可复制上下文（不含令牌、日志和任务原文）",
                lines=2, interactive=False, show_copy_button=True, scale=7,
            )
        # 实时联想候选区（/ SKILL 命令、@ 文件引用；点击回填输入框）
        # suggest_component 在 Blocks 上下文中创建（初始化完整），事件回调中复用（勿新建）
        suggest_component = gr.Textbox(visible=False)
        suggestions = gr.Dataset(
            components=[suggest_component],
            samples=[],
            label="候选（点击回填）",
            headers=["候选"],
            type="index",
            samples_per_page=8,
            visible=False,
            container=False,
            elem_classes=["suggest-panel"],  # CLI 风格 CSS
        )
        cand_state = gr.State([])   # 当前展示的候选列表
        cand_kind = gr.State("@")   # 当前触发类型（@ 文件 / / 命令）

        # ---------------------------------------------------------------
        # 发送消息：/ 命令 → SKILL 后台任务；普通消息 → 流式聊天
        # ---------------------------------------------------------------
        def control_updates(busy: bool):
            update = gr.update(interactive=not busy)
            return update, update, update

        def on_submit(payload: dict, history: list, session_data: dict | None,
                      provider: str, model: str | None, busy: bool, job_map: dict):
            if busy:
                yield history, gr.update(), session_data, "请等待当前对话或任务完成", busy, job_map, *control_updates(True)
                return
            text = (payload.get("text") or "").strip()
            attachments = save_uploaded_images(payload.get("files") or [], config.DIR_CHAT_UPLOADS)
            if not text and not attachments:
                yield history, gr.update(), session_data, "请输入消息或附上截图", busy, job_map, *control_updates(busy)
                return

            session_data = _ensure_conversation(session_data, provider)
            session_id = _session_id_for_provider(session_data, provider)
            conversation_id = _conversation_id_for_provider(session_data, provider)
            prompt = _build_prompt_with_attachments(text, attachments)

            command = parse_slash_command(text)
            if command is not None:
                key, arg = command
                if key == "__unknown__":
                    known = "、".join(f"/{k}" for k in config.SKILLS)
                    yield history, gr.update(), session_data, f"未知命令，可用：{known}", busy, job_map, *control_updates(busy)
                    return
                task_prompt = config.build_skill_prompt(key, arg, provider=provider)
                if attachments:
                    task_prompt += "\n\n" + _build_prompt_with_attachments("", attachments)
                try:
                    job = get_job_manager().start_agent(
                        task_prompt, title=f"SKILL·{config.SKILLS[key]['label']}", kind="skill",
                        provider=provider, model=model,
                    )
                except RuntimeError as exc:
                    yield history, gr.update(), session_data, f"启动失败：{exc}", busy, job_map, *control_updates(busy)
                    return
                history = list(history) + [{"role": "user", "content": text}]
                try:
                    chat_history.append_user_turn(
                        conversation_id,
                        provider,
                        session_id,
                        text,
                        turn_id=job.id,
                        model=model,
                    )
                except Exception:
                    _LOGGER.exception("写入 SKILL 聊天历史失败")
                chat_log.log_turn("user", text, session_id, extra=f"SKILL 任务 {job.id}")
                job_map = {**job_map, job.id: conversation_id}
                yield history, job.id, session_data, f"任务已启动：{job.title}（进度见状态行，完成后输出概览）", True, job_map, *control_updates(True)
                return

            display_text = text if text else "（附件）"
            if prompt.strip():
                prompt, refs = resolve_refs(prompt)
                if refs:
                    display_text = text + "\n\n" + "\n".join(f"[引用] {r}" for r in refs)
            yield history, gr.update(), session_data, "正在准备对话…", True, job_map, *control_updates(True)
            last_frame = (history, gr.update(), session_data, "正在准备对话…")
            try:
                for frame in stream_chat(prompt, display_text, history, session_data, provider, model):
                    last_frame = frame
                    yield (*frame, True, job_map, *control_updates(True))
            except Exception as exc:
                _LOGGER.exception("聊天流处理失败")
                yield last_frame[0], gr.update(value=None), last_frame[2], f"聊天失败：{exc}", False, job_map, *control_updates(False)
                return
            yield last_frame[0], gr.update(value=None), last_frame[2], last_frame[3], False, job_map, *control_updates(False)

        def refresh_history(session_data: dict | None, provider: str):
            return _history_update(session_data, provider)

        msg.submit(
            on_submit,
            inputs=[msg, chatbot, session_state, provider_state, model_state, busy_state, job_conversations],
            outputs=[chatbot, active_job, session_state, status, busy_state, job_conversations,
                     btn_new_chat, history_dd, btn_delete_history],
            show_progress="hidden",
        ).success(
            refresh_history,
            inputs=[session_state, provider_state],
            outputs=[history_dd],
            show_progress="hidden",
        )

        def restore_history(conversation_id: str | None, busy: bool):
            if busy:
                return gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), "请等待当前对话或任务完成", gr.update(), gr.update()
            if not conversation_id:
                return gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), "请选择历史对话", gr.update(), gr.update()
            item = chat_history.get_conversation(conversation_id)
            if item is None:
                return gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), "历史对话不存在或已删除", gr.update(), gr.update()
            provider = item["provider"]
            model = item.get("model") or config.QODERCN_MODEL_DEFAULT
            messages = [
                {"role": message["role"], "content": message["content"]}
                for message in item["messages"]
            ]
            session_data = _session_payload(provider, item.get("agent_session_id"), item["id"])
            return (
                messages,
                session_data,
                provider,
                model,
                gr.update(value=provider),
                gr.update(value=model, interactive=provider == "qoder"),
                f"已恢复历史对话：{item['title']}",
                gr.update(value=None),
                gr.update(choices=_history_choices(), value=item["id"]),
            )

        def new_chat(busy: bool):
            if busy:
                return gr.update(), gr.update(), "请等待当前对话或任务完成", gr.update(), gr.update(), busy
            return [], None, "已开始新对话", gr.update(value=None), gr.update(choices=_history_choices(), value=None), False

        def delete_history(conversation_id: str | None, session_data: dict | None,
                           provider: str, busy: bool):
            if busy:
                return gr.update(), gr.update(), gr.update(), "请等待当前对话或任务完成", gr.update()
            if not conversation_id:
                return gr.update(), gr.update(), gr.update(), "请先选择要删除的历史对话", gr.update()
            deleted = chat_history.delete_conversation(conversation_id)
            if not deleted:
                return gr.update(choices=_history_choices(), value=None), gr.update(), gr.update(), "历史对话不存在或已删除", gr.update()
            current_id = _conversation_id_for_provider(session_data, provider)
            if current_id == conversation_id:
                return (
                    gr.update(choices=_history_choices(), value=None),
                    [],
                    None,
                    "历史对话已删除，当前会话已清空",
                    gr.update(value=None),
                )
            return (
                gr.update(choices=_history_choices(), value=None),
                gr.update(),
                gr.update(),
                "历史对话已删除",
                gr.update(),
            )

        history_dd.change(
            restore_history,
            inputs=[history_dd, busy_state],
            outputs=[chatbot, session_state, provider_state, model_state,
                     provider_control, model_control, status, msg, history_dd],
            show_progress="hidden",
        )
        btn_new_chat.click(
            new_chat,
            inputs=[busy_state],
            outputs=[chatbot, session_state, status, msg, history_dd, busy_state],
            show_progress="hidden",
        )
        btn_delete_history.click(
            delete_history,
            inputs=[history_dd, session_state, provider_state, busy_state],
            outputs=[history_dd, chatbot, session_state, status, msg],
            show_progress="hidden",
        )

        # 发送后隐藏联想候选（与主流程解耦，避免各分支重复输出）
        msg.submit(
            lambda: gr.update(visible=False),
            inputs=[], outputs=[suggestions], show_progress="hidden", queue=False,
        )

        def build_qoder_context(payload: dict, job_id_value: str | None, view_name: str):
            import json
            import re

            text = (payload or {}).get("text") or ""
            attachments = list((payload or {}).get("files") or [])
            references = re.findall(r"@([^\s@，。,；;：:]+)", text)
            job = get_job_manager().get(job_id_value or "")
            task = None
            if job:
                task = {
                    "id": job.id, "kind": job.kind, "title": job.title,
                    "status": job.status, "business_status": job.meta.get("business_status"),
                    "stage": job.meta.get("stage"),
                }
            context = {
                "project_root": str(config.PROJECT_ROOT),
                "current_view": view_name or "聊天",
                "selected_artifacts": attachments + references,
                "task_summary": task,
                "instruction": "请基于上述项目上下文继续分析；不要读取或输出凭据、Cookie、令牌。",
            }
            return json.dumps(context, ensure_ascii=False, indent=2)

        btn_copy_context.click(
            build_qoder_context,
            inputs=[msg, active_job, active_view],
            outputs=[qoder_context],
            show_progress="hidden",
        )

        # ---------------------------------------------------------------
        # 输入实时联想：末尾 @token → 文件候选；行首 /token → SKILL 候选
        # ---------------------------------------------------------------
        def on_input_suggest(payload: dict):
            text = (payload or {}).get("text") or ""
            trig = detect_trigger(text)
            if trig is None:
                return dataset_update(suggest_component, [], "@", False), [], "@"
            kind, query = trig
            cands = filter_candidates(kind, query, build_candidates())
            if not cands:
                return dataset_update(suggest_component, [], kind, False), [], kind
            return dataset_update(suggest_component, cands, kind, True), cands, kind

        # MultimodalTextbox 文本输入只触发 change 事件（input 事件仅文件上传时 dispatch）
        msg.change(
            on_input_suggest,
            inputs=[msg], outputs=[suggestions, cand_state, cand_kind],
            show_progress="hidden", queue=False,
        )

        def pick_suggest(evt: gr.SelectData, payload: dict, cands: list, kind: str):
            idx = evt.index
            if not cands or idx is None or idx >= len(cands):
                return gr.update(), gr.update(visible=False)
            text = (payload or {}).get("text") or ""
            files = (payload or {}).get("files") or []
            new_text = replace_trigger(text, cands[idx]["insert"])
            return (
                gr.update(value={"text": new_text, "files": files}),
                gr.update(visible=False),
            )

        suggestions.select(
            pick_suggest,
            inputs=[msg, cand_state, cand_kind], outputs=[msg, suggestions],
            show_progress="hidden",
        )

        # ---------------------------------------------------------------
        # SKILL 任务精简渲染：工具调用不进聊天流，状态行显示进度，完成输出概览
        # ---------------------------------------------------------------
        def render_task_events(job_id: str, history: list, cursor: int,
                               session_data: dict | None, provider: str, job_map: dict):
            if not job_id:
                return gr.update(), cursor, gr.update(), gr.update(), gr.update(), job_map, gr.update(), gr.update(), gr.update(), gr.update()
            job = get_job_manager().get(job_id)
            if job is None:
                return gr.update(), cursor, None, "（任务记录不存在）", False, job_map, *control_updates(False), gr.update()
            events = job.events
            new_messages = []
            for ev in events[cursor:]:
                if ev.get("kind") in ("tool", "stderr", "init", "exit"):
                    continue
                message = event_to_message(ev)
                if message:
                    new_messages.append(message)
            if new_messages:
                history = list(history) + new_messages
            tools = sum(1 for e in events if e.get("kind") == "tool")
            errors = sum(1 for e in events if e.get("kind") == "tool_error")
            note = f"已执行 {tools} 次工具调用" + (f"，⚠ {errors} 次执行出错" if errors else "")
            if job.status != "running":
                conversation_id = job_map.get(job.id)
                if conversation_id:
                    task_messages = [
                        message
                        for ev in events
                        if ev.get("kind") not in ("tool", "stderr", "init", "exit")
                        for message in [event_to_message(ev)]
                        if message
                    ]
                    try:
                        chat_history.append_messages(
                            conversation_id,
                            provider,
                            job.meta.get("agent_session_id"),
                            task_messages,
                            turn_id=job.id,
                            model=job.meta.get("model"),
                        )
                    except Exception:
                        _LOGGER.exception("写入 SKILL 任务聊天历史失败")
                updated_map = dict(job_map)
                updated_map.pop(job.id, None)
                return (
                    history,
                    len(events),
                    None,
                    f"任务结束（{status_badge(job.status)}）：{job.title} ｜ {note}",
                    False,
                    updated_map,
                    *control_updates(False),
                    _history_update(session_data, provider),
                )
            return history, len(events), gr.update(), f"任务进行中：{job.title} ｜ {note}", True, job_map, *control_updates(True), gr.update()

        timer.tick(
            render_task_events,
            inputs=[active_job, chatbot, cursor_state, session_state, provider_state, job_conversations],
            outputs=[chatbot, cursor_state, active_job, status, busy_state, job_conversations,
                     btn_new_chat, history_dd, btn_delete_history, history_dd],
            show_progress="hidden",
        )

    return panel, {"chatbot": chatbot, "status": status, "session_state": session_state, "msg": msg}
