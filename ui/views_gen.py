# -*- coding: utf-8 -*-
"""生成类功能视图：测试点分析 / 用例生成 / 脚本生成。

统一模式：视图收集参数 → 构造 prompt → JobManager 启动 claude 任务 →
任务在本页签内嵌任务区展示（状态 + 精简过程 + 结果概览），不切换视图。
"""
from __future__ import annotations

from pathlib import Path

import gradio as gr

from .. import config
from ..jobs import get_job_manager
from ..standard import (
    StandardError, load_standard_asset, load_standard_page, load_standard_page_for_screenshot,
    standard_choices,
)
from .common import (
    bind_task_area,
    build_task_area,
    generated_case_ids,
    list_choices,
    parse_excel_cases,
    preview_xlsx,
    read_text,
)


def _latest(stage: str) -> str | None:
    try:
        return load_standard_page(root=config.PROJECT_ROOT, required=(stage,))[stage]
    except StandardError:
        return None


def _points_text(path: str | None) -> str:
    if not path:
        return "（暂无标准版测试点）"
    try:
        return read_text(load_standard_asset(path, "test_points", root=config.PROJECT_ROOT)["test_points"])
    except StandardError as exc:
        return f"（{exc}）"


def _excel_preview(path: str | None):
    if not path:
        return gr.update(value=[["（请先选择标准用例）"]], headers=None)
    try:
        data = preview_xlsx(
            load_standard_asset(path, "test_cases", root=config.PROJECT_ROOT)["test_cases"],
            cols=("用例编号", "优先级", "测试步骤", "预期结果"),
        )
    except StandardError as exc:
        return gr.update(value=[[f"（{exc}）"]], headers=None)
    if len(data) > 1:
        return gr.update(value=data[1:], headers=data[0])
    return gr.update(value=data, headers=None)


# ---------------------------------------------------------------------------
# 测试点分析视图
# ---------------------------------------------------------------------------
def build_analysis_view(timer: gr.Timer, provider_state: gr.State, model_state: gr.State) -> dict:
    """构建测试点分析视图：单选截图 + 内嵌任务区与最新标准版只读预览。"""
    with gr.Group(visible=False, elem_classes=["analysis-view", "view-panel"]) as view:
        gr.Markdown(
            "### 测试点分析　选择 `pipeline/01-screenshots/` 中的截图，"
            "生成后自动同步标准测试点与 `pipeline/standard.json`。"
        )
        shot_choices = list_choices(config.DIR_SHOT_TEST_POINTS, (".png", ".jpg"))
        initial_shot = shot_choices[0][1] if shot_choices else None
        try:
            initial_point = (
                load_standard_page_for_screenshot(initial_shot, root=config.PROJECT_ROOT)["test_points"]
                if initial_shot else None
            )
        except StandardError:
            initial_point = None
        with gr.Row():
            with gr.Column(scale=1, elem_classes=["analysis-controls", "scroll-area"]):
                with gr.Row():
                    shots_dd = gr.Dropdown(
                        label="选择截图", choices=shot_choices, value=initial_shot,
                        interactive=True, allow_custom_value=False, container=False,
                    )
                    btn_refresh = gr.Button("刷新", size="sm", scale=0, min_width=70)
                shot_preview = gr.Image(label="截图预览", interactive=False, height=220)
                note = gr.Textbox(
                    label="补充说明（可选）", lines=2,
                    placeholder="如：重点关注顶部导航与弹窗；指定页面写 page=search",
                )
                btn_start = gr.Button("开始分析", variant="primary")
            with gr.Column(scale=1):
                area = build_task_area()
                point_preview = gr.Code(
                    value=_points_text(initial_point),
                    label="标准版测试点预览（只读）", language="markdown",
                    interactive=False, wrap_lines=True,
                    elem_classes=["preview-scroll"],
                )
        bind_task_area(timer, area)

        btn_refresh.click(
            lambda current: gr.update(
                choices=list_choices(config.DIR_SHOT_TEST_POINTS, (".png", ".jpg")), value=current,
            ),
            inputs=[shots_dd], outputs=[shots_dd],
        )

        def on_shot_change(path):
            if not path:
                return None, "（暂无标准版测试点）"
            try:
                return path, _points_text(load_standard_page_for_screenshot(
                    path, root=config.PROJECT_ROOT,
                )["test_points"])
            except StandardError as exc:
                return path, f"（{exc}）"

        shots_dd.change(
            on_shot_change, inputs=[shots_dd], outputs=[shot_preview, point_preview],
            show_progress="hidden",
        )

        def start_fn(shots, note_text, provider, model):
            if not shots:
                return None, "请先选择一张截图"
            try:
                if not Path(shots).resolve().is_relative_to(config.DIR_SHOT_TEST_POINTS.resolve()):
                    raise ValueError("所选截图不在标准版目录内")
                prompt = config.build_analysis_prompt(shots, note_text or "", provider=provider)
                job = get_job_manager().start_agent(
                    prompt, title="测试点分析", kind="analysis", provider=provider, model=model,
                )
            except (RuntimeError, ValueError) as exc:
                return None, f"启动失败：{exc}"
            return job.id, f"**{job.title}** 已启动，过程与结果在本页签右侧展示"

        btn_start.click(
            start_fn, inputs=[shots_dd, note, provider_state, model_state],
            outputs=[area["job_id"], area["status_md"]], show_progress="hidden",
        )

        return {"view": view, "task": area}


