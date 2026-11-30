# workbench 架构地图

> 给 AI 迭代用的稳定地图：文件职责、改动类型→最小读取集、事件绑定模板、Gradio DOM 坑。**只写不变的事实**，每轮 UI 改了什么看 `UI-CHANGES.md`，后端改了什么看 `BACKEND-CHANGES.md`（最新报告在顶部，历史概要/遗留在底部）。
>
> **坑清单维护规则**：不设定期巡检——坑的过期靠每轮实操自然暴露（如坑 4 即迭代中撞出后改写）。实操中发现条目与现实不符**立即改写**（标注「实测修正」+ 日期），坑被修复消除后删除或并入修复说明；「已证伪的假设」保留记录（避免后人重走排查弯路）；新坑按域归类（DOM/行为/frozen/观测）。

## 启动链路

```
launcher.py（exe/窗口入口，pywebview，窗口尺寸在 _open_window）
  ├─ Windows 命名互斥量 + EnumWindows：重复启动只激活已有窗口，不创建第二个窗口
  └─ app.py（FastAPI + Gradio 挂载于 /；纯服务模式入口 python -m workbench.app）
       ├─ standard.py（标准资产显式选择、清单解析、目录与链接边界校验；frozen 模式不导入根仓库 src）
       ├─ config.py（PROJECT_ROOT 锚定项目根、SKILL 注册表、prompt 构造、路径常量）
       ├─ auth.py（回环监听、Host/Origin 校验、Cookie/Bearer 会话授权）
       ├─ chat_history.py（SQLite 本地会话与消息存储，按会话级联删除）
       ├─ jobs.py（JobManager：agent/pytest/变异/评审任务互斥、停止升级、日志与原子持久化）
       ├─ mutation_service.py / review_service.py（固定入口子进程、状态协议、证据回读）
       ├─ qoder_api.py / claude_api.py / pytest_api.py（Qoder CN SDK / Claude CLI / pytest 执行适配）
       └─ ui/__init__.py build_ui()（组装全部 UI）
```

## 窗口与本地聊天历史

- `launcher.py` 的窗口租约只覆盖原生窗口打开期间；重复启动通过 Windows 命名互斥量发现已有实例，并用 `EnumWindows` 同时匹配窗口标题与 `WindowsForms10.Window.*` 类名，跳过 WebView2 的同标题代理窗口，再以 `ShowWindowAsync(SW_RESTORE)` / `WM_SYSCOMMAND(SC_RESTORE)` / `SetForegroundWindow` 激活主窗口。窗口关闭后租约释放，服务是否常驻由 `WORKBENCH_KEEP_ALIVE` 控制，与防重复窗口解耦。
- `chat_history.py` 使用标准库 `sqlite3`，数据库为 `config.FILE_CHAT_HISTORY`（默认 `workbench/data/chat_history.sqlite3`）。`conversations` 保存供应商、Agent 会话、标题和模型；`messages` 以 `(conversation_id, turn_id, seq)` 唯一约束保证任务结果重复写入幂等，删除会话通过外键级联删除消息。
- 聊天历史仅属于工作台本地，不读取 Qoder Desktop 私有会话数据库或协议，也不向 Desktop 同步。恢复历史同时恢复供应商、模型与 Agent 会话 ID；流式聊天或 SKILL 任务运行期间禁止切换、删除历史或新建对话。

## AI 供应商适配

