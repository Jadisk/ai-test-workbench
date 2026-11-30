# 工作台迭代报告（第二十二轮 · 单实例窗口与本地聊天历史 · 2026-11-30 · v2.8）

> 本轮目标：重复双击只激活已有原生窗口；聊天视图增加本地历史、恢复、删除和新对话；历史只保存在工作台项目内，不读取或同步 Qoder Desktop 私有会话。

## 本轮改了什么

1. `launcher.py` 增加 Windows 命名互斥量、窗口查找与激活：第二个 launcher 只恢复并激活已有窗口，不创建第二个原生窗口；通过 `EnumWindows` 同时匹配标题与 `WindowsForms10.Window.*` 类名，排除 WebView2 的同标题 `TabProxyWindow`，使用非阻塞恢复消息避免跨进程 `ShowWindow` 卡住，窗口租约与后台服务常驻解耦，窗口创建失败不会永久占住互斥量。
2. 新增 `chat_history.py`，使用 SQLite 保存会话与完整消息；消息唯一键保证普通聊天和 SKILL 任务重复写入幂等，删除会话级联删除消息。
3. 聊天历史数据库固定落 `workbench/data/chat_history.sqlite3`，位于项目内而非 frozen 包目录，避免重新打包替换 dist 时丢失。
4. 聊天视图顶部新增历史对话下拉、新对话和删除按钮；恢复历史同时恢复供应商、模型与 Agent 会话 ID，流式聊天或 SKILL 运行期间禁止切换、删除和新建。
5. 普通聊天与 SKILL 任务均持久化用户/助手消息；任务结束后刷新历史列表。修复 Timer 回调返回 10 项但只声明 9 项输出、导致尾部历史刷新被 Gradio 静默忽略的问题。
6. PyInstaller 隐藏导入补充 `workbench.chat_history`，并新增启动器、存储、聊天事件与真实浏览器回归。

## 验证结论

- 工作台非浏览器回归：97 passed、9 deselected；聊天、历史、启动器与 Qoder 专项回归 36 passed；根仓库完整非浏览器回归 410 passed、4 skipped、9 deselected。
- 源码真实浏览器验收通过：发送落历史、恢复供应商/模型、新对话、删除，以及 1120×640 / 933×533 两档窄屏无横向溢出、发送按钮均在视口内，`page_errors=[]`。
- 源码与正式 frozen 包单实例窗口验收通过：最小化后重复启动，第二个进程退出码为 0，原主窗口句柄不变、主窗口数量保持 1 且最小化解除；证据为 `debug/scratch/workbench/single-window-frozen-v2.8.json`。
- 正式 frozen 包本地历史链路验收通过：历史恢复、新对话、删除与 1120×640 布局均通过，`page_errors=[]`；证据为 `debug/screenshots/workbench/chat-history-frozen-v2.8.png` 与 `debug/scratch/workbench/chat-history-frozen-v2.8.json`。
- PyInstaller 6.22.3 `--clean` 正式构建通过，产物位于 `workbench/dist/测试工作台/`，exe SHA-256 为 `f2a1f70b1f51d4cf2b95ee58a2884c126166cbf4dfaccd2ae5f892216dbf3279`；旧包备份为 `debug/scratch/backups/测试工作台-v2.8-before-tabproxy-fix.exe`。
- 工作台浏览器回归：8 passed、1 failed；唯一失败为既有变异任务协作停止项出现 `cleanup_unknown`，本轮未改动其保守清理判定。
- 未发起真实计费对话；浏览器发送使用 fake stream，只验证本地历史链路。

---

# 工作台迭代报告（第二十一轮 · 生成后自动同步标准版 · 2026-11-30 · v2.7）

> 本轮目标：测试点、用例、脚本生成完成后自动更新对应标准资产和 `pipeline/standard.json`，取消人工发布确认；新页面按阶段逐步补齐。

## 本轮改了什么

1. 测试点分析提示词改为生成候选后自动执行 `sync-test-points`，并携带页面标识、版本和来源截图。
2. 用例生成提示词改为生成候选后自动执行 `sync-test-cases`；读取标准测试点时可接受只有测试点的新页面。
3. 脚本生成提示词改为仅对 draft 通过的脚本执行 `sync-scripts`，自动回写“已自动化”状态；未通过脚本不进入标准版。
4. 标准版读取器按所需阶段选择最新页面：用例生成可选仅含测试点的页面，脚本生成选择含标准用例的最新页面。
5. 三个生成视图文案同步改为“生成后自动同步”，不再提示人工发布。

## 验证结论

- 标准版同步工具与工作台契约：27 passed；覆盖新页面分阶段补齐、编号预留、缺失阶段、脚本隔离、路径边界和自动同步提示词。
- 完整非浏览器回归：465 passed、4 skipped、8 deselected。
- 真实浏览器生成流验收通过：三个入口均保留标准版只读读取，提示词分别携带 `sync-test-points`、`sync-test-cases`、`sync-scripts`，且明确无需人工发布确认。
- 本轮未修改工作台布局，未重新打包 frozen exe。

---

# 工作台迭代报告（第二十轮 · Credits 与模型归因 · 2026-11-30 · v2.6）

> 本轮目标：修复 Credits 刷新始终为空，确认“跟随账号默认”的真实传参，并补上每轮对话的模型计费归因日志；不发起真实计费对话，不读取 Desktop 私有会话数据。

## 本轮改了什么

