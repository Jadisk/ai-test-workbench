# v2.9

> 本轮目标：三个生成页显式选择标准文件，调整聊天键位与状态展示，收敛输入区控件，并保持九视图整体布局与既有 Credits 起点。
>
> **v2.10 注**：本轮无 UI 改动；prompt 瘦身为纯后端文案与常量变更，界面行为不变，详见 `BACKEND-CHANGES.md`。

## 本轮改了什么

1. 测试点分析、用例生成、脚本生成三个页面均增加标准文件选择器；读取目标以用户显式选择为准。
2. 聊天 Enter / Ctrl+Enter 键位由前端处理，属于交互调整，不新增后端提交 API。
3. 聊天移除上下文按钮，每轮 Credits 不再显示在状态行；Credits 日志与模型用量日志仍保留。
4. Credits 起点不变，仅扩展显示宽度并右对齐；格式统一为整数。
5. 侧栏可滚动，九视图布局保持既有结构；侧栏滚动不改变视图切换与懒挂载行为。

## 涉及文件

- 后端：`standard.py`、`config.py`（详见 `BACKEND-CHANGES.md`）。
- 前端：`ui/views_gen.py`、`ui/chat.py`、`ui/__init__.py` 及相关事件绑定。

## 验证结论

- 源码完整非浏览器回归：473 passed、4 skipped、9 deselected。
- 源码真实浏览器回归通过：Enter 发送并清空输入、Ctrl+Enter 换行、第二轮恢复会话、历史恢复/新建/删除、Credits 右边界与文字右对齐、三个生成页标准文件选择、九视图导航，以及 1120×640 / 933×533 两档窄屏无横向溢出且发送按钮在视口内；`page_errors=[]`。证据：`debug/screenshots/workbench-v2.9-views.png`。
- 聊天浏览器回归使用 fake stream，只验证本地交互与历史链路，未发起真实计费对话。
- PyInstaller 6.22.3 正式构建通过，产物位于 `workbench/dist/测试工作台/`，exe SHA-256 为 `72c2c181572d80bc296b1c4168a5052bb507f9ba587556b0f600ff38f79f568e`；旧包备份为 `debug/scratch/backups/测试工作台-v2.8.1-before-v2.9.exe`。
- 正式 frozen exe 验收通过：Ctrl+Enter 换行、Credits 右对齐、三个生成页标准文件选择、九视图导航与 1120×640 窄屏无横向溢出，`page_errors=[]`；证据为 `debug/scratch/workbench/workbench-v2.9-frozen.json` 与 `debug/screenshots/workbench/workbench-v2.9-frozen.png`。frozen 验收未发送计费消息。

---

## 历史概要

- **v2.8**：重复启动只激活已有原生窗口；新增 SQLite 本地聊天历史、恢复、删除和新对话，并完成源码与 frozen 包验收。
- **v2.7**：三个生成页在产物通过后自动同步标准资产，取消人工发布确认，新页面按阶段逐步补齐。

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
- 真实 Qoder 计费对话、真实百炼生成与真实登记发布不得以 mock 结果替代，仍需在具备授权与环境时独立验收。
- 工作台仍依赖本机 `.venv`、pytest、Edge/Playwright 与对应子进程入口，不承诺独立运行时。
- 根仓库与工作台仓库默认只创建本地提交，推送由用户单独触发。