- `config.AI_PROVIDER` 仅允许 `qoder` / `claude`；聊天、`/` SKILL 和三个生成视图共用顶部供应商与模型状态。任务记录保存 `provider`、`model`、`agent_session_id`，旧 `claude_session_id` 仅作兼容镜像。
- Qoder 使用 `qodercn-agent-sdk`，`cwd` 固定为 `config.PROJECT_ROOT`；模型值为 `__account_default__` 时传 `model=None`，由账号默认模型处理，不从 Desktop 私有数据库读取当前选择或历史会话。
- Windows 下 Qoder SDK 版本探测与 CLI 主进程通过注入的 `SubprocessCLITransport` 子类使用 `CREATE_NO_WINDOW`；该子类依赖 SDK 内部 transport，升级 SDK 时须复核。版本探测终止与回收有界；停止与模型目录超时均有界取消，断开与 fallback 清理共用 deadline，已连接客户端不重复关闭 transport，早期连接失败仍清理认证临时文件。Claude/Qoder 子进程仍存活或清理超时时记录 `cleanup_unknown`，保持 `running`、保留执行器句柄与 agent 互斥锁，允许 Stop 重试；只有确认执行器已退出才复位并释放，且锁由工作线程或 Stop 单所有者释放，避免双重释放。
- Qoder 认证按 `auto` / `env` / `cli` 配置解析，只使用环境变量 PAT 或 CLI 登录态；令牌不进入任务元数据、日志、URL 或 UI。错误与 stderr 在输出前脱敏。
- `QoderStream` 每个轮次在守护线程内运行 `asyncio`，通过队列输出统一事件；`model_usage` 与 `total_credits` 随普通聊天 assistant 轮次写入聊天日志，供模型归因核查。聊天状态行不展示每轮 Credits，Credits 控件仍显示账号额度并使用整数格式；键位提交由前端处理，后端不新增聊天提交 API。停止会取消 SDK 任务并断开客户端；已请求停止但尚未连接的轮次不得再发起模型调用。
- 模型目录与额度通过 `fetch_catalog()` 读取；该操作不提交对话 prompt。CLI 认证模式先用 `status -o json` 做有界登录预检，再由同一个 SDK 会话调用 `get_available_models()` 与 `get_usage_info()`；目录会话显式使用 `setting_sources=[]` 隔离文件系统设置，连接预算覆盖 CLI 冷启动，额度 RPC 单独短超时且失败不抹掉已获取模型。frozen 包必须同时收集 `qodercn_agent_sdk`、其依赖 `mcp` 和 bundled `qoderclicn.exe`，源码模式通过不能替代 frozen 运行验证。

## SKILL 路由与产物口径

- 脚本生成提示词必须先读 `.claude/skills/script-common/SKILL.md`，再由 `script-common` 按 FUNC/UI/PERF 前缀调度子技能；工作台注册表只是快捷入口，不是动态技能发现器。
- 生成期试运行统一 `--draft`，报告只落项目根 `debug/scripts/`；`pipeline/05-results/reports/{时间戳}/` 是下游正式执行产物，提示词不得要求脚本生成环节写入。
- 脚本生成结束后必须执行分类差异记录与维护评估，台账为 `.agents/skills/script-common/references/script-generation-findings.md`；工作台只提示与记录任务，不自动修改 SKILL。

## 活跃产物路径

- 输入截图：`pipeline/01-screenshots/`；测试点：`pipeline/02-test-points/`；用例：`pipeline/03-test-cases/`；测试脚本：`pipeline/04-test-scripts/`。
- 失败截图：本次运行目录的 `assets/`（正式为 `pipeline/05-results/reports/{时间戳}/assets/`，draft 为 `debug/scripts/assets/`）；脚本截图：`pipeline/05-results/script-output/`；正式运行报告：`pipeline/05-results/reports/`。`pipeline/05-results/screenshots/failures/` 仅为历史扁平截图画廊数据源。
- 变异证据：`mutation-testing/results/`；绑定：`mutation-testing/bindings/`；评审草稿：`debug/scratch/workbench/review-drafts/`；评审登记：`optimization-ledger/review-ledger.md`；不可变回执：`workbench/data/review-receipts/`。
- 生成期草稿仍落 `debug/scripts/`，调试截图落 `debug/screenshots/`；工作台临时文件落 `debug/scratch/workbench/`。

## 受控入口与信任边界

- 共享 mutation/review core 位于根仓库 `src/`，保持浏览器无关；工作台服务只做输入校验、任务编排和终态回读，Playwright 仅存在于项目 `.venv` 的固定入口子进程。
- 变异固定入口为 `.agents/skills/mutation-run/scripts/workbench_entry.py`，评审固定入口为 `.agents/skills/feedback-review/scripts/workbench_entry.py`。stdout 只接受严格 JSON Lines 协议，stderr 脱敏；重复/非法终态立即停止接收。
- 变异终态回读运行摘要和 proof 哈希；评审生成回读不可变草稿，登记回读不可变回执与台账解析结果。子进程退出或回读不一致不得映射为成功。
- 授权绑定包含 `valid_from` / `expires_at`，当前时间严格大于 `expires_at` 即为过期；撤销、未生效、超范围、哈希变化均禁用。
- 评审输入硬拒绝 `.xls/.xlsb/.xlsm`，Excel 使用 `keep_vba=False, data_only=True`；公式无缓存值即阻断。路径不得逃逸项目根或经过符号链接/Windows 联接。
- 回流评审只发送批准输入、独立总评知识、RV 类型规则和必要上下文；24 小时草稿不可覆盖，登记是独立授权动作。恢复不使用自动删除，按记录 ID、写前哈希和授权顺序人工执行。