1. 模型目录与 Credits 改为同一个 SDK 会话：CLI 登录预检后只连接一次，依次调用 `get_available_models()` 与 `get_usage_info()`，不再为额度额外冷启动第二个 Agent。
2. 目录会话显式设置 `setting_sources=[]`，不加载 user/project/local 文件系统设置；不提交 prompt，`model=None`，因此刷新本身不产生模型对话。
3. SDK 连接预算调整为 30 秒、目录总预算 45 秒，覆盖实测 8–19 秒冷启动；额度 RPC 仍单独限制 5 秒，失败时保留已取得的模型目录。
4. Credits 展示区分主额度、赠送额度与总额度百分比，并显示主额度自身用量，避免把 `totalUsagePercentage` 误读为主额度百分比；不再把目录查询会话的 0 Credits 当作用户对话消耗。
5. 普通聊天 assistant 轮次日志新增 `total_credits` 与 `model_usage`，后续可据日志确认某轮 1.8 Credits 实际归属模型；已经发生的历史对话无法仅凭旧日志补回模型归因。

## 验证结论

- “跟随账号默认”确认生效：`__account_default__` 经 `normalize_model()` 转为 `None`，SDK 启动参数不携带 `--model`，最终路由由账号默认策略决定。
- SDK 连接慢的耗时在完整 Agent CLI 冷启动与 `initialize` 握手，而不在额度 RPC；分段实测总连接 8.235 秒时握手约 3.922 秒，另一轮总连接 18.72 秒，额度查询约 0.52 秒。
- Qoder 适配层回归：27 passed；覆盖单 SDK 会话、无 prompt、`model=None`、`setting_sources=[]`、额度失败保留模型、Credits 展示及聊天计费日志。
- 工作台非浏览器回归：89 passed、3 deselected；`compileall` 与相关文件 `git diff --check` 通过。
- 真实登录态源码实测：`fetch_catalog()` 约 13.45 秒返回 14 个模型及账号额度，额度 RPC 成功，未提交对话 prompt。
- PyInstaller 6.22.3 正式打包通过；旧正式包备份到 `debug/scratch/workbench/dist-backup-v2.5-20261130/`。
- frozen 浏览器验收通过：点击刷新约 23.19 秒显示“主额度剩余 146.0000 credits（已用 52.0%）｜赠送额度剩余 500.0000 credits｜总额度已用 19.0%”，模型下拉共 15 项（跟随账号默认 + 14 个模型），包含 `Qwen4-Max`，`page_errors=[]`；证据为 `debug/screenshots/workbench/qoder-credits-frozen-v2.6.png`。
- 验收后已停止临时纯服务，并按正常窗口模式重新启动正式 exe；7860 返回 200。
- 本轮未发起真实计费对话；历史 1.8 Credits 的模型归因仍不可回溯，新增日志从后续对话开始生效。

---

# 工作台迭代报告（第十九轮 · 标准版读取 · 2026-11-30 · v2.5）

> 本轮目标：生成类视图只读取流水线标准版，移除测试点、用例和脚本来源文件选择器；仅保留测试点分析的截图单选与预览，不做工作台 UI 视觉优化。

## 本轮改了什么

1. 新增仅依赖标准库的 `standard.py`，按 `pipeline/standard.json` 的 `released_at` 解析最新标准版，也支持按页面标识或唯一名称读取；frozen 模式不导入根仓库 `src`。
2. 测试点分析保留截图单选、截图预览和补充说明，右侧改为最新标准版测试点只读预览；候选测试点仍输出到 `pipeline/candidates/02-test-points/`。
3. 用例生成移除测试点文件下拉，直接读取最新或补充说明中 `page=...` 指定的标准版测试点，候选 Excel 输出到 `pipeline/candidates/03-test-cases/`。
4. 脚本生成移除用例与来源 Excel 文件下拉，直接解析最新标准版 Excel；候选脚本统一输出到 `pipeline/04-test-scripts/.candidates/`，已生成编号继续隐藏，并排除所有页面已退役用例。
5. 分析、用例和脚本提示词均明确只读标准资产、不得改写标准文件或 `standard.json`；脚本路由补齐 FUNC/UI/PERF。

## 验证结论

- 标准版读取与生成提示词契约：11 passed；覆盖最新页、指定页、唯一名称、缺失清单/资产、候选路径和退役编号过滤。
- 真实浏览器生成流验收通过：截图单选与预览保留，三个旧文件选择器缺席，标准版只读预览可见，分析/用例/脚本提示词均携带正确标准资产路径；`page_errors=[]`。
- 四档视口回归通过：九视图无页面级溢出，评审模块与运行文件列表保持面板内滚动。
- 完整源码回归：449 passed、4 skipped、5 deselected（独立浏览器验收文件单独执行）；真实站点 HOME_FUNC_004/005 按现状修正预期后通过。
- 源码模式 `compileall` 通过；本轮未重新打包 frozen exe，未宣称 frozen 验收。

---

# 工作台迭代报告（第十八轮 · 版本更正与正式包替换 · 2026-11-30 · v2.3.1）

> 本轮目标：按同日补丁规则更正总评版本记录，并将包含既有 v2.3 改动的当前工作台重新打包替换正式 exe；不修改应用代码，不夹带工作区其他未提交文档改动。

## 本轮改了什么

1. 将第十六轮总评版本由 `v2.2` 更正为 `v2.1.1`；已有提交历史不改写。
2. 当前正式包基于已有 `v2.3` 代码，本次版本更正与正式包替换记为 `v2.3.1`，不降级已有功能。
3. 结束正式 exe 进程后重新打包并替换 `workbench/dist/测试工作台/`，保留项目数据、根仓库和工作台既有未提交改动。