# ---------------------------------------------------------------------------
# 用例生成视图
# ---------------------------------------------------------------------------
def build_cases_view(timer: gr.Timer, provider_state: gr.State, model_state: gr.State) -> dict:
    # elem_classes=["cases-view"]：右列弹性布局锚点（预览占满剩余高、单层滚动，见 __init__ CSS）
    with gr.Group(visible=False, elem_classes=["cases-view", "view-panel"]) as view:
        gr.Markdown(
            "### 用例生成　选择 `pipeline/02-test-points/` 中的标准测试点，"
            "生成后自动同步标准用例与 `pipeline/standard.json`。"
        )
        initial_point = _latest("test_points")
        point_choices = standard_choices("test_points", root=config.PROJECT_ROOT)
        with gr.Row():
            with gr.Column(scale=1):
                with gr.Row():
                    point_dd = gr.Dropdown(
                        label="选择标准测试点", choices=point_choices, value=initial_point,
                        interactive=True, allow_custom_value=False, container=False,
                    )
                    btn_refresh = gr.Button("刷新", size="sm", scale=0, min_width=70)
                note = gr.Textbox(
                    label="补充说明（可选）", lines=2,
                    placeholder="如：无接口文档，接口测试维度整体排除",
                )
                btn_start = gr.Button("生成用例 Excel", variant="primary")
            with gr.Column(scale=1):
                area = build_task_area()
                point_preview = gr.Code(
                    value=_points_text(initial_point),
                    label="标准版测试点预览（只读）", language="markdown",
                    interactive=False, wrap_lines=True,
                    elem_classes=["preview-scroll", "preview-tall"],
                )
        bind_task_area(timer, area)

        btn_refresh.click(
            lambda current: gr.update(
                choices=standard_choices("test_points", root=config.PROJECT_ROOT), value=current,
            ),
            inputs=[point_dd], outputs=[point_dd],
        )
        point_dd.change(
            lambda path: _points_text(path), inputs=[point_dd], outputs=[point_preview],
            show_progress="hidden",
        )

        def start_fn(standard_file, note_text, provider, model):
            try:
                prompt = config.build_cases_prompt(
                    note_text or "", provider=provider, standard_file=standard_file,
                )
                job = get_job_manager().start_agent(
                    prompt, title="用例生成", kind="cases", provider=provider, model=model,
                )
            except (RuntimeError, StandardError) as exc:
                return None, f"启动失败：{exc}"
            return job.id, f"**{job.title}** 已启动，过程与结果在本页签右侧展示"

        btn_start.click(
            start_fn, inputs=[point_dd, note, provider_state, model_state],
            outputs=[area["job_id"], area["status_md"]], show_progress="hidden",
        )

        return {"view": view, "task": area}