## UI 文件地图

| 文件 | 职责 | 入口 |
|---|---|---|
| ui/__init__.py | **全部 CSS**（`_CSS`）、可滚动侧栏、9 视图懒挂载 + `visible` 切换、`demo.load` 键盘桥接 | `build_ui()` |
| ui/chat.py | 聊天视图：chatbot/消息框/实时联想/SKILL 精简渲染/本地历史恢复与删除/新对话；Enter / Ctrl+Enter 为前端键位，无上下文按钮，每轮 Credits 不进状态行 | `build_chat_panel(timer, active_job, active_view, provider_state, model_state, session_state, provider_control=None, model_control=None)` → `(panel, refs dict)`，refs 含 chatbot/status/msg；session_state 由 build_ui 持有，按 provider 隔离并在供应商切换时重置 |
| ui/views_gen.py | 测试点分析 / 用例生成 / 脚本生成；三个页面均显式选择标准文件 | `build_analysis_view` / `build_cases_view` / `build_scripts_view` |
| ui/views_ops.py | 脚本运行 / 结果报告 / 项目上下文 | `build_runner_view` / `build_reports_view` / `build_context_view` |
| ui/views_mutation.py | 变异绑定门禁、运行/停止、历史与证据图 | `build_mutation_view(timer)` |
| ui/views_review.py | 六台账快照、批准输入预览、草稿生成与独立登记 | `build_review_view(timer)` |
| ui/common.py | 公共设施：任务区、文件列表、读取预览、@ 联想 | `build_task_area` / `bind_task_area` / `list_choices` / `read_text` / `preview_xlsx` |

任务区模式：`area = build_task_area()`（返回 dict：job_id/status_md/progress_md/result_md/stop_btn），`bind_task_area(timer, area)` 接 Timer 轮询；启动回调返回 `(job_id, 状态文案)`。

## 改动类型 → 最小读取集

| 改动类型 | 必读 | 通常牵连 |
|---|---|---|
| 视图内布局 / 组件 / 文案 | 对应 views_*.py | ui/__init__.py（新增 CSS 类时） |
| 聊天页行为 | ui/chat.py | ui/__init__.py（CSS）、common.py（联想） |
| 跨视图联动 | ui/__init__.py + 源视图 + chat.py 的 refs | — |
| 上下文页配置展示 | views_ops.py | config.py + 被展示的源文件（如 src/corebrowser.py） |
| 任务行为 / 后端 | jobs.py / qoder_api.py / claude_api.py / pytest_api.py / mutation_service.py / review_service.py | 视图侧仅 on_start 的返回结构 |
| 窗口 / 启动 / 打包 | launcher.py | app.py、workbench.spec |

## 事件绑定模板（复用，别发明新形）

```python
# 视图内：选择/点击 → 更新（show_progress="hidden" 避免转圈遮罩）
comp.change(fn, inputs=[...], outputs=[...], show_progress="hidden")

# 跨视图联动（切视图成功后再灌内容，.success 链解耦）：
btn.click(_make_switch(idx), outputs=[*view_groups, *sidebar_buttons]).success(fn, inputs=..., outputs=...)

# 跨视图引用组件：通过 build_chat_panel 的 refs dict（含 msg），不要 import 别的视图内部组件
```

## Gradio 5.50 DOM / 行为坑（写 playwright 验证前必读）

