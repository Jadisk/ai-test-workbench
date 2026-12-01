# v2.10

> 本轮记录工作台后端变化；无 UI 改动（详见 `UI-CHANGES.md` 历史简报）。

## 本轮改了什么

1. `config.py` prompt 瘦身（SKILL 解耦步骤2）：`build_analysis_prompt` / `build_cases_prompt` / `build_script_prompt` 删除全部流程协议句（选版规则、候选命名、reserve/sync 命令行、draft 轮次、findings 台账路径、失败语义），只留任务参数与 SKILL 读取指引；流程协议唯一真源是 `.agents/skills/` 下 SKILL 本体，此后协议变更只改 SKILL，工作台不再跟随。
2. `_tail` 尾注增补兜底纪律：SKILL 未明确且属不可逆情形（L1 判定见 SKILL「兜底与容错」节）时停止执行、最终回复写【问题】与【已尝试方案】、不得报假成功。该尾注是工作台↔用户交互契约，保留在工作台。
3. SKILLS 注册表与各 prompt 中技能路径 `.claude/skills/` → `.agents/skills/`（真源直引，免受 junction 影响）；删除已过时的 `script-generation-findings.md` 写入指令（该文件已冻结禁止续写，现行台账去向由子技能规则承接）。
4. 协议双写风险消除路径：上游根仓库同批已建 `.agents/skills/pipeline-contract.md` 冻结项契约（C1–C6），SKILL 修改前必读。

## 验证结论

- prompt 瘦身专项：三份 prompt 协议词零残留（sync/reserve/--draft/--page 等清单扫描）；兜底尾注三份齐全；`build_analysis_prompt` 截图→页面标识反查仍正常。
- 回归：根仓库上下文全量 `tests/` 412 passed、4 skipped；工作台专项（jobs/chat/auth/chat_history/qoder_api/mutation/review_service）91 passed。
- 本轮为纯 prompt 文案与常量改动，未触及任务生命周期、互斥锁、鉴权与打包逻辑；不触发重新打包（exe 行为不变）。

## 历史简报

- **v2.9**：标准文件显式选择与路径边界校验；聊天键位前端处理；Credits 显示调整。后端：`standard.py`、`config.py`；frozen exe 构建与验收通过。
- **v2.8**：新增 SQLite 本地聊天历史存储与幂等消息写入；启动器增加 Windows 单实例窗口支持。
- **v2.7**：生成提示词接入标准资产自动同步命令，标准读取器按所需阶段选择页面。
