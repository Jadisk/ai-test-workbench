# 工作台局部规范

本目录是独立 Git 仓库，负责 FastAPI + Gradio 工作台。根目录全局规则见 [../AGENTS.md](../AGENTS.md)；本文件只补充工作台专属约束，不重复全局规则。

## 适用范围与项目上下文

- 当前项目不保留 `CLAUDE.md`；工作台项目上下文展示 `AGENTS.md`，frozen 项目根优先 `AGENTS.md`、回退 `CLAUDE.md`，API 废弃字段至少保留一个发布周期。

## 启动

```bash
python -m workbench.app
python workbench\launcher.py
workbench\dist\测试工作台\测试工作台.exe
```

窗口模式已有实例时复用，不重复启动；窗口关闭后服务默认常驻。设 `WORKBENCH_WINDOW=0` 可强制纯服务模式。

## 改动前必读

- 修改代码前先读 `ARCHITECTURE.md`，按其中 UI 文件地图、改动类型 → 最小读取集、事件绑定模板和 Gradio DOM 坑清单操作，避免全量扫描。
- 开始前读 `UI-CHANGES.md` 与 `BACKEND-CHANGES.md` 顶部最新一轮报告，确认已改内容与遗留风险；当前迭代为 `v2.9`。
- UI 改动通常只需 `ui/` 下对应视图文件与 `ui/__init__.py`，无需先读后端。

## 流水线路径契约

- 输入截图：`pipeline/01-screenshots/`
- 测试点：`pipeline/02-test-points/`
- 用例：`pipeline/03-test-cases/`
- 测试脚本：`pipeline/04-test-scripts/`
- 正式报告：`pipeline/05-results/reports/`
- 脚本截图：`pipeline/05-results/script-output/`
- 失败截图：本次运行目录的 `assets/`（正式为 `pipeline/05-results/reports/{时间戳}/assets/`，draft 为 `debug/scripts/assets/`）
- 历史失败截图画廊：`pipeline/05-results/screenshots/failures/`；同时兼容当前 `pipeline/05-results/reports/{时间戳}/assets/`，由页面手动刷新。
- 变异证据：`mutation-testing/results/`；授权绑定：`mutation-testing/bindings/`。
- draft 报告：`debug/scripts/`
- 工作台临时文件：`debug/scratch/workbench/`
- pytest-benchmark 基准数据：`workbench/.benchmarks/`（由根目录 `pytest.ini` 统一配置）

脚本生成提示词必须先读 `.claude/skills/script-common/SKILL.md`，再由 `script-common` 按 FUNC/UI/PERF 前缀调度子技能；工作台注册表只是快捷入口，不是动态技能发现器。生成期试运行统一带 `--draft`，报告只落 `debug/scripts/`；正式报告由下游执行产生。维护台账位于 `.agents/skills/script-common/references/script-generation-findings.md`。

## 迭代与交付

1. 分别更新 `UI-CHANGES.md` 与 `BACKEND-CHANGES.md`：仅保留当前版本详报，更早轮次压缩为历史简报；仍有效的遗留并入文末汇总，其余删除。
2. 变更报告的一级标题仅写版本号（如 `# v2.9`），不加轮次、主题或日期；跨文件改动按 UI / 后端职责分别记录，不混写到另一份报告。
3. 迭代中发现新的 Gradio DOM、组件行为、frozen/exe 等通用坑时，同步沉淀到 `ARCHITECTURE.md` 坑清单；已确认的稳定事实进入 `ARCHITECTURE.md`，迭代报告只保留本轮变化与验证结论。
4. 提交信息以版本号开头：`v2.0：摘要`；后续常规迭代递增 minor（`v2.1`、`v2.2`），同日补丁递增 patch（`v2.0.1`、`v2.0.2`）；本轮版本为 `v2.9`。
5. 本地提交，推送由用户单独触发。
6. 代码有改动时重新打包 exe。

遇到上游库 bug，先评估直接升级的 API 兼容、自定义 CSS/DOM 依赖和打包回归影响；可通过则升级并同步 `requirements.txt`，不优先绕过。

## 本地服务安全与受控任务

- 服务只绑定回环地址；`auth.py` 对所有 HTTP/WebSocket 请求校验 Host、Origin 和会话令牌。除根页面引导外，未授权请求不得进入 API 或 Gradio；Cookie 使用 HttpOnly + SameSite=Strict，Bearer 令牌仅从请求头读取。
- 变异与回流评审固定入口统一由项目 `.venv/Scripts/python.exe` 子进程执行；工作台不直接加载 Playwright，不执行入口提供的 shell 命令。
- 变异只接受已启用且未过期/撤销的绑定；授权范围、脚本/种子/适配器哈希、跨进程锁和终态证据回读缺一不可。安全或停止机制失效时禁止新任务，不得把未知结果报成成功。
- 回流评审先显式选择批准输入并生成 24 小时不可变草稿，再用独立授权确定性登记；仅写 `optimization-ledger/review-ledger.md`，登记回执不可覆盖，恢复人工按记录 ID、写前哈希和授权顺序执行。
- `WORKBENCH_BAILIAN_API_KEY` 只从环境变量读取，禁止写入文件、任务元数据、日志、URL 或界面；只发送明确批准输入、独立总评知识、RV 类型规则与必要上下文。

## 打包

```bash
.venv/Scripts/pyinstaller workbench/workbench.spec --noconfirm --distpath workbench/dist --workpath workbench/build
```

打包前必须结束常驻服务进程。它持有 `dist/_internal/base_library.zip` 与 `launcher.log` 句柄时，PyInstaller 清理旧 dist 会报 `PermissionError: WinError 32`。用 PowerShell 将进程列表写入 UTF-8 文件后搜「测试工作台」，不要用中文 `tasklist /FI` 过滤；确认 PID 后用 `taskkill //F //PID <pid>` 结束。

## 运行模型与依赖

- AI 供应商由 `WORKBENCH_AI_PROVIDER` 配置为 `qoder` 或 `claude`，普通聊天、SKILL 与生成任务共用互斥锁；任务记录在 `workbench/data/jobs/`，日志在 `workbench/data/logs/`，junitxml 在 `workbench/data/reports/`。
- Qoder 使用 `qodercn-agent-sdk`，认证由 `WORKBENCH_QODERCN_AUTH`（`auto`/`env`/`cli`）决定；PAT 只从环境变量读取，CLI 模式复用 CLI 登录态。凭据不得写入文件、任务元数据、日志、URL 或界面。
- Qoder 工作目录固定为当前项目根；`__account_default__` 映射为 SDK `model=None`，模型目录通过 CLI `status` 登录预检，并由单个 SDK 会话同时读取模型与 Credits；目录会话禁用文件系统设置源，不提交对话 prompt。不得读取 Desktop 私有会话数据库或协议，也不同步历史 Desktop 对话。
- Claude 继续使用 headless `claude -p --output-format stream-json`，默认权限模式为 `bypassPermissions`，可用 `WORKBENCH_PERMISSION_MODE` 覆盖；Qoder 权限模式由 `WORKBENCH_QODERCN_PERMISSION_MODE` 控制。
- 工具错误产生 `tool_error` 事件进入任务日志，用于证实或排除权限拒绝。
- exe 仍依赖项目 `.venv` 中的 pytest、Claude CLI（使用 Claude 时）和 Qoder bundled CLI；frozen 验收必须确认 SDK 自带的 `qoderclicn.exe` 可执行，不能只用源码模式代替。