1. **Dropdown 标题不是 `<label>` 元素**——按 label 定位下拉不可行；每个视图可见的 `.secondary-wrap` 唯一，直接点它。
2. Dropdown 的 input **没有 `type` attribute**，`input[type=text]` 选择器永远匹配 0 个。
3. **Dropdown 加载时自动预选第一项**：点击当前选中项不触发 change（不发 queue/join）；验证切换必须点非 selected 项。连带要求：依赖 change 回填的组件（如文件预览）初始 value 须对齐预选的第一项，否则打开页即空白。**初始 choices 为空时，后续 `gr.update(choices=...)` 只补选项，不自动预选**；脚本不要断言 input 必有值，应展开后等待目标 option 可见，再输入精确关键字并按 Enter 选择。
4. **隐藏视图懒渲染**（实测修正，旧结论「7 视图 DOM 常驻」已过时）：初始只渲染可见视图（聊天），其余 8 视图的 DOM **不存在**；侧边栏点击触发 `visible=True` 事件后才挂载（约 1~2 秒），挂载后常驻。playwright 验证必须**先点侧边栏按钮、再 `wait_for_selector`**，对隐藏视图做 attached 等待永远超时。
5. **gr.Code 内容渲染在 CodeMirror**（`.cm-content`），不是 `pre code`；各组件标题/内容元素不一致（label/pre/textarea/cm-content 混用），断言按「叶子 block 的 innerText 匹配 + 内部多种内容元素兜底」最稳（叶子 block = 不含嵌套 `.block`）。
6. Accordion 折叠时内容 DOM 在但 offsetParent 为 null——验证前先展开。
7. **Group 真实 DOM 是 `.gr-group > .styler > 子组件`**：flex 布局必须作用于 `.styler`，作用于 `.gr-group` 不影响组件。
8. 组件的 height/overflow/flex-grow 是**内联样式**——CSS 覆盖不要硬对抗（`!important`），利用它（如 height 在 flex item 上恰作 flex-basis）。
9. **overflow 容器裁剪绝对定位弹层**：视图容器不要加 overflow 限高，否则 Dropdown 选项面板物理不可见（弹出来但看不到，表现为"下拉没反应"）。聊天视图可例外（页内只有内联组件无弹层）。
10. Python 侧 `from src.xxx import ...`（项目根的 src 包）在 exe frozen 下必炸（src 不在打包依赖，且顶层 import playwright）——读取项目文件配置用 `ast.parse` 静态解析，见 views_ops.py `_extract_browser_config`。
11. **gr.DataFrame 自带行号列**（约占 40px 宽，挤占业务列空间）；列宽过窄时表头中文会**竖排**（每字一行，窄列加 `min-width: 56px` 下限防竖排）；**无 `height` 参数**（固定高度用 CSS）；`max_height` 是滚动上限、内容不足时组件变矮；`column_widths` 总宽超过容器时会被**等比缩放回容器宽、不产生横向滚动**；传二维列表时**首行被当数据行，列名须拆到 `headers` 参数**（否则表头显示列序号 1..N）。默认 `table-layout: auto` 按内容量分配列宽（去掉强制宽度后即生效）。
12. 组件 `max-height` 类 CSS 是上限，**内容短时组件变矮**——需要"恒定高度占位"（如预览框、空列表占位）用 `height` / `min-height`（见 `.preview-tall` / `.cases-placeholder`）。
13. **windowed exe 下 claude 子进程可能零输出挂死**（2026-11-13 实证：claude.exe 活着、stdout/stderr 零字节、任务永远 running 面板「等待事件流」）。已证伪的假设——终端 / pythonw / `SetStdHandle(NULL)` 三种模拟均正常（claude 对无数据 stdin 有 3 秒兜底继续），cwd/认证/网络也正常。**复现时的观测入口**：①任务日志尾部的「claude stderr（尾部）」（`jobs._run_claude` finally 落盘）②launcher 启动自检的 claude CLI 路径行。`ClaudeStream` 已用 `stdin=subprocess.DEVNULL` 兜底句柄继承（非确认修复，无害实践）。手动停止的终态是 `stopped`（中性「已停止」），收尾线程见到 stopped 不覆盖为 error。
    - **exe 双击无反应的判别**（2026-11-17 蓝屏后遗症实证，已修复；与工作台代码无关）：卡死点为 `build_ui()` → gradio → `asyncio.new_event_loop()`（Proactor）→ `socketpair` accept 永不返回，损伤在 TCP/IP 内核栈层。判别命令：`python -c "import socket; socket.socketpair(); print('OK')"`——卡死即系统网络栈问题，勿再排查代码。修复阶梯：`netsh int tcp reset` + `netsh int ipv4 reset` → Windows「网络重置」→ `sfc /scannow` + `DISM /RestoreHealth`。