## 验证结论

- PyInstaller 正式构建通过，产物为 `workbench/dist/测试工作台/`（约 551 MB）；正式 exe SHA-256 为 `ec239d9986266c62d6427079c482932cd702282c4fa175cf4d7defdcaeb10909`。
- 旧正式包已整体备份到 `debug/scratch/workbench/dist-backup-v2.3-20261130/`，旧 exe SHA-256 为 `03de2cc58056f7c96f5cd0e80412d0ff7afcc4fe0680c4885a70babb08a0bd0d`。
- 正式 frozen 包在 7860 隔离启动并通过浏览器验收：九视图侧边栏完整，空预览被 `invalid_paths` 拒绝且生成按钮保持禁用，有效预览展示 `knowledge_checks`/`rv_rules` 并启用生成按钮；1400×800 无页面级溢出、`page_errors=[]`。证据为 `debug/scratch/workbench/formal-v2.3.1-review.png` 与 `formal-v2.3.1-smoke.json`。
- 验收后已停止临时纯服务，并按正常窗口模式重新启动正式 exe（PID 24364）；7860 返回 200，启动日志记录“正在打开应用窗口…”且窗口成功加载页面资源。
- 本轮相关总评回归：103 passed、3 deselected；未启动真实生成或登记，未调用计费接口。

---

# 工作台迭代报告（第十八轮 · Qoder 模型目录超时 · 2026-11-30 · v2.4.1）

> 本轮目标：只修复 Qoder 模型目录刷新超时；不扩展聊天、生成或评审业务，不读取 Desktop 私有会话数据。

## 本轮改了什么

1. 模型目录刷新先通过 `qoderclicn status -o json` 做 5 秒登录预检；CLI 未登录时立即显示 `qoderclicn login` 指引，不再启动完整 SDK 会话并等待 45 秒。
2. 模型列表改走官方轻量命令 `qoderclicn --list-models --output-format json`，兼容 CLI 实际返回的逐行文本与 JSON 两种格式，不再携带当前选中模型，也不为读取目录启动完整 Agent。
3. Credits 改为可选独立请求，5 秒内未返回即降级为 `—`，不阻塞已成功取得的模型目录；PAT 模式会把自定义 PAT 环境变量映射给独立 CLI 子进程。
4. 补充分阶段命令耗时与退出码日志，错误输出继续脱敏；Connected 客户端断连超时不再重复关闭 transport。

## 验证结论

- Qoder 适配层回归：23 passed；覆盖未登录快速失败、文本/JSON 模型目录解析、Credits 超时降级、当前模型不进入目录命令、PAT 环境映射及既有取消清理。
- 工作台相关非浏览器回归：83 passed、3 deselected；`compileall` 通过。
- 源码环境实测：修复前 `fetch_catalog()` 在 45 秒后超时，分阶段实测完整 SDK 连接超过 75 秒仍未完成；修复后未登录刷新约 4.75 秒返回明确错误。
- 真实浏览器点击“刷新”：约 5.16 秒显示未登录指引，`page_errors=[]`；证据为 `debug/screenshots/workbench/qoder-catalog-not-logged-in.png`。
- 用户完成 CLI 登录后，`status` 返回 `logged_in: true`；真实 `fetch_catalog()` 约 13.97 秒返回 14 个模型且无错误，Credits 在独立 5 秒预算内未返回并按设计降级。
- 登录后真实浏览器刷新并展开模型下拉，约 22.17 秒可见 `Qwen4-Max` 等 14 个模型选项，Credits 显示“暂无额度数据”，`page_errors=[]`；证据为 `debug/screenshots/workbench/qoder-catalog-logged-in.png`。
- PyInstaller 6.22.3 重新打包成功；frozen 纯服务在 7862 端口冷启动后点击“刷新”，约 5.50 秒显示同一未登录指引，`page_errors=[]`；证据为 `debug/screenshots/workbench/qoder-catalog-frozen-not-logged-in.png`。构建仍有已知 Gradio 隐藏导入与 `NO_PROXY` 方括号条目警告，运行时由 `env_compat.normalize_no_proxy()` 处理。
- 文本目录解析修正已重新打包为 v2.4.1；登录后的 frozen 包在 7862 冷启动，点击刷新并展开模型下拉约 26.81 秒，显示“跟随账号默认”及 14 个模型共 15 个选项，包含 `Qwen4-Max`，`page_errors=[]`；证据为 `debug/screenshots/workbench/qoder-catalog-frozen-v241.png`。验收后临时服务已停止。
- 真实登录后的模型目录已验收；Credits 当前仅验证“超时不阻塞目录”，未获取到真实额度；计费对话未验收，不以 mock 结果替代。

---

# 工作台迭代报告（第十七轮 · 停止竞态与固定布局 · 2026-11-30 · v2.3）

> 本轮目标：修复 Qoder/Claude/pytest 停止竞态与 Windows 子进程弹窗，收敛聊天和运行控件，并让九视图在固定工作台壳内独立滚动；不读取 Desktop 私有会话，不新增窗口或独立历史侧栏。

## 本轮改了什么