# ---------------------------------------------------------------------------
# 脚本生成视图
# ---------------------------------------------------------------------------
def build_scripts_view(timer: gr.Timer, provider_state: gr.State, model_state: gr.State) -> dict:
    with gr.Group(visible=False, elem_classes=["cases-view", "scripts-view", "view-panel"]) as view:
        gr.Markdown(
            "### 脚本生成　选择 `pipeline/03-test-cases/` 中的标准用例，"
            "按编号前缀路由 script-func / script-ui / script-perf，draft 通过后自动同步标准脚本与清单。"
        )
        initial_excel = _latest("test_cases")
        excel_choices = standard_choices("test_cases", root=config.PROJECT_ROOT)
        with gr.Row():
            with gr.Column(scale=1):
                with gr.Row():
                    excel_dd = gr.Dropdown(
                        label="选择标准用例", choices=excel_choices, value=initial_excel,
                        interactive=True, allow_custom_value=False, container=False,
                    )
                    btn_refresh = gr.Button("刷新", size="sm", scale=0, min_width=70)
                with gr.Row():
                    btn_parse = gr.Button("解析用例", variant="secondary")
                parse_status = gr.Markdown("点击「解析用例」读取所选标准用例后在此勾选")
                with gr.Row():                      # 数量上限 + 显示全部
                    limit_num = gr.Number(
                        label="数量上限（留空或 0 = 不限）", value=None, precision=0,
                        minimum=0, maximum=200, scale=2,
                    )
                    show_all_cb = gr.Checkbox(
                        label="显示全部可选项（含未标记自动化；已生成仍隐藏）", value=False, scale=1,
                    )
                cases_check = gr.CheckboxGroup(
                    label="勾选要生成的用例（编号 ｜ 自动化状态 ｜ 名称）",
                    choices=[], interactive=True,
                    show_select_all=True,           # 原生全选/清空
                    elem_classes=["cases-grid", "cases-placeholder"],  # 两列限高滚动；未解析时保留占位高度（CSS）
                )
                btn_gen = gr.Button("生成自动化脚本", variant="primary")
            with gr.Column(scale=1):
                area = build_task_area()
                # 预览只保留 4 个关键列（编号/优先级/步骤/预期结果）——容器 ~510px 内 7 列必横滚截断，
                # 4 列按内容分配列宽可完整展示；高度与左列「解析后」对齐（实测校准），未解析时由左列占位高度保持齐平
                # gr.DataFrame 传二维列表时首行会被当数据行，列名须拆到 headers 参数（否则表头显示列序号）
                _preview = _excel_preview(initial_excel)
                _data = _preview.get("value") or []
                xlsx_preview = gr.DataFrame(
                    value=_data[1:] if len(_data) > 1 else _data,
                    headers=_data[0] if len(_data) > 1 else None,
                    label="标准版 Excel 预览（前 30 行 ｜ 编号 / 优先级 / 测试步骤 / 预期结果）", interactive=False,
                    wrap=True, elem_classes=["excel-preview"],   # 固定高度（Gradio 无 height 参数，CSS 控制）；列宽自适应容器
                )
        bind_task_area(timer, area)

        cases_state = gr.State([])
        generated_state = gr.State(set())

        btn_refresh.click(
            lambda current: gr.update(
                choices=standard_choices("test_cases", root=config.PROJECT_ROOT), value=current,
            ),
            inputs=[excel_dd], outputs=[excel_dd],
        )
        excel_dd.change(
            lambda path: (_excel_preview(path), gr.update(choices=[], value=[]), "请重新解析所选用例", [], set()),
            inputs=[excel_dd],
            outputs=[xlsx_preview, cases_check, parse_status, cases_state, generated_state],
            show_progress="hidden",
        )

        def _visible_cases(cases: list, generated: set, show_all: bool) -> list:
            """已生成用例不进入勾选集合；显示全部仅放宽自动化状态过滤。"""
            candidates = cases if show_all else [c for c in cases if c["auto"] == "计划自动化"]
            return [c for c in candidates if c["id"] not in generated]

        def _choices_of(cases: list, generated: set, show_all: bool) -> list[tuple[str, str]]:
            return [
                (
                    f"{case['id']} ｜ {case['auto'] or '未标记'} ｜ {case['name'][:26]}",
                    case["id"],
                )
                for case in _visible_cases(cases, generated, show_all)
            ]

        def on_parse(standard_file, show_all):
            """解析所选标准版 Excel：全量用例清单 + 默认勾选（可自动化且未生成）。"""
            try:
                cases = parse_excel_cases(load_standard_asset(
                    standard_file, "test_cases", root=config.PROJECT_ROOT,
                )["test_cases"])
                generated = generated_case_ids()
            except Exception as exc:
                return gr.update(), f"解析失败：{exc}", [], set(), _excel_preview(standard_file)
            autoable = [c for c in cases if c["auto"] == "计划自动化"]
            default_selected = [c["id"] for c in autoable if c["id"] not in generated]
            summary = (
                f"共解析 {len(cases)} 条用例；可自动化 {len(autoable)} 条；"
                f"已生成脚本 {len([c for c in cases if c['id'] in generated])} 条；"
                f"默认勾选 {len(default_selected)} 条（可自动化且未生成）"
            )
            update = gr.update(
                choices=_choices_of(cases, generated, show_all), value=default_selected,
            )
            return update, summary, cases, generated, _excel_preview(standard_file)

        btn_parse.click(
            on_parse, inputs=[excel_dd, show_all_cb],
            outputs=[cases_check, parse_status, cases_state, generated_state, xlsx_preview],
        )

        def on_toggle_show_all(show_all, cases, generated, current_selected):
            """切换显示范围：保留勾选中仍在可见集合内的编号。"""
            cases = cases or []
            generated = generated or set()
            visible_ids = {c["id"] for c in _visible_cases(cases, generated, show_all)}
            keep = [cid for cid in (current_selected or []) if cid in visible_ids]
            return gr.update(choices=_choices_of(cases, generated, show_all), value=keep)

        show_all_cb.change(
            on_toggle_show_all,
            inputs=[show_all_cb, cases_state, generated_state, cases_check],
            outputs=[cases_check], show_progress="hidden",
        )

        def start_fn(standard_file, selected_ids, limit, generated, provider, model):
            """提交生成：已生成的用例不出现在勾选集合，提交时再次强制过滤。"""
            if not selected_ids:
                return None, "请先解析用例并勾选要生成的编号（勾选为空：无可生成用例）"
            generated = generated or set()
            skipped = [cid for cid in selected_ids if cid in generated]
            selected = [cid for cid in selected_ids if cid not in generated]
            if not selected:
                return None, "勾选的用例均已生成脚本（不可重复生成）；如需重新生成请先人工确认并处理已生成脚本"
            ids = ", ".join(selected)
            title = "脚本生成 " + (selected[0] + (f" 等{len(selected)}条" if len(selected) > 1 else ""))
            try:
                prompt = config.build_script_prompt(
                    ids, int(limit or 0), provider=provider, standard_file=standard_file,
                )
                job = get_job_manager().start_agent(
                    prompt, title=title, kind="scripts", provider=provider, model=model,
                )
            except (RuntimeError, StandardError) as exc:
                return None, f"启动失败：{exc}"
            note = f"（已跳过 {len(skipped)} 条已生成用例）" if skipped else ""
            return job.id, f"**{job.title}** 已启动{note}，过程与结果在本页签右侧展示"

        btn_gen.click(
            start_fn, inputs=[excel_dd, cases_check, limit_num, generated_state, provider_state, model_state],
            outputs=[area["job_id"], area["status_md"]], show_progress="hidden",
        )

        return {"view": view, "task": area}