14. **聊天弹性布局的两个 flex/DOM 坑**（2026-11-19 修复输入框顶掉按钮时实证）：
    - **styler 的 flex item 是带 container 组件的外层 `.form` 包装，不是 `.block`**（补充坑 7）：给 `.block`（如 `.multimodal-textbox`）设 flex-shrink 无效；form 被压缩时其内容 block 按自然高度溢出 form 画到容器外（overflow visible），按钮反被顶开。输入框不收缩应写 `.chat-view .form { flex-shrink: 0 }`。
    - **Textbox/MultimodalTextarea 的 autoresize 持续改写 textarea 内联 `height`**（封顶 `max_lines` 行，12 行 ~255px），内容多时会把组件底部发送/贴文件按钮顶出视口（小窗口/DPI 缩放更易触发）。CSS `max-height` 与内联 `height` 独立生效（实际渲染高取 min，无需 !important）可封顶；超限后 textarea 自身滚动（action 恒设 `overflowY: scroll`）。当前方案 `max-height: min(220px, calc(100vh - 420px))`（420 = 预留 160 + chatbot 下限 160 + status ~20 + 输入框外壳 ~58 + 缓冲）+ `.chat-view .form { flex-shrink: 0 }`（让位全由 chatbot 吸收）。实测 1400×800 / 1120×640（125% DPI）/ 933×533（150% DPI）三档视口灌满输入框，按钮均在视口内。
15. **claude 子进程绝不能把 prompt 放 argv**（2026-11-19 实证修复，v1.8）：`resolve_claude_exe()` 解析到的可能是 npm shim `claude.cmd`——Popen 经 cmd.exe 执行 .cmd 时**多行 prompt 在首个换行处截断，且其后的所有 argv（`--output-format stream-json`、`--permission-mode bypassPermissions`）一并丢失**。后果链：claude 降级纯文本输出（stdout 非 JSON 行被 ClaudeStream 归为 stderr、无 result → 任务 error）+ 默认权限模式（Bash 审批挂死）+ 模型只收到半截消息。**修复：prompt 走 stdin**（`claude -p --output-format ...` 不带 prompt 参数，Popen 后写 stdin 并关闭，见 claude_api.py）。验证暗号法：多行 prompt 第 3 行放暗号让模型复述。另：双击 exe 的 PATH 来自 explorer 快照，fnm/node 装好后旧常驻实例可能解析不到 CLI（21:10 实例 FileNotFoundError、21:33 重启后恢复）——fatal 事件现已进聊天流可感知。
16. **Gradio 自定义 CSS 里 @media 基本不可用**（2026-11-19 v1.8 实证）：Gradio 会把 `css=` 字符串处理成两份注入——裸选择器原样 + `.gradio-container.gradio-container-X .contain <sel>` 前缀副本。后果：①`@media` 内的裸规则被丢弃、只留前缀副本；②前缀副本里的 `:root` 永不匹配（html 不可能是 .contain 后代）。→ 小视口自适应不要用 @media 改 `:root` 变量（写了不生效且无报错）；如确需媒体查询，作用对象必须是普通类选择器并实测验证生效。
17. **flex column 容器包裹 Gradio 组件的三个连环坑**（2026-11-19 用例生成页弹性布局实证，排查耗时数小时）：
    - **`.column` 默认 `flex-wrap: wrap`**：子组件自然高超过容器高时**横向「换列」**——预览框被推到容器右边界之外（left=列右界），视觉整框空白且极易误判为 CodeMirror 渲染问题。必须 `flex-wrap: nowrap` 让 flex-shrink 正常压缩。同时 Row 是 `equal_height=False`（align-items: flex-start）时列不拉伸，子项 `height:100%` 才能锚定行高。
    - **Gradio `.block` 自带 `margin: 0 auto`**：在 flex 容器交叉轴上 auto margin 吸收全部空间把子项推到另一侧（block 流布局下无效所以平时不暴露）——flex 化的容器内显式 `margin-left/right: 0`。
    - **CodeMirror 不可强约束高度**：给 `.codemirror-wrapper/.cm-editor/.cm-scroller` 设 `height:100%` 链后，懒挂载（display:none→显示）时其虚拟视口测量失准——行在 DOM（gutter/文本齐全、颜色正常）却整框空白。正确做法：**外框（`.block` 层）flex 分配高度 + overflow-y:auto 作唯一滚动宿主，CodeMirror 保持自然高全渲染**。排查此类「空白」先 dump 子元素 `getBoundingClientRect()` 确认位置是否在容器外，再怀疑渲染。
