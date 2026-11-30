# -*- coding: utf-8 -*-
"""工作台全局配置：路径常量、SKILL 注册表、prompt 模板、命令构建。

所有路径锚定项目根目录（workbench/ 的上一级），保证从任意工作目录启动均可用。
产物目录约定与 CLAUDE.md / 各 SKILL.md 保持一致，不新增第四套目录体系。
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

from .auth import create_session_token, is_loopback_host
from .standard import load_standard_asset, load_standard_page

# ---------------------------------------------------------------------------
# 项目根目录与产物目录
# ---------------------------------------------------------------------------
# 开发模式：workbench/config.py 的上一级；exe 模式（PyInstaller frozen）：
# 优先环境变量 WORKBENCH_PROJECT_ROOT，否则从 exe 所在目录向上查找
# 优先 AGENTS.md；只有祖先中不存在 AGENTS.md 时才回退 CLAUDE.md。
def _find_project_root(start: Path) -> Path:
    for candidate in [start, *start.parents]:
        for marker in ("AGENTS.md", "CLAUDE.md"):
            if (candidate / marker).is_file() and (candidate / "pytest.ini").is_file():
                return candidate
    return start


if getattr(sys, "frozen", False):
    _ROOT_ENV = os.environ.get("WORKBENCH_PROJECT_ROOT", "").strip()
    if _ROOT_ENV:
        PROJECT_ROOT = Path(_ROOT_ENV)
    else:
        PROJECT_ROOT = _find_project_root(Path(sys.executable).resolve().parent)
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent

DIR_TEST_POINTS = PROJECT_ROOT / "pipeline" / "02-test-points"          # 测试点文档 *.md
DIR_TEST_CASES = PROJECT_ROOT / "pipeline" / "03-test-cases"            # 测试用例 *.xlsx
DIR_TESTS = PROJECT_ROOT / "pipeline" / "04-test-scripts"              # pytest 用例脚本
DIR_PAGES = PROJECT_ROOT / "src" / "pages"                               # POM 页面对象
DIR_SCREENSHOTS = PROJECT_ROOT / "pipeline" / "01-screenshots"          # 测试点分析输入截图
DIR_SHOT_TEST_POINTS = DIR_SCREENSHOTS                                 # 输入截图直接位于 01-screenshots/
DIR_SHOT_FAILURES = PROJECT_ROOT / "pipeline" / "05-results" / "screenshots" / "failures"
DIR_SHOT_SCRIPT_OUTPUT = PROJECT_ROOT / "pipeline" / "05-results" / "script-output"
DIR_RESULTS = PROJECT_ROOT / "pipeline" / "05-results" / "reports"      # pytest 日志、摘要与正式报告
DIR_TMP = PROJECT_ROOT / "debug" / "scratch" / "workbench"             # 工作台专用临时目录
DIR_CHAT_UPLOADS = DIR_TMP / "chat-uploads"             # 聊天面板附件
DIR_MUTATION_RESULTS = PROJECT_ROOT / "mutation-testing" / "results"
DIR_MUTATION_BINDINGS = PROJECT_ROOT / "mutation-testing" / "bindings"
DIR_REVIEW_DRAFTS = DIR_TMP / "review-drafts"
FILE_REVIEW_LEDGER = PROJECT_ROOT / "optimization-ledger" / "review-ledger.md"

FILE_CLAUDE_MD = PROJECT_ROOT / "CLAUDE.md"

# ---------------------------------------------------------------------------
# 工作台自身运行数据目录（任务记录 / 日志 / junit 报告）
# ---------------------------------------------------------------------------
DATA_DIR = Path(__file__).resolve().parent / "data"
DIR_JOBS = DATA_DIR / "jobs"
DIR_JOB_LOGS = DATA_DIR / "logs"
DIR_REPORTS = DATA_DIR / "reports"
DIR_REVIEW_RECEIPTS = DATA_DIR / "review-receipts"
# 聊天历史放项目内稳定路径，避免重建 dist 时丢失
FILE_CHAT_HISTORY = PROJECT_ROOT / "workbench" / "data" / "chat_history.sqlite3"

# ---------------------------------------------------------------------------
# 可执行命令
# ---------------------------------------------------------------------------
# pytest 使用项目虚拟环境解释器
PYTEST_PYTHON = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"


def resolve_claude_exe() -> str:
    """解析 claude CLI 可执行文件路径。

    优先级：环境变量 WORKBENCH_CLAUDE_CMD 显式覆盖 > CLAUDE_CODE_EXECPATH
    （Claude Code 自身维护的安装路径，直连 exe 避免 cmd 中间层）> PATH 中的 claude。
    """
    override = os.environ.get("WORKBENCH_CLAUDE_CMD", "").strip()
    if override:
        return override
    from_env = os.environ.get("CLAUDE_CODE_EXECPATH", "").strip()
    if from_env and Path(from_env).exists():
        return from_env
    found = shutil.which("claude")
    if found:
        return found
    raise FileNotFoundError(
        "未找到 claude CLI：请确认已安装 Claude Code，"
        "或设置环境变量 WORKBENCH_CLAUDE_CMD 指向可执行文件"
    )


# claude headless 模式的权限策略（用户已确认：SKILL 任务全自动执行）
CLAUDE_PERMISSION_MODE = os.environ.get("WORKBENCH_PERMISSION_MODE", "bypassPermissions")

AI_PROVIDER = os.environ.get("WORKBENCH_AI_PROVIDER", "qoder").strip().lower()
if AI_PROVIDER not in {"claude", "qoder"}:
    raise RuntimeError("WORKBENCH_AI_PROVIDER 仅允许 claude 或 qoder")

QODERCN_AUTH_MODE = os.environ.get("WORKBENCH_QODERCN_AUTH", "auto").strip().lower()
if QODERCN_AUTH_MODE not in {"auto", "env", "cli"}:
    raise RuntimeError("WORKBENCH_QODERCN_AUTH 仅允许 auto、env 或 cli")
QODERCN_PAT_ENV = os.environ.get("WORKBENCH_QODERCN_PAT_ENV", "WORKBENCH_QODERCN_PAT").strip()
QODERCN_MODEL = os.environ.get("WORKBENCH_QODERCN_MODEL", "").strip()
QODERCN_CLI_PATH = os.environ.get("WORKBENCH_QODERCN_CLI", "").strip()
QODERCN_PERMISSION_MODE = os.environ.get("WORKBENCH_QODERCN_PERMISSION_MODE", "bypassPermissions").strip()
if QODERCN_PERMISSION_MODE not in {"default", "acceptEdits", "plan", "bypassPermissions", "dontAsk", "auto"}:
    raise RuntimeError("WORKBENCH_QODERCN_PERMISSION_MODE 不是受支持的权限模式")
QODERCN_MODEL_DEFAULT = "__account_default__"


def normalize_model(model: str | None) -> str | None:
    value = (model or "").strip()
    return None if value in {"", QODERCN_MODEL_DEFAULT} else value

# Web 服务绑定：仅允许回环地址，非回环配置在启动前拒绝。
HOST = os.environ.get("WORKBENCH_HOST", "127.0.0.1").strip()
if not is_loopback_host(HOST):
    raise RuntimeError("WORKBENCH_HOST 仅允许回环地址")
PORT = int(os.environ.get("WORKBENCH_PORT", "7860"))
if not 1 <= PORT <= 65535:
    raise RuntimeError("WORKBENCH_PORT 必须在 1-65535 之间")
SESSION_TOKEN = os.environ.get("WORKBENCH_TOKEN", "").strip() or create_session_token()
ALLOWED_HOSTS = {HOST.lower(), "127.0.0.1", "localhost"}
if HOST.lower() == "::1":
    ALLOWED_HOSTS.add("::1")

# 轮询间隔（秒）：任务状态 + 日志刷新
POLL_INTERVAL_SEC = 2.0

# 日志区最多回显的行数
LOG_TAIL_LINES = 200

# ---------------------------------------------------------------------------
# SKILL 快捷入口注册表（脚本子技能由 script-common 统一调度）
# ---------------------------------------------------------------------------
SKILLS: dict[str, dict[str, str]] = {
    "web-test-analysis": {
        "label": "截图分析测试点",
        "skill_md": ".claude/skills/web-test-analysis/SKILL.md",
        "desc": "基于页面截图分析 UI 结构，输出 pipeline/02-test-points/*.md",
        "param_hint": "示例：分析 bilibili 首页截图，重点关注顶部导航",
    },
    "test-case-generation": {
        "label": "测试点转用例 Excel",
        "skill_md": ".claude/skills/test-case-generation/SKILL.md",
        "desc": "基于 pipeline/02-test-points/*.md 生成 pipeline/03-test-cases/*.xlsx",
        "param_hint": "示例：基于 pipeline/02-test-points/homepage_20261010_v4.md 生成，接口维度排除",
    },
    "script-func": {
        "label": "FUNC 用例 → 自动化脚本",
        "skill_md": ".claude/skills/script-func/SKILL.md",
        "desc": "基于 pipeline/03-test-cases/*.xlsx 的 FUNC 用例生成 pipeline/04-test-scripts/test_*.py",
        "param_hint": "示例：基于 pipeline/03-test-cases/homepage_20261102_v4.xlsx，用例编号 HOME_FUNC_001",
    },
    "script-ui": {
        "label": "UI 用例 → 自动化脚本",
        "skill_md": ".claude/skills/script-ui/SKILL.md",
        "desc": "基于 pipeline/03-test-cases/*.xlsx 的 UI 用例生成 pipeline/04-test-scripts/test_*.py",
        "param_hint": "示例：基于 pipeline/03-test-cases/homepage_20261102_v4.xlsx，用例编号 HOME_UI_001",
    },
    "py-browser-lite": {
        "label": "轻量浏览器脚本",
        "skill_md": ".claude/skills/py-browser-lite/SKILL.md",
        "desc": "单文件浏览器自动化脚本，输出到 tools/",
        "param_hint": "示例：抓取 bilibili 热门榜标题，保存截图到 debug/screenshots/",
    },
}


# ---------------------------------------------------------------------------
# Prompt 模板
# ---------------------------------------------------------------------------
def _tail(provider: str = AI_PROVIDER) -> str:
    permission = QODERCN_PERMISSION_MODE if provider == "qoder" else CLAUDE_PERMISSION_MODE
    return (
        f"\n\n当前以 {permission} 权限运行，工作目录即项目根，"
        "工具调用遵循该权限模式，产物必须落在项目约定目录。"
        "\n完成后，在回复末尾单独一行用【产物】前缀列出本次新生成的文件路径。"
    )


def build_skill_prompt(skill_key: str, task_desc: str, provider: str = AI_PROVIDER) -> str:
    """SKILL 快捷调用：脚本子技能先经 script-common 调度，再读取类型技能。"""
    info = SKILLS[skill_key]
    common = ""
    if skill_key in {"script-func", "script-ui", "script-perf"}:
        common = (
            "请先读取 .claude/skills/script-common/SKILL.md，按共有判据完成输入预检、"
            "路由和流程；再读取下列类型子技能，子技能不得绕过共有真源。\n\n"
        )
    return (
        common
        + f"请读取 {info['skill_md']} 并严格按其中规范执行本次任务。\n\n"
        f"任务：{task_desc or info['desc']}" + _tail(provider)
    )


def _page_from_note(note: str, page: str | None = None) -> str | None:
    """显式 page 优先；否则从补充说明解析 page=标识 / 页面：标识。"""
    if page and page.strip():
        return page.strip()
    match = re.search(r"(?:\bpage\b|页面(?:标识|ID|id)?)\s*[:=：]\s*([a-z][a-z0-9_]*)", note, re.IGNORECASE)
    return match.group(1) if match else None


def build_analysis_prompt(screenshot: str, note: str = "", provider: str = AI_PROVIDER) -> str:
    """测试点分析：web-test-analysis SKILL，显式指定本次分析的截图（单张）。"""
    from .standard import StandardError, load_standard_page_for_screenshot

    page = ""
    try:
        standard = load_standard_page_for_screenshot(screenshot, root=PROJECT_ROOT)
        page = f"（页面标识：{standard['page']}）"
    except StandardError:
        pass
    return (
        "请读取 .claude/skills/web-test-analysis/SKILL.md 并严格按其中规范执行测试点分析。\n\n"
        f"本次分析的截图（绝对路径）：{Path(screenshot).resolve()}{page}\n\n"
        f"补充说明：{note.strip() or '无'}\n\n"
        "先读取 pipeline/standard.json，按 pages[*].released_at 选择最新标准版并比对相同页面的标准测试点；"
        "补充说明含 page=... 时只比对指定页面。同页面必须沿用页面标识和既有编号，新增编号先 reserve。\n"
        "候选测试点落到 pipeline/candidates/02-test-points/，命名为 {页面标识}_{日期}_vN.md。"
        "生成并自检后必须自动执行 python -m src.pipeline_standard sync-test-points，"
        "--page 传页面标识，--file 传候选文件，--version 传 vN，--source 传本次截图；"
        "该命令原子更新标准测试点和 standard.json，无需人工发布确认。新页面先同步测试点，用例和脚本后续自动补齐。"
        "同步失败时保留候选并明确报告，不得声称已更新。" + _tail(provider)
    )


def build_cases_prompt(note: str = "", provider: str = AI_PROVIDER, page: str | None = None,
                       standard_file: str | None = None) -> str:
    """用例生成：读取所选标准版，候选生成后自动同步。"""
    standard = (
        load_standard_asset(standard_file, "test_points", root=PROJECT_ROOT)
        if standard_file else load_standard_page(_page_from_note(note, page), root=PROJECT_ROOT, required=("test_points",))
    )
    return (
        "请读取 .claude/skills/test-case-generation/SKILL.md 并严格按其中规范执行测试用例生成。\n\n"
        f"标准版页面标识：{standard['page']}（{standard['name']}）\n"
        f"输入的标准版测试点文档（绝对路径，只读）：{standard['test_points']}\n\n"
        f"补充说明：{note.strip() or '无'}\n\n"
        "只读取上述标准版测试点；候选用例落到 pipeline/candidates/03-test-cases/，"
        "命名为 {页面标识}_{日期}_vN.xlsx（N 选择同页面未占用版本），新增编号先 reserve。"
        "生成并自检后必须自动执行 python -m src.pipeline_standard sync-test-cases，"
        "--page 传页面标识，--file 传候选 Excel，--version 传 vN；"
        "该命令原子更新标准用例、已自动化状态和 standard.json，无需人工发布确认。"
        "同步失败时保留候选并明确报告，不得声称已更新。" + _tail(provider)
    )


def build_script_prompt(case_ids: str, limit: int = 0, provider: str = AI_PROVIDER, page: str | None = None,
                        standard_file: str | None = None) -> str:
    """脚本生成：默认读取最新标准版，统一经 script-common 路由到 FUNC/UI/PERF 子技能。

    case_ids 为逗号分隔编号或 ALL（全量模式）；limit 为可选数量上限（0 = 不限）。
    入选、跳过与回填规则以 script-common 为准，工作台不另造口径。
    """
    standard = (
        load_standard_asset(standard_file, "test_cases", root=PROJECT_ROOT)
        if standard_file else load_standard_page(page, root=PROJECT_ROOT)
    )
    ids_line = "ALL（全量模式：按 script-common 规则选取候选）" if case_ids.strip().upper() == "ALL" else case_ids.strip()
    prompt = (
        "请执行自动化脚本生成：\n"
        "1. 先读取 .claude/skills/script-common/SKILL.md，严格按共有判据完成预检、路由与流程；\n"
        "2. 再按用例编号前缀读取对应子技能：FUNC → script-func，UI → script-ui，PERF → script-perf；\n"
        "3. 子技能只补充类型专有动作，不得绕过 script-common 的命名、POM、试跑、回填与维护评估真源。\n\n"
        f"标准版页面标识：{standard['page']}（{standard['name']}）\n"
        f"测试用例 Excel（标准版绝对路径，只读）：{standard['test_cases']}\n"
        "脚本输出目录：pipeline/04-test-scripts/.candidates/。\n"
        f"本次要实现的用例编号：{ids_line}\n"
    )
    if limit and limit > 0:
        prompt += f"数量上限：本次最多生成 {limit} 个脚本；具体入选与跳过规则以 script-common 为准。\n"
    prompt += (
        "\n严格遵循选择器现场核验、POM 更新和最多 3 轮 draft 试跑修正；"
        "所有生成期试运行必须带 --draft，报告只落 debug/scripts/，不得产出 pipeline/05-results/reports/ 正式归档。\n"
        "试跑与自检后必须执行分类差异记录与维护评估：问题写入 "
        ".agents/skills/script-common/references/script-generation-findings.md，"
        "按通用规则/B 站知识/上游预期/无需回流分类；AI 只提出维护候选，不自动修改 SKILL，"
        "噪音白名单和性能基线必须等待用户确认。\n"
        "只读取上述标准版用例；脚本 docstring 必须引用 pipeline/03-test-cases/{页面标识}.xlsx。"
        "每个脚本 draft 通过后，立即用 python -m src.pipeline_standard sync-scripts 自动同步："
        "--page 传页面标识，--script-dir 传 pipeline/04-test-scripts/.candidates/，"
        "--case 传对应用例编号（多个通过脚本可重复 --case）。"
        "该命令原子更新标准脚本、标准 Excel 的已自动化状态和 standard.json，无需人工发布确认；"
        "同步成功后删除本次已同步的候选脚本。draft 未通过的脚本不得同步。"
        "同步失败时保留候选并明确报告，不得声称已更新。" + _tail(provider)
    )
    return prompt