1. Qoder 注入 Windows 无窗口 transport，版本探测与 CLI 主进程统一使用 `CREATE_NO_WINDOW`；版本探测终止与回收有界，连接、停止和模型目录超时共用清理 deadline，已连接客户端不重复关闭 transport，早期连接失败仍清理认证临时文件。
2. `JobManager` 区分 `running`、`cancel_requested` 与 `stopped`：agent/pytest 在执行器启动前收到停止时直接落 `stopped`，不发起模型调用或 pytest；真实子进程出现后立即协作终止，无句柄时等待 worker 确认；Claude/Qoder 子进程仍存活或断开清理超时置 `cleanup_unknown`，保持 `running`、保留句柄与互斥锁并允许 Stop 重试，确认退出后由单一所有者释放锁，不伪报停止成功。
3. Claude 流对象创建后、`Popen` 前增加停止检查，关闭该窗口内的取消竞态；Stop 文案统一显示“已登记停止请求，正在等待执行器响应”或真实终态。
4. 顶部供应商/模型改为紧凑下拉，刷新错误内联展示；移除“完善 SKILL”，隐藏“生成上下文到 Qoder”整行，文档预览独立保留，不再有额外弹窗或跨视图事件链。
5. 工作台改为固定视口外壳，九视图懒挂载并各自承担滚动；分析、运行文件列表、日志、报告、变异证据与回流评审预览均限制在面板内部，长文件名换行，窄屏评审双列改为上下布局。
6. 运行页顺序调整为全量运行、优先级、有头模式、文件列表、运行/停止；移除浏览器选择器，pytest 固定使用 Edge；全量运行会禁用文件选择，Stop 可用性随真实任务状态轮询。

## 验证结论

- 工作台最终非浏览器回归：35 passed、3 deselected；覆盖停止启动前竞态、Claude 不启动 `Popen`、清理未知不伪报停止与重试收敛、agent 锁单所有者释放、Qoder 无窗口 transport、早期连接清理、版本探测有界 kill/reap、断开超时不重复关闭及共享清理预算。
- 回流评审浏览器专项：3 passed；覆盖本地附件、空预览，以及 1400×800、1120×640、933×533、632×570 四档视口九视图无页面级溢出、评审模块和运行文件列表内部滚动。
- 变异浏览器回归在独立 pytest 进程中通过固定入口、服务持久化、下拉启动/停止与证据图；并行打包负载下出现 `cleanup_unknown` 的协作停止项，在无负载复测中通过，未放宽保守清理判定。
- `compileall` 与根仓库、工作台 `git diff --check` 通过。常见警告为 Gradio 5.50 弃用警告和 `.pytest_cache` 权限警告。
- 最终 PyInstaller 构建通过，bundled `qoderclicn.exe --version` 返回 `1.1.79`；frozen 纯服务在 7862 冷启动，上下文为 `qoder` / `auto`。1400×800 与 632×570 两档九视图均无页面级溢出，评审双模块内部滚动、隐藏控件缺席与 `page_errors=[]` 通过；证据为 `debug/scratch/workbench/round17-frozen-review.png` 和 `round17-frozen-smoke.json`。
- frozen 真实 Gradio 下拉启动/停止/证据图专项：1 passed；终态 `stopped` / `cancelled`，`cleanup_unknown` 未设置，restore、close 与 proof SHA-256 展示通过，页面无脚本错误；证据为 `debug/screenshots/workbench/frozen-round17/mutation-dropdown.{png,json}`；页面“退出服务”点击后 30 秒内端口仍未关闭，本次临时服务进程已由验收方终止并确认 7862 关闭，未宣称优雅退出通过。
- 真实 Qoder 登录、模型目录、Credits、计费对话及真实百炼生成/登记未验收；mock 回归不作为生产验收结论。

---

# 工作台迭代报告（第十六轮 · 总评横向评审 · 2026-11-30 · v2.1.1）

> 本轮目标：把总评改为跨文件、跨环节质量门禁，独立维护业务知识，并按 manifest 批次登记多锚点 RV 事项；不执行真实百炼请求。

## 本轮改了什么

1. 预览接口公开全部固定文档元数据与 RV 封闭类型；草稿列表从 `documents` 读取判据和 SKILL 版本。
2. 预览与草稿展示同步改为总评知识/RV 规则结构，不再展示旧的上游阶段判据模型。
3. 根仓库总评流程、共享写入器和固定入口配套更新：一轮输入一个 manifest 批次，正式台账固定类型、描述、来源锚点三字段，游标表示下一可用号。
4. 新增独立总评知识目录、RV 类型规则和闭环 recipe；归档、恢复活跃和历史维护仍全部由人工执行。

## 验证结论

- 总评核心、入口、服务与 API 回归：100 passed、2 deselected；精确暂存快照的非浏览器回归：98 passed、2 deselected；覆盖多锚点、批次冲突、下一可用号、缺游标停止、原子写失败和重复登记。
- 全量 `tests`：351 passed、4 skipped、7 deselected。
- 总评浏览器专项通过：空预览拒绝且不启动任务，有效预览展示 `knowledge_checks` 并启用生成按钮，`page_errors=[]`。
- 隔离 frozen 总评候选包在独立端口完成浏览器验收（版本记录已更正为 v2.1.1）：实际加载批准输入并展示 `knowledge_checks`/`rv_rules`，生成按钮启用且 `page_errors=[]`；未启动生成或登记，未覆盖或终止既有 exe。
- 同文件既有聊天附件浏览器回归连续两次失败，表现为流式回复未出现在聊天视图；与本轮总评展示改动分离，未宣称该既有回归通过。
- 真实百炼生成与登记未验收，不调用计费接口，不以 mock 结果替代生产验收。

---

# 工作台迭代报告（第十五轮 · Qoder CN SDK 接入 · 2026-11-30 · v2.1）