18. **MultimodalTextbox 粘贴大段文本会变成 `paste.txt` 附件**（2026-11-20 v1.9 实证，Gradio issue #10630，5.50 仍复现）：`file_types` 白名单必须含 `"text"`，否则粘贴大段文本后**发送时报**「Invalid file type: text/plain」（报错在后端 `preprocess` 校验，不在粘贴瞬间——消息根本发不出去）。上游修复在 Gradio 6.x，本轮（v1.9）因升级影响面评估按旧策略绕行（file_types 放宽 + 文本内联）；**用户已改定策略（见 UI-CHANGES 引导语④）：今后上游问题优先评估直接升级，可升级则升并同步 requirements**——若做 Gradio 6.x 升级迭代，本坑的绕行实现可移除（粘贴文本将直接进输入框）。注意：**报错文案在 Python 侧**（grep 前端构建产物找不到），定位组件类报错先分清前端 toast / 后端 Error 再 grep 对应层。
19. **宿主 `NO_PROXY` 含 `[::1]` 会让 frozen exe 在导入 Gradio 时崩溃**（2026-11-26 v1.10.2 实证）：httpx 构造环境代理规则时把方括号 IPv6 条目误解析为端口，报 `httpx.InvalidURL: Invalid port: ':1]'`。`app.py` 必须在导入 `gradio` 前调用 `env_compat.normalize_no_proxy()`，仅去掉 `NO_PROXY` / `no_proxy` 条目的外层方括号，不改其它代理变量；回归见 `pipeline/04-test-scripts/test_workbench_env_compat.py`。验证 exe 时保留宿主代理环境直接启动，不能用清空代理的“干净环境”掩盖该问题。
20. **frozen 工作台不能假定可导入根仓库 Playwright**（2026-11-29 v2.0 实证）：变异/评审固定入口必须由项目 `.venv/Scripts/python.exe` 启动，`cwd` 为项目根；exe 内的服务只调用浏览器无关 core。验收必须同时验证 frozen 冷启动和真实固定入口子进程，不能只用源码模式或 fake entry 代替。
21. **Gradio Gallery 不能直接渲染 API 相对 URL 或 data URI**（2026-11-29 v2.0 实证）：两者都会被误当成本地文件并转成 `/gradio_api/file=D:/...`。需要展示经后端鉴权、MIME 与哈希校验的图片时，由授权回调读取字节并用 `gr.HTML` 渲染 data URI；caption 必须 `html.escape`，不要用 Gallery 绕开证据读取边界。
22. **frozen 评审入口依赖 `openai` SDK**（2026-11-29 v2.0 实证）：`src/bailian_client.py` 由固定入口动态加载，frozen 包必须收集 `openai`；只在源码环境测试无法发现漏打包，打包后需验证评审服务可加载。
23. **Gradio SSE 长连接会阻止 Uvicorn 默认停机**（2026-11-29 v2.0 实证）：仅设置 `should_exit` 会停在 `Waiting for connections to close`。`app.py` 与 `launcher.py` 均须设置 `timeout_graceful_shutdown=5`，宽限后允许取消 SSE 任务并以退出码 0 结束；停机后的宽限取消日志与停机前运行时 Traceback 应区分验收。
24. **Gradio 隐藏组件与 flex 子表单的尺寸约束**（2026-11-30 v2.3 实证）：`visible=False` 的 Row 及其子组件不会进入当前 DOM，不能用 Playwright 的隐藏元素计数证明按钮仍在页面上；应分别用构建结构测试与可见性测试。flex column 内的组件外层 `.form` 默认 `flex: 0 0 auto`，会按内容撑宽，单设 `min-width: 0` 不足；模块直接子项与表单需 `width: 100%; min-width: 0; box-sizing: border-box`。窄屏双列空间不足时用普通类选择器的 `@media` 将行改为纵向并让两列各自 `overflow-y: auto`；本轮已实测普通类媒体查询生效（与坑 16 的 `:root` 变量限制不矛盾）。
25. **Gradio 回调返回值数量必须与 `outputs` 声明严格一致**（2026-11-30 v2.8 实证）：Timer 回调比 `outputs` 多返回一项时，Gradio 只发 `UserWarning` 并静默忽略尾部输出，不抛异常。若尾部是历史下拉刷新，任务状态会正常结束但列表不更新；构建结构测试应同时断言回调返回长度与事件 `outputs` 长度，浏览器验收再验证终态后的控件刷新。
26. **跨进程激活 WebView2 窗口必须排除同标题代理窗口**（2026-11-30 v2.8 实证）：`FindWindowW` / `FindWindowExW` 按标题可能只枚举到大量 `Windows.Internal.Shell.TabProxyWindow`，它们尺寸仅 136×38，激活后真实主窗口仍保持最小化。应使用 `EnumWindows` 枚举顶层窗口，同时匹配标题与 pywebview 主窗口的 `WindowsForms10.Window.*` 类名，并校验可见性。恢复动作使用 `ShowWindowAsync(SW_RESTORE)` 加 `PostMessageW(WM_SYSCOMMAND, SC_RESTORE)`，避免同步 `ShowWindow` 跨进程卡住，并验证原窗口句柄不变、主窗口数量不增加、第二个进程退出、最小化状态解除。
27. **Gradio 5.50 多行 Textbox 的 Enter 与 Shift+Enter 行为相反于常见编辑框**（2026-11-30 v2.9 确认）：多行 Textbox 中 Shift+Enter 会提交，普通 Enter 不提交。工作台聊天 Enter / Ctrl+Enter 键位由 `ui/__init__.py` 的 `demo.load` 键盘桥接在前端处理；浏览器验收须同时检查两种按键及其 `preventDefault` 效果，不能只验证 Python submit 回调。
28. **`demo.load` 中的 JavaScript 必须在 Blocks 上下文内执行**（2026-11-30 v2.9 确认）：为 Blocks 注册 `load` 事件并传入 JS 时，JS 函数必须定义在该 Blocks 上下文内；在 Blocks 外定义的普通 JavaScript 函数不会随 load 调用执行，表现为键盘桥接静默失效。回归应断言实际按键行为，而不只断言函数或事件已注册。

