# -*- coding: utf-8 -*-
"""Gradio UI 组装：固定侧边栏与右侧弹性视图切换。"""
from __future__ import annotations

import gradio as gr

from .. import config, qoder_api
from ..jobs import get_job_manager
from . import chat, views_gen, views_mutation, views_ops, views_review

_CSS = """
body { overflow: hidden; }
.gradio-container { max-width: none !important; height: 100vh; padding: 10px 16px !important; overflow: hidden; }
.gradio-container footer { display: none !important; }
#workbench-header { height: 92px; padding: 0; overflow: hidden; }
#workbench-header h1 { margin: 0 0 2px; font-size: 21px; }
.model-controls { width: 100%; max-width: none; margin: 4px 0 0; flex-wrap: nowrap !important; }
.model-controls .gr-dropdown, .model-controls .gr-button { margin: 0 !important; min-width: 0; }
.model-controls > .md { flex: 1 1 auto; min-width: max-content; align-self: center; margin: 0 !important; text-align: right; }
.model-controls > .md p { margin: 0; white-space: nowrap; }
.gradio-container .model-controls .md { text-align: right; }
.sidebar { height: 100%; overflow-y: auto; overflow-x: hidden; }
.sidebar .btn { justify-content: flex-start; }
.sidebar .quit-btn { margin-top: 24px; }
.app-shell { height: calc(100vh - 144px); min-height: 0; flex-wrap: nowrap !important; }
.workspace { height: 100%; min-width: 0; min-height: 0; overflow: hidden; }
.view-panel, .view-panel > .styler { height: 100%; min-height: 0; }
.view-panel > .styler { display: flex; flex-direction: column; overflow: hidden; }
.view-panel > .styler > .gr-markdown { flex-shrink: 0; }
.view-panel > .styler > .row { flex: 1 1 auto; min-height: 0; flex-wrap: nowrap !important; }
.view-panel .row > .column { height: 100%; min-width: 0 !important; min-height: 0; }
.view-panel .scroll-area { overflow-y: auto; min-height: 0; }
.view-panel .scroll-area .wrap { min-height: 0; }
.shot-scroll .wrap { max-height: 240px; overflow-y: auto; }
.cases-grid .wrap { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); max-height: 260px; overflow-y: auto; align-content: start; gap: 6px 14px; }
.task-result { max-height: 340px; overflow-y: auto; }
/* 聊天视图弹性填满：chatbot 内联 height 作为 flex-basis，输入区不收缩。 */
.chat-view { height: 100%; }
.chat-view .styler { display: flex; flex-direction: column; height: 100%; }
.chat-view .chat-fill { flex: 1 1 auto; min-height: 120px; }
.chat-view .chat-history { flex-shrink: 0; gap: 8px; }
.chat-view .chat-history .gr-dropdown { min-width: 0; }
.chat-view .chat-history .gr-button { margin: 0; }
/* 聊天输入框：前端 autoresize 按内容把 textarea 内联 height 撑到 max_lines(12) 封顶（~255px），
   弹性布局余量不足时会把组件底部发送/贴文件按钮顶出视口（小窗口/DPI 缩放下更易触发）。
   max-height 与内联 height 独立生效（实际渲染高 = min，无需 !important），超限后 textarea
   自身滚动（autoresize action 恒设 overflowY:scroll）；小视口连续收紧（420 = 预留 160 +
   chatbot 下限 160 + status ~20 + 输入框外壳 ~58 + 缓冲），保证最坏情况下一屏容纳 */
.chat-view textarea { max-height: min(220px, calc(100vh - 420px)); }
/* 输入框不参与 flex 收缩：styler 的 flex item 是组件外层的 .form 包装（坑：.block 在 form 里），
   form 被压缩时其内容（block）按自然高度溢出 form 画到容器外，按钮反被顶开；
   空间不足时让位应全部由 chat-fill 吸收（其 min-height 兜底） */
.chat-view .form { flex-shrink: 0; }
/* 脚本运行页测试文件列表：一行一个、长名换行、不出横向滚动（minmax(0,1fr)+min-width:0 防长名撑开） */
.runner-view .row > .column { display: flex; flex-direction: column; flex-wrap: nowrap; }
.runner-view .cases-list { flex: 1 1 auto; min-height: 100px; display: flex; flex-direction: column; }
.runner-view .cases-list .wrap { display: grid; grid-template-columns: minmax(0, 1fr); height: 100%; overflow-y: auto; overflow-x: hidden; align-content: start; gap: 6px 0; }
.cases-list .wrap label, .cases-list .wrap label .wrap-inner, .cases-list .wrap label .label-text { min-width: 0; }
.cases-list .wrap label { width: 100%; }
.cases-list .wrap label > span { flex: 1 1 auto; min-width: 0; white-space: normal; overflow-wrap: anywhere; }
.cases-list .wrap label .label-text { white-space: normal; overflow-wrap: anywhere; }
/* 文档内容预览限高：内容长时框内滚动、不撑长页面（预览组件内无弹层，overflow 安全） */
.preview-scroll { max-height: 400px; overflow-y: auto; }
/* 用例生成页弹性布局（v1.8）：视图填满视口剩余高、右列预览占剩余空间，消除
   「预览外框 + cm-scroller 双层滚动 + 页面溢出 72px」三处滚动（下拉弹层在左列，右列限高安全）。
   --chat-reserved 与聊天页共用（头部+页脚+容器 padding，结构一致） */
.cases-view { height: 100%; }
.cases-view .styler { display: flex; flex-direction: column; height: 100%; }
.cases-view .styler > .block { flex-shrink: 0; }  /* 视图标题：否则被 flex 压缩成数 px、文字溢出与按钮重叠 */
.cases-view .styler > .row { flex: 1 1 auto; min-height: 0; }
/* Row 是 equal_height=False（align-items: flex-start）：列不拉伸、各按内容高，
   须显式 height:100% 锚定行高，否则右列被预览内容撑到 3000+px；
   列自身须为 flex 容器预览的 flex:1 才生效（否则 height:auto 按内容撑开）；
   nowrap 必须：Gradio .column 默认 flex-wrap:wrap，子项（自然高 3000+ 的预览）超出
   容器高时会被横向「换列」推到右列右界之外（视觉整框空白，v1.8 实证两小时才揪出） */
.cases-view .row > .column {
  display: flex; flex-direction: column; flex-wrap: nowrap;
  height: 100%; min-height: 0;
}
.cases-view .task-area { flex-shrink: 0; }
/* 预览从固定 620px 改弹性：外框 flex 分配高、自身是唯一滚动宿主。Gradio Code 的 svelte
   规则给 wrapper/cm-editor 链设了 height:100%，懒挂载（display:none→显示）后 CodeMirror
   虚拟视口测量失准，内容在 DOM 却整框空白——中和为自然高恢复全渲染（!important 对抗
   svelte 内联优先级，此处必要；曾两度实测空白） */
.cases-view .preview-scroll.preview-tall {
  height: auto; max-height: none; flex: 1 1 auto; min-height: 220px;
  /* column 变 flex 后 Gradio .block 的 margin auto 在交叉轴吸空间，预览框被推到列右界外（视觉整框空白） */
  margin-left: 0; margin-right: 0;
}
.cases-view .preview-tall .codemirror-wrapper,
.cases-view .preview-tall .cm-editor,
.cases-view .preview-tall .cm-scroller { height: auto !important; max-height: none !important; }
/* 脚本生成勾选列表：未解析时保留占位高度（与解析后网格高度一致，左右列始终齐平） */
.cases-placeholder .wrap { min-height: 260px; }
/* 脚本生成 Excel 预览：固定高度（与左列解析后下边界对齐，实测校准）；
   列宽交还浏览器按内容自动分配（预览只留 4 个关键列，容器 ~510px 可完整展示，无需横滚）；
   min-width 56px 防窄列（如「优先级」仅 P1/P2）表头中文竖排（坑 11）；overflow-x 留作全列兜底 */
.excel-preview { height: 560px; overflow-x: auto; }
.excel-preview th, .excel-preview td { min-width: 56px; }
.analysis-view .row > .column { display: flex; flex-direction: column; flex-wrap: nowrap; }
.analysis-view .row > .column > * { flex-shrink: 0; }
.analysis-view .preview-scroll { flex: 1 1 0; height: 0; max-height: none; min-height: 120px; margin-left: 0; margin-right: 0; }
.analysis-view .preview-scroll .codemirror-wrapper,
.analysis-view .preview-scroll .cm-editor,
.analysis-view .preview-scroll .cm-scroller { height: auto !important; max-height: none !important; }
.runner-view .log-scroll { flex: 1 1 auto; min-height: 120px; height: auto; }
.runner-view .log-scroll .codemirror-wrapper,
.runner-view .log-scroll .cm-editor,
.runner-view .log-scroll .cm-scroller { height: auto !important; max-height: none !important; }
.runner-view .result-scroll { flex: 0 0 auto; max-height: 180px; overflow-y: auto; }
.review-view .review-module { display: flex; flex-direction: column; flex-wrap: nowrap; min-width: 0; min-height: 0; height: 100%; overflow-y: auto; border: 1px solid var(--border-color-primary); border-radius: 8px; padding: 8px; }
.review-view .review-module > * { flex-shrink: 0; width: 100%; min-width: 0; box-sizing: border-box; }
.review-view .review-inputs { min-width: 0; }
.review-view .review-inputs .wrap { width: 100%; min-width: 0; overflow-x: hidden; }
.review-view .review-inputs label { width: 100%; min-width: 0; }
.review-view .review-inputs label > span { white-space: normal; overflow-wrap: anywhere; }
.review-view .review-scroll { flex: 1 1 auto; min-width: 0; min-height: 90px; max-height: 250px; overflow-y: auto; }
.review-view .review-scroll .wrap { min-height: 0; }
.review-view .review-scroll pre { white-space: pre-wrap; overflow-wrap: anywhere; }
.review-view .review-log { flex: 1 1 auto; min-height: 100px; height: auto; }
.review-view .review-log .codemirror-wrapper,
.review-view .review-log .cm-editor,
.review-view .review-log .cm-scroller { height: auto !important; max-height: none !important; }
@media (max-width: 760px) {
  .review-view > .styler > .row { flex-direction: column; }
  .review-view > .styler > .row > .column { flex: 1 1 0 !important; height: auto; }
}
.scripts-view .excel-preview { height: auto; max-height: none; flex: 1 1 auto; min-height: 220px; margin-left: 0; margin-right: 0; }
.scripts-view .cases-grid .wrap { max-height: 180px; }
.mutation-view .row > .column { display: flex; flex-direction: column; flex-wrap: nowrap; }
.mutation-view .review-log { flex: 1 1 auto; min-height: 100px; height: auto; }
.mutation-view .review-log .codemirror-wrapper,
.mutation-view .review-log .cm-editor,
.mutation-view .review-log .cm-scroller { height: auto !important; max-height: none !important; }
.reports-view > .styler, .context-view > .styler { overflow-y: auto; }
/* 联想候选：CLI 风格（等宽、左对齐、hover 高亮成整行蓝底） */
.suggest-panel button { font-family: Consolas, "Courier New", monospace; text-align: left; justify-content: flex-start; }
.suggest-panel button:hover { background: #e3e7fd; }
"""