> 本轮目标：让工作台通过 Qoder CN Agent SDK 使用账号 Credits，同时保留 Claude CLI；仅服务当前项目工作区，不读取 Desktop 私有会话数据库，不同步历史对话。

## 本轮改了什么

1. 新增 `qoder_api.py`：将异步 SDK 流式消息桥接为工作台统一事件，支持增量正文、工具调用、工具错误、最终结果、Credits、会话续接、取消与客户端断开。
2. 顶部新增 AI 供应商、模型与 Credits 控件；普通聊天、`/` SKILL、测试点分析、用例生成和脚本生成统一使用所选供应商与模型。
3. 默认模型使用 `__account_default__` → SDK `model=None`，跟随账号默认；点击刷新通过 SDK 动态读取可用模型与额度，不硬编码模型清单。
4. 认证支持 `auto` / `env` / `cli`，只读取环境变量 PAT 或 CLI 登录态；错误与 stderr 脱敏，Qoder `cwd` 固定为当前项目根。
5. 任务记录改为供应商中立，保存 `provider`、`model`、`agent_session_id` 与 Credits 日志；保留 `claude_session_id` 兼容旧记录。聊天会话按供应商隔离，切换时清空，旧流式回复即使晚到也不能把会话 ID 交给另一供应商。
6. 依赖新增 `qodercn-agent-sdk==1.0.17`，PyInstaller 收集 SDK、`mcp` 与 bundled CLI；源码测试不发起真实计费对话。

## 验证结论

- 工作台非浏览器回归：63 passed、2 deselected；覆盖 fake SDK 流式消息、SDK 子类消息、Credits、取消、会话重置与供应商隔离、任务持久化、Host/Origin/授权及既有变异/评审能力。
- `compileall` 与 `git diff --check` 通过。
- 源码服务已完成只读 DOM 检查：头部供应商、模型、刷新按钮和九视图存在；内置 Browser 面板不可见时无法完成截图与点击验收，未宣称视觉交互已通过。
- 最终 PyInstaller 构建通过；bundled `qoderclicn.exe --version` 返回 `1.1.79`。frozen 纯服务在 7861 端口启动，`/api/context` 返回 `qoder` / `auto` / `bypassPermissions` / `account_default`；首次 30 秒冷启动等待超时，延长至 75 秒重试通过，全程未发起模型对话。
- 真实 Qoder 登录、模型目录、额度与计费对话仍未验收，继续作为独立受限项保留。

---

# 工作台迭代报告（第十四轮 · frozen UI 下拉验收 · 2026-11-30 · v2.0.1）

> 本轮目标：闭环 frozen UI 下拉启动、停止和证据图展示；不调用真实百炼，也不改变工作台应用代码。

## 本轮改了什么

1. 根测试 `tests/test_workbench_mutation_browser.py` 新增源码/frozen 共用 Gradio Dropdown 验收，可通过外部服务地址、会话令牌、证据目录和退出开关复测。
2. 下拉断言改为等待真实 option 出现后精确选择，不再把“刷新后自动预选”误当成刷新成功；初始为空时 Gradio 只补选项，不自动选值。
3. 协作停止 fixture 增加延迟 adapter 与 5 秒取消宽限，确保停止发生在运行中，并适应 Windows 清理耗时。

## 验证结论

- 源码浏览器回归：5 passed、1 deselected、81 warnings。
- frozen v2.0.1 实测：1 passed；真实 Gradio 下拉选择后启动，运行至 `adapter_started` 再停止，终态为 `stopped` / `cancelled`，`cleanup_unknown` 未设置，restore 与 close 均 passed。
- 历史下拉选择新运行后，证据图以 data URI 实际加载，caption 包含 `cancelled` 与 proof SHA-256；`page_errors=[]`。
- frozen 服务通过页面“退出服务”结束，后台进程退出码 0。证据为 `debug/screenshots/workbench/frozen-dropdown/mutation-dropdown.png` 与 `debug/screenshots/workbench/frozen-dropdown/mutation-dropdown.json`。
- 真实百炼生成与登记仍未验收，继续作为独立受限项保留。

---

# 工作台迭代报告（第十三轮 · 上下文顺序 · 2026-11-29 · v2.0.1）

> 本轮目标：将“项目上下文”调整为最后一项功能视图，并同步工作台规范与待办状态。

## 本轮改了什么

1. 侧边栏顺序调整为：聊天、测试点分析、用例生成、脚本生成、脚本运行、结果报告、变异测试、回流评审、项目上下文。
2. 视图切换索引与侧边栏顺序同步调整，项目上下文仍为独立功能视图。
3. 移除根目录与工作台局部规范中的工作台业务冻结措辞。
4. 清理工作台待办中的已完成与重复事项，补登真实百炼、frozen UI 下拉启动与停止两项受限验收。

## 验证结论

- 回流评审与视图顺序离线回归：3 passed、2 deselected。
- 浏览器专项：2 passed、3 deselected；验证九视图实际顺序、项目上下文最后一项且内容可读、无 pageerror。
- PyInstaller 6.22.3 重新打包成功；frozen v2.0.1 冷启动后侧边栏顺序与源码一致，项目上下文可见，退出码 0。证据为 `debug/scratch/workbench/v2.0.1-context-order.json` 与 `debug/screenshots/workbench/v2.0.1-context-order.png`。

---

# 工作台迭代报告（第十二轮 · 变异与回流 · 2026-11-29 · v2.0）

> 本轮目标：按《工作台更新实施计划》一次性受控例外完成第一至第六阶段，新增变异测试与回流评审，补齐本机安全、任务停止和既有待办；不升级 Gradio，不实现 Qoder 官方会话集成。