## 验证惯例

- playwright headless msedge，viewport 对齐当前窗口默认尺寸（launcher.py `_open_window`）。
- 服务在验证脚本内以 **7861 端口**线程启动（避免与运行中的 7860 实例冲突）；`config.PORT = 7861` 必须在 `import workbench.app` 之前。
- 临时验证脚本放 `debug/scratch/workbench/`，成功后删除（**不保留上轮整脚本**——断言绑定当轮改动必过期；样板骨架在下方，每轮复制 + 写当轮断言）。
- frozen exe 若在导入 Gradio 时报 `httpx.InvalidURL: Invalid port: ':1]'`，检查 `app.py` 是否在导入 Gradio 前执行 `normalize_no_proxy()`（坑 19）；验证时保持宿主代理环境不变。
- 改动完成后更新 `UI-CHANGES.md` 与 `BACKEND-CHANGES.md`：按职责保留当前版本详报，更早轮次压缩为历史简报；稳定事实与通用坑回流本文。

### 标准验证骨架（每轮复制此样板，只写当轮断言）

```python
# debug/scratch/workbench/verify_roundN.py —— 成功后删除
import sys, threading, time, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
import uvicorn
import workbench.config as config
config.PORT = 7861                      # 必须在 import workbench.app 之前
from workbench.app import app
server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=7861, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(50):                     # 等端口就绪
    time.sleep(0.2)
    try: urllib.request.urlopen("http://127.0.0.1:7861/", timeout=1); break
    except Exception: pass

from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_page(viewport={"width": 1400, "height": 800})
    page.goto("http://127.0.0.1:7861/", wait_until="domcontentloaded")
    page.wait_for_selector(".sidebar button", timeout=20000)
    # 坑 4：隐藏视图初始 DOM 不存在，必须先点击切视图、再等元素挂载
    page.locator(".sidebar button", has_text="脚本生成").click()
    page.wait_for_selector("<当轮目标元素>", timeout=20000)
    # ……当轮断言（fail-fast：前序断言失败则跳过依赖它的后续断言）……
    page.screenshot(path="debug/screenshots/roundN.png")
    browser.close()
```

- 断言几何前先确认元素可见（视图已切换）；DataFrame 类断言注意 sticky 表头 + 数据两个 table（坑 11，th 按文本去重）。
- **诊断定序**（UI 行为与坑清单矛盾时）：第 1 轮脚本就「截图 + dump DOM」合并诊断 → 第 2 轮 `git stash` 对照实验（排除自己改坏 vs 环境行为）→ 再深挖环境。不要先改等待策略盲试。
