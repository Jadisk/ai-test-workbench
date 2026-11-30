# -*- coding: utf-8 -*-
"""Gradio UI 组装：单主面板（聊天中心）+ 侧边栏功能按钮视图切换。

生成类视图（测试点分析/用例生成/脚本生成）的任务在本页签内嵌任务区展示，
启动按钮由各视图自行绑定，不再切回聊天；唯一跨视图联动是「完善 SKILL」
（切到聊天视图并把讨论 prompt 预填进消息栏，以 .success 链解耦）。
"""
from __future__ import annotations

import gradio as gr

from .. import config, qoder_api
from ..jobs import get_job_manager
from . import chat, views_gen, views_mutation, views_ops, views_review

_CSS = """
#workbench-header { text-align: center; padding: 4px 0 0; }
#workbench-header h1 { margin-bottom: 2px; font-size: 22px; }
.sidebar .btn { justify-content: flex-start; }
.sidebar .quit-btn { margin-top: 24px; }
/* 页面整体滚动：视图容器不再限高（overflow 会裁剪 Dropdown 弹层，导致"下拉没反应"），
   只有明确的长列表区域保留局部滚动；聊天视图例外——弹性填满窗口（页内无 Dropdown 弹层） */
.shot-scroll .wrap { max-height: 240px; overflow-y: auto; }
.cases-grid .wrap { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); max-height: 260px; overflow-y: auto; align-content: start; gap: 6px 14px; }
.advice-table { max-height: 180px; overflow-y: auto; }
.task-result { max-height: 340px; overflow-y: auto; }
/* 聊天视图弹性填满：Gradio Group 真实 DOM 为 .gr-group > .styler > 组件，flex 须作用于 .styler；
   chatbot 的内联 height:340 恰作 flex-basis，flex-grow 占满剩余空间、flex-shrink 允许收缩 */
:root { --chat-reserved: 220px; }  /* 头部+供应商控件+页脚+容器 padding 预留高度 */
.chat-view { height: calc(100vh - var(--chat-reserved)); }
.chat-view .styler { display: flex; flex-direction: column; height: 100%; }
.chat-view .chat-fill { flex: 1 1 auto; min-height: 160px; }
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
.cases-list .wrap { display: grid; grid-template-columns: minmax(0, 1fr); max-height: 400px; overflow-y: auto; overflow-x: hidden; align-content: start; gap: 6px 0; }
.cases-list .wrap label, .cases-list .wrap label .wrap-inner, .cases-list .wrap label .label-text { min-width: 0; }
.cases-list .wrap label .label-text { white-space: normal; overflow-wrap: anywhere; }
/* 文档内容预览限高：内容长时框内滚动、不撑长页面（预览组件内无弹层，overflow 安全） */
.preview-scroll { max-height: 400px; overflow-y: auto; }
/* 用例生成页弹性布局（v1.8）：视图填满视口剩余高、右列预览占剩余空间，消除
   「预览外框 + cm-scroller 双层滚动 + 页面溢出 72px」三处滚动（下拉弹层在左列，右列限高安全）。
   --chat-reserved 与聊天页共用（头部+页脚+容器 padding，结构一致） */
.cases-view { height: calc(100vh - var(--chat-reserved)); }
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
            gr.Markdown(
                "# B站 AI 测试工程化工作台\n"
                "截图 → 测试点 → 用例 → 脚本 → 运行报告（Qoder CN SDK / Claude CLI）"
            )
            with gr.Row():
                provider_dd = gr.Dropdown(
                    label="AI 供应商",
                    choices=[("Qoder CN（Credits）", "qoder"), ("Claude CLI", "claude")],
                    value=config.AI_PROVIDER,
                    interactive=True,
                    scale=1,
                )
                model_dd = gr.Dropdown(
                    label="模型",
                    choices=initial_model_choices,
                    value=initial_model,
                    interactive=True,
                    allow_custom_value=True,
                    scale=2,
                )
                btn_refresh_models = gr.Button("刷新模型 / Credits", size="sm", scale=0)
                credits_md = gr.Markdown("Credits：点击刷新当前账号模型与额度")

            def on_provider_change(provider):
                default = config.QODERCN_MODEL_DEFAULT
                note = "Claude CLI 不使用 Qoder 模型与 Credits" if provider == "claude" else "Qoder 默认跟随账号模型；可点击刷新目录"
                return provider, default, gr.update(choices=[("跟随账号默认", default)], value=default), note, None

            def on_refresh_catalog(provider, current):
                if provider != "qoder":
                    return gr.update(), "Claude CLI 不使用 Qoder Credits"
                try:
                    catalog = qoder_api.fetch_catalog(model=current)
                    if catalog.get("error"):
                        return gr.update(), f"模型目录读取失败：{catalog['error']}"
                    choices = qoder_api.model_choices(catalog.get("models") or [], current)
                    return (
                        gr.update(choices=choices, value=current or config.QODERCN_MODEL_DEFAULT),
                        qoder_api.format_usage_md(catalog.get("usage")),
                    )
                except Exception as exc:
                    return gr.update(), f"模型目录读取失败：{qoder_api.sanitize_error(exc)}"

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

        with gr.Row(equal_height=False):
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
            with gr.Column(scale=7):
                view_chat, chat_refs = chat.build_chat_panel(
                    timer, active_job, active_view, provider_state, model_state, session_state,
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

        # ---------------- 完善 SKILL：切到聊天后把讨论 prompt 预填进消息栏 ----------------
        adv = analysis["advice"]
        adv["btn"].click(
            _make_switch(0), inputs=[],
            outputs=[*view_groups, *sidebar_buttons], show_progress="hidden",
        ).success(
            lambda: "聊天", inputs=[], outputs=[active_view], show_progress="hidden",
        ).success(
            adv["fn"],
            inputs=[*adv["inputs"], chat_refs["msg"]],
            outputs=[chat_refs["msg"], chat_refs["status"]],
            show_progress="hidden",
        )

    return demo