## 本轮改了什么

### 安全与任务生命周期

1. 新增 `auth.py`：服务仅绑定回环，所有 HTTP/WebSocket 请求统一校验 Host、Origin 和会话令牌；根页面引导种入 HttpOnly + SameSite=Strict Cookie，API 同时支持同源 Cookie 与 Bearer。
2. 未授权请求在进入 API/Gradio 业务前拒绝，不产生任务、文件或日志副作用；令牌不写入 URL、任务结果、日志、草稿或回执。
3. `jobs.py` 保存真实子进程句柄，统一协作取消、有界宽限、进程树终止和重启恢复；停止机制不完整时不得报告成功。
4. `app.py` 与 `launcher.py` 为 Uvicorn 设置 5 秒优雅停机上限，避免 Gradio SSE 长连接使“退出服务”卡住；停机前无运行时 Traceback，进程退出码为 0。
5. 修复 pytest 真实子进程停止缺口，并补充 Claude CLI/fnm/explorer 与 exe 零输出启动诊断。

### 变异测试（第八视图）

- 新增共享根 `src/mutation_core/` 与 SKILL 固定入口，工作台只通过项目 `.venv/Scripts/python.exe` 子进程执行，不接收任意 shell 命令或模块路径。
- binding 文件是唯一事实源；校验种子、脚本和 adapter 的 SHA-256、冻结状态、授权主体与单号、范围、撤销/生效/到期时间、项目根与精确目标源。
- 同一规范化项目根和证据根使用跨进程文件锁；固定入口、旧 CLI 和直接库调用在创建浏览器前互斥，锁忙不创建排队任务。
- JSON Lines 传输 progress/cancel/forced 状态；终态必须回读结果文件与 proof 哈希，恢复、关闭或清理未知时阻断有效结论。
- 新增运行列表、详情、证据图 API 和 Gradio 视图；图片限制为 PNG/JPEG/WebP、最大 5 MiB，拒绝路径穿越、符号链接/junction 逃逸、SVG/HTML 和未知 MIME。
- 证据根统一为 `mutation-testing/results/`，授权绑定放 `mutation-testing/bindings/`；首个 adapter 为 `text-baseline`，真实文字断言失败记为 killed。
- 无正式授权 binding 时生产运行保持禁用；测试 fixture 不作为生产授权提交。

### 回流评审（第九视图）

- 新增 `src/review_core/`、`src/review_inputs.py`、`src/bailian_client.py` 与 `feedback-review` 固定入口。
- 六台账只读快照校验正式标题、编号、必填字段、重复 ID 和批次结构；结构错误时明确标记统计不完整，不创建文件。
- 百炼使用固定北京地域 OpenAI 兼容端点、模型白名单、流式请求、无 tools、零温度、无自动重试；API Key 只从 `WORKBENCH_BAILIAN_API_KEY` 读取。
- 仅发送显式批准的产物、固定判据和必要上下文；硬拒 `.xls/.xlsb/.xlsm`，Excel 显式 `keep_vba=False, data_only=True`，公式无缓存值即阻断。
- 生成结构化草稿并保存输入/判据/SKILL 哈希；草稿 24 小时失效，登记前重新核对。
- 登记使用独立授权和确定性写入，只写 `optimization-ledger/review-ledger.md`；同目录临时文件原子替换、保持编码/换行、回读校验并保存不可覆盖长期回执。
- 模型不直接获得台账写权限；无新增事项只生成无写入回执，真实 API 未验收时不得以 mock 冒充发布结论。

### 聊天与既有待办

- 普通聊天与 `/` SKILL 命令均内联文本附件；新增“生成上下文到 Qoder”，输出项目根、当前视图、选中产物和脱敏任务摘要，不读取 Qoder 会话。
- UI 移除 `CLAUDE.md` 原文展示，改为项目上下文 `AGENTS.md`；frozen 项目根识别优先 `AGENTS.md`、回退 `CLAUDE.md`，再使用 `pytest.ini`，API 废弃字段保留一个发布周期。
- 失败画廊兼容历史扁平 failures 目录与当前 `reports/{时间戳}/assets/`，保留手动刷新。
- 已生成用例在默认和“显示全部”模式均不进入勾选集合，提交时再次强制过滤。
- 新增 Gradio 证据图兼容说明：Gallery 会把 API 相对 URL/data URI 误当本地文件，当前由授权回调校验字节后使用 `gr.HTML` 渲染 data URI，caption 做 HTML 转义。

## 涉及文件

| 范围 | 主要文件 |
|---|---|
| 共享核心 | `src/mutation_core/`、`src/review_core/`、`src/review_inputs.py`、`src/bailian_client.py`、`src/local_lock.py` |
| SKILL 固定入口 | `.agents/skills/mutation-run/scripts/`、`.agents/skills/mutation-inject/scripts/`、`.agents/skills/feedback-review/scripts/`、`mutation-testing/adapter-registry.json` |
| 工作台后端 | `auth.py`、`app.py`、`api.py`、`jobs.py`、`pytest_api.py`、`mutation_service.py`、`review_service.py`、`config.py`、`claude_api.py` |
| 工作台 UI | `ui/views_mutation.py`、`ui/views_review.py`、`ui/chat.py`、`ui/views_gen.py`、`ui/views_ops.py`、`ui/__init__.py` |
| 测试与发布 | 根 `tests/`、`pytest.ini`、`workbench.spec`、`AGENTS.md`、`ARCHITECTURE.md`、`UI-CHANGES.md` |