# 侧边栏按钮定义：(按钮文字, 视图序号)
_SIDEBAR = [
    ("聊天", 0), ("测试点分析", 1), ("用例生成", 2), ("脚本生成", 3),
    ("脚本运行", 4), ("结果报告", 5), ("变异测试", 6), ("回流评审", 7),
    ("项目上下文", 8),
]


def _quit_service() -> None:
    """退出服务：优雅停 uvicorn + 关闭 webview 窗口（launcher 保活循环随之收尾进程）。"""
    from .. import app as app_module  # 延迟导入：app 模块导入本模块，避免循环依赖
    app_module.stop_server()
    try:
        import webview
        for window in webview.windows:
            window.destroy()
    except Exception:
        pass  # 纯服务/浏览器模式无窗口可关，停服务即可


def build_ui() -> gr.Blocks:
    # 提前初始化 JobManager（建数据目录、恢复历史任务）
    get_job_manager()
    initial_model = config.normalize_model(config.QODERCN_MODEL) or config.QODERCN_MODEL_DEFAULT
    initial_model_choices = qoder_api.model_choices([], initial_model)

    with gr.Blocks(title="B站 AI 测试工程化工作台", theme=gr.themes.Soft(), css=_CSS) as demo:
        provider_state = gr.State(config.AI_PROVIDER)
        model_state = gr.State(initial_model)
        session_state = gr.State(None)
        with gr.Column(elem_id="workbench-header"):
            gr.Markdown("# B站 AI 测试工程化工作台")
            with gr.Row(elem_classes="model-controls"):
                provider_dd = gr.Dropdown(
                    choices=[("Qoder CN", "qoder"), ("Claude CLI", "claude")],
                    value=config.AI_PROVIDER,
                    interactive=True,
                    container=False,
                    scale=1,
                )
                model_dd = gr.Dropdown(
                    choices=initial_model_choices,
                    value=initial_model,
                    interactive=config.AI_PROVIDER == "qoder",
                    allow_custom_value=True,
                    container=False,
                    scale=2,
                )
                btn_refresh_models = gr.Button("刷新", size="sm", scale=0, min_width=70)
                credits_md = gr.Markdown("Credits：—")

            def on_provider_change(provider):
                default = config.QODERCN_MODEL_DEFAULT
                note = "" if provider == "claude" else "Credits：—"
                return (
                    provider, default,
                    gr.update(choices=[("跟随账号默认", default)], value=default,
                              interactive=provider == "qoder"),
                    note, None,
                )

            def on_refresh_catalog(provider, current):
                if provider != "qoder":
                    return gr.update(), ""
                try:
                    catalog = qoder_api.fetch_catalog()
                    if catalog.get("error"):
                        return gr.update(), f"刷新失败：{catalog['error']}"
                    choices = qoder_api.model_choices(catalog.get("models") or [], current)
                    return (
                        gr.update(choices=choices, value=current or config.QODERCN_MODEL_DEFAULT),
                        qoder_api.format_usage_md(catalog.get("usage")),
                    )
                except Exception as exc:
                    return gr.update(), f"刷新失败：{qoder_api.sanitize_error(exc)}"

            provider_dd.change(
                on_provider_change,
                inputs=[provider_dd],
                outputs=[provider_state, model_state, model_dd, credits_md, session_state],
                show_progress="hidden",
            )
            btn_refresh_models.click(
                on_refresh_catalog,
                inputs=[provider_dd, model_dd],
                outputs=[model_dd, credits_md],
                show_progress="hidden",
            )

        active_job = gr.State(None)  # 当前聊天流中渲染的 SKILL 任务 id（仅聊天 /命令）
        active_view = gr.State("聊天")
        timer = gr.Timer(config.POLL_INTERVAL_SEC)

        with gr.Row(equal_height=False, elem_classes="app-shell"):
            # ---------------- 侧边栏：功能按钮 ----------------
            with gr.Column(scale=0, min_width=180, elem_classes="sidebar"):
                sidebar_buttons = [gr.Button(text, variant="primary" if i == 0 else "secondary")
                                   for i, (text, _idx) in enumerate(_SIDEBAR)]
                # 服务常驻模式的唯一优雅退出入口（停 uvicorn + 关窗口 → launcher 收尾进程）
                btn_quit = gr.Button("退出服务", variant="stop", size="sm",
                                     elem_classes=["quit-btn"])
                btn_quit.click(_quit_service, inputs=[], outputs=[],
                               show_progress="hidden")

            # ---------------- 主区：功能视图（聊天默认可见） ----------------
            with gr.Column(scale=7, elem_classes="workspace"):
                view_chat, _chat_refs = chat.build_chat_panel(
                    timer, active_job, active_view, provider_state, model_state, session_state,
                    provider_dd, model_dd,
                )
                analysis = views_gen.build_analysis_view(timer, provider_state, model_state)
                cases = views_gen.build_cases_view(timer, provider_state, model_state)
                scripts = views_gen.build_scripts_view(timer, provider_state, model_state)
                view_runner = views_ops.build_runner_view(timer)
                view_reports = views_ops.build_reports_view(timer)
                view_context = views_ops.build_context_view(timer)
                view_mutation = views_mutation.build_mutation_view(timer)
                view_review = views_review.build_review_view(timer)

        view_groups = [view_chat, analysis["view"], cases["view"], scripts["view"],
                       view_runner, view_reports, view_mutation, view_review, view_context]

        # ---------------- 侧边栏切换视图（含按钮高亮联动） ----------------
        def _make_switch(idx: int):
            def _switch():
                views = [gr.update(visible=i == idx) for i in range(len(view_groups))]
                buttons = [gr.update(variant="primary" if i == idx else "secondary")
                           for i in range(len(view_groups))]
                return views + buttons
            return _switch

        for button, (_text, idx) in zip(sidebar_buttons, _SIDEBAR):
            button.click(_make_switch(idx), inputs=[],
                         outputs=[*view_groups, *sidebar_buttons],
                         show_progress="hidden").success(
                lambda name=_text: name, inputs=[], outputs=[active_view], show_progress="hidden",
            )

        demo.load(
            None,
        js="""() => {
            if (window.__workbenchChatKeys) return;
            window.__workbenchChatKeys = true;
            document.addEventListener('keydown', (event) => {
                if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return;
                const area = event.target.closest ? event.target.closest('.chat-view textarea') : null;
                if (!area) return;
                event.preventDefault();
                event.stopImmediatePropagation();
                if (event.ctrlKey && !event.shiftKey && !event.altKey && !event.metaKey) {
                    const start = area.selectionStart;
                    const end = area.selectionEnd;
                    area.setRangeText('\\n', start, end, 'end');
                    area.dispatchEvent(new InputEvent('input', {bubbles: true, data: '\\n', inputType: 'insertLineBreak'}));
                    return;
                }
                if (!event.ctrlKey && !event.shiftKey && !event.altKey && !event.metaKey) {
                    const button = area.closest('.multimodal-textbox').querySelector('.submit-button');
                    if (button && !button.disabled) button.click();
                }
            }, true);
        }""",
        )
        return demo