## 验证结论

- 本轮范围离线回归：`pytest tests/ --ignore=tests/test_script_func_ledger.py -q`，234 passed、2 skipped、6 deselected、19 warnings；工作台相关离线流水线回归 37 passed；变异注入与变异运行技能回归 107 passed。
- 浏览器专项：`pytest tests/ -m browser_ui --ignore=tests/test_script_func_ledger.py -q`，6 passed、236 deselected、41 warnings；覆盖变异真实子进程、协作停止、证据和回流 Gradio 空预览。
- 既有 UI 专项：1 passed；普通聊天与 `/` 命令文本附件内容均进入对应 prompt，Qoder 上下文不含令牌。
- 一次默认 `testpaths` 回归误收集两个 B 站在线搜索用例，结果 284 passed、2 failed、2 skipped、6 deselected；失败为页面内容变化，本轮未修改这些范围外文件，最终回归已收窄至 `tests/`。未运行 B 站在线全量用例，未访问生产环境注入或压测。
- 全仓无排除回归当前被范围外未跟踪文件 `src/utils/script_func_ledger.py:728` 的括号语法错误阻断；本轮未修改该文件，使用 `--ignore=tests/test_script_func_ledger.py` 验证本轮范围。
- PyInstaller 6.22.3 frozen exe 验收通过：未授权请求零副作用、binding 门禁、九视图、真实固定入口 `killed`、proof API 哈希回读、协作停止 `cancelled` 且 `cleanup_unknown=false`、无 pageerror、日志脱敏、退出码 0；证据为 `debug/scratch/workbench/v2.0-frozen-smoke.json` 与 `debug/screenshots/workbench/v2.0-frozen-smoke.png`。任务启动/停止由真实授权 HTTP API 验收，不宣称 frozen UI 下拉启动链路已脚本化验收。
- 真实百炼验收：受限/阻塞；当前缺少 `WORKBENCH_BAILIAN_API_KEY` 与 `WORKBENCH_BAILIAN_WORKSPACE_ID`，真实生成与真实登记发布项未验收。

## 遗留风险 / 下一轮注意

1. 真实百炼需补齐环境后单独验收，不以协议 mock 替代。
2. Gradio 6.x 升级、150% DPI 布局专项和 Qoder Desktop 官方会话契约为独立后续。
3. exe 零输出挂死未复现，本轮只增加阶段日志与诊断，不宣称根治。
4. 工作台仍依赖本机 `.venv`、pytest、Edge/Playwright 与对应子进程入口，不承诺独立运行时。
5. 根仓库无 remote 不阻塞本地提交；根仓库与工作台仓库均只创建本地提交，推送由用户单独触发。

---

# 工作台迭代报告（第十一轮 · 最小路径兼容 · 2026-11-26 · v1.11）

> 本轮目标：让工作台文件选择、pytest 目标、提示词和界面文案跟随项目 `pipeline/` 目录迁移；不改变业务逻辑、UI 行为或功能边界。

## 本轮改了什么

### 活跃路径映射

| 用途 | 工作台路径 |
|---|---|
| 输入截图 | `pipeline/01-screenshots/` |
| 测试点 | `pipeline/02-test-points/` |
| 测试用例 | `pipeline/03-test-cases/` |
| 测试脚本 | `pipeline/04-test-scripts/` |
| 失败截图 | 本次运行 `assets/`（正式为 `pipeline/05-results/reports/{时间戳}/assets/`，draft 为 `debug/scripts/assets/`） |
| 历史失败截图画廊 | `pipeline/05-results/screenshots/failures/` |
| 脚本截图 | `pipeline/05-results/script-output/` |
| 正式运行报告 | `pipeline/05-results/reports/` |
| 工作台临时文件 | `debug/scratch/workbench/` |
| 生成期草稿报告 | `debug/scripts/` |

### 兼容改动

1. `workbench/config.py`：目录常量切换到上述映射；SKILL 描述、示例、分析/用例/脚本提示词同步新路径。生成期 `--draft` 仍只落 `debug/scripts/`，正式报告不得在生成期写入；维护台账指向技能参考目录。
2. `workbench/ui/views_ops.py`：全量 pytest 目标改为 `pipeline/04-test-scripts/`；运行、报告、失败截图区块的路径文案同步更新；运行结果文件不再宣称包含 SKILL 试运行产物。
3. `workbench/ui/views_gen.py`、`ui/chat.py`、`ui/common.py`、`pytest_api.py`、`jobs.py`：文件选择提示、@ 引用示例、脚本输出说明、目录注释、默认 pytest 标题与结果落盘文案同步新路径。
4. `pipeline/04-test-scripts/test_workbench_config.py`：新增目录常量与生成提示词路径断言，并保留 draft、SKILL 路由和维护评估契约。
5. `workbench/ARCHITECTURE.md`：新增活跃产物路径表，验证脚本与调试截图示例同步到 `debug/scratch/workbench/`、`debug/screenshots/`。

### 明确未改

- API URL key（`test-points`、`test-cases`、`tests`、`results`、`failures`）保持不变，仅其指向目录随常量迁移。
- 未改失败截图画廊的扫描/展示逻辑；已知画廊目录与报告 `assets/` 产物不一致问题继续暂缓。
- 未改 `CLAUDE.md` 相关代码；其缺失只影响工作台项目上下文展示/状态，继续暂缓。
- 未改业务规则、任务互斥、报告解析、截图采集或 UI 交互。

## 涉及文件

| 文件 | 改动 |
|---|---|
| `workbench/config.py` | 目录常量、SKILL 描述与生成提示词路径 |
| `workbench/ui/views_ops.py` | 全量 pytest 目标与运行/报告界面文案 |
| `workbench/ui/views_gen.py`、`ui/chat.py`、`ui/common.py`、`pytest_api.py`、`jobs.py` | 旧路径文案与注释 |
| `pipeline/04-test-scripts/test_workbench_config.py` | 路径与提示词契约断言 |
| `workbench/AGENTS.md`、`ARCHITECTURE.md`、`UI-CHANGES.md` | 局部规范、活跃路径与本轮报告 |
| `workbench-TODO.md` | 旧提示词冲突标记已解决，登记两项暂缓事项并修正资料路径 |

## 验证结论

- `.venv/Scripts/python.exe -m py_compile`：7 个改动 Python 文件通过。
- 工作台配置与环境兼容回归：9 项通过；本地 draft 全链路回归：39 项通过；变异注入回归：64 项通过。
- 全量 collect-only：52 项收集成功，报告产物变化 0；draft 报告 `draft=true`、39 条用例结果齐全，调试脚本未被清单清理误删。
- 正式环境冒烟：2 项通过，时间戳报告与详情页齐全；历史失败运行验证到页级 console.log 与本次运行 `assets/` 截图。
- 本地浏览器逐页核验截图、测试点、用例、脚本、历史报告与项目上下文，均从迁移后的 `pipeline/` 目录读取；截图见 `debug/screenshots/workbench/migration-context-smoke.png`。
- 未运行 B 站在线全量用例。PyInstaller 6.22.3 重新打包成功；保留宿主代理环境以纯服务模式启动 frozen exe，HTTP 200，逐页核验截图分析、用例生成、脚本生成、脚本运行、结果报告与项目上下文，迁移后的 `pipeline/` 路径均已生效，当前页面 console 错误 0；截图见 `debug/screenshots/workbench/migration-exe-smoke.png`、`debug/screenshots/workbench/migration-exe-context-smoke.png`。

## 遗留风险 / 下一轮注意

1. `CLAUDE.md` 已不在项目根；工作台仍保留原项目上下文引用，需单独评估切换规则真源展示，不能混入目录兼容。
2. 失败截图画廊读取扁平 failures 目录，而正式报告截图位于各次运行的 `assets/`；修复涉及产物消费逻辑，需独立迭代。

---

## 历史概要

- **第十轮（v1.10.2，2026-11-26）**：脚本生成统一经 `script-common` 调度，修正生成期 `--draft`/`debug/` 产物口径，增加维护评估；新增 `env_compat.py`，在导入 Gradio 前规范化 `NO_PROXY` 中的 IPv6 方括号，保留宿主代理环境修复 frozen exe 启动。
- **第九轮（v1.9，2026-11-20）**：聊天粘贴文本以 `paste.txt` 附件缩略显示、发送时内容内联；用例生成预览改为弹性占满右列；launcher access 日志降为 WARNING；Gradio 6.x 升级未实施。
- **第八轮（v1.8，2026-11-19）**：prompt 改走 stdin 规避 `claude.cmd` 多行截断；聊天首帧即时反馈；消除用例生成页三层滚动；150% DPI 双滚动条由用户确认暂缓。

## 历史遗留汇总（各轮中仍有效的项；坑均在 ARCHITECTURE.md）

- **Gradio 6.x 与文字直接进输入框**：当前维持不升级，粘贴文本以 `paste.txt` 附件缩略显示、发送时内容内联。升级需核对 breaking changes、重校准依赖旧 DOM 的自定义 CSS，并回归 9 视图三档视口，必须作为独立迭代评估。
- **150% 缩放档双滚动条（用户确认暂缓）**：exe 窗口在 150% DPI 下逻辑视口缩小，页面级固定开销可能撑开 Row，与局部滚动并存。根治需整页 flex 重构，牵连 9 视图；缓解备查未验证：窗口最大化、launcher 按 DPI 反算尺寸。
- fnm 环境：双击 exe 的 PATH 来自 explorer 快照，装/换 node 版本管理器后旧常驻实例可能解析不到 claude CLI——fatal 已进聊天流可感知；彻底解决需 launcher 重试解析或直连 `.cmd` shim。
- `--chat-reserved: 160px` 与 textarea 限高公式 420px 按 100% 缩放字体渲染校准，改字号/页头需同步。
- Dropdown 自动预选后刷新列表，选中项与预览可能短暂不一致（影响小）。
- @ 联想候选 TTL 30 秒（`common.py` 的 `_SUGGEST_TTL_SEC`）。
- 用例生成左列下方留白（左列内容仅 4 个组件）——确认过的方案，若想填充可加说明块。
- 预览对非标准用例 Excel（无 4 个关键表头）回退显示全部 12 列 → 容器内横滚兜底。
- 视图懒挂载后 Gradio 渲染 sticky 表头 + 数据两个 table（th 重复两组）——验证选择器按表头文本去重。
- 多窗口模型：第一个 exe 进程持有服务，后续双击均为复用窗口；复用窗口点“退出服务”停不掉后台服务——彻底退出要在主窗口操作（用户确认不改）。
- exe 模式 data 落盘在 `dist/测试工作台/_internal/workbench/data/`（与开发模式不同），查历史任务先确认模式。
- exe 零输出挂死（第六轮）：根因未闭环转观测闭环（坑 13）；2026-11-19 exe 实测未复现。
