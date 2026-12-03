# ThreadTrace 一期端到端测试计划

> 文档编号：PLAN-04 ｜ 状态：待评审
> 关联：[01-development.md](01-development.md)（WP/里程碑门）、[02-verification.md](02-verification.md)（用例编号/证据规约）、[03-adversarial-review.md](03-adversarial-review.md)（AR 条目）
> **UI 驱动工具：Playwright**（项目负责人指定）。所有页面操作、断言、截图、录屏均以 Playwright 脚本执行；脚本存 `tests/e2e/`，证据存 `docs/verification/<用例>/`。

---

## 1. E2E-01 发布验收场景（真实链路，对应需求 §10 第 8 项）

> 需求原文：用户在 React 中启用一个一期子源并配置模型 API key 后，FastAPI 后端可采集一条真实讨论线程，交给 LangGraph 分析，最终在前端报告中展示故事及原文链接。

### 1.1 环境

| 项 | 要求 |
|---|---|
| 机器 | 开发机或干净 VM；Python 3.12+、Node 20+、Playwright（`npx playwright install chromium`） |
| 后端 | `make dev` 或等价命令启动 FastAPI（sqlite 使用**验收专用全新数据库文件**，路径记录进证据） |
| 前端 | Vite dev 或 preview 构建，Playwright `baseURL` 指向之 |
| 网络 | 可达 lore.kernel.org；可达所选 LLM provider |
| 密钥 | 验收用真实模型 key（**只用环境变量注入 `TT_MODEL_API_KEY`（必要时连同 `TT_MODEL_BASE_URL`/`TT_MODEL_NAME`），永不写入脚本/证据**；脚本内出现处一律脱敏；key 来源与命名遵循 PLAN-01 §2.6 双通道方案，参考 market_signal_hub `.env` 模式） |

### 1.2 外部依赖与前置检查

| 依赖 | 检查 | 失败处置 |
|---|---|---|
| lore.kernel.org | 执行前 curl 目标子源归档页 200 | 按 §5 阻塞规约 |
| LLM provider | 配置后调用状态接口返回 `configured:true`（联通性验证由后端"保存并验证"完成） | 按 §5 阻塞规约 |
| 时钟 | 系统时钟误差 < 60s（AR-10） | 校准后重验 |

### 1.3 验收线程选择（执行时现场选定，不预先写死）

选择标准（满足全部）：
1. 来自默认启用的子源（D-02 默认集，推荐 linux-riscv 或 bpf）；
2. 近 14 天内有活动的 **[PATCH vN x/y] 系列或 RFC**，消息数 ≥ 5；
3. 主题具有明确技术内容（非纯清理）；
4. 记录选定的 root message_id、主题、归档 URL 进证据 `thread-selection.md` —— 这是后续"本次运行"确认的对照锚。
   （若 14 天内无合格线程，扩窗至 30 天并在证据中注明；Linux 侧执行本场景为默认，LLVM 侧按 D-01。）

### 1.4 操作步骤与逐步断言

> 编号 Sn；每步含 Playwright 操作 + 断言 + 证据截图。全部状态初始：**待执行**。

| 步骤 | 操作（Playwright） | 逐步断言 | 证据 |
|---|---|---|---|
| S0 | 全新 DB 启动两端；`page.goto('/')` | 进入日报页；设置入口可见；左下角 key 状态为"未配置" | `s0-initial.png` |
| S1 | 进入 `#/settings`，填写 key（从 `TT_MODEL_KEY` 注入），保存 | "保存并验证"出现加载态 → 成功提示；key 状态变"已配置 sk-••••XXXX"且**页面与响应中无明文**（脚本扫描 DOM 与 Network 响应，AR-07 联动） | `s1-key-configured.png` + 网络日志扫描结果 |
| S2 | 同页确认目标子源开关（linux-riscv）为开；先关再开一次 | 开关状态变更；后端 `GET /sources` 与 UI 一致 | `s2-subsource.png` |
| S3 | 触发采集（UI 按钮或 `POST /collect/run`，按实现入口）；等待完成 | `fetch_run` 完成；`GET /threads?since=` 返回含非空结果；**DB 水印 fetch_run_id 记录** | `s3-collect-done.png` + run 记录导出 |
| S4 | 在 DB/导出中定位选定线程（按 message_id） | `RawMessage` 存在且 message_id 集合与归档页人工点算一致（±缺失说明）；`Thread` 归并为一条；补丁版本链正确 | `s4-thread-export.json` |
| S5 | 触发/等待 LangGraph 分析完成；`GET /stories` | 该线程产出**恰好一条** story；`analysis_run.status=success`；sections 四段非空；**provenance 中每个 message_id 都存在于 RawMessage**；`analysis_attempts` 含本次调用诊断行（request_id/tokens 非空） | `s5-story.json` + `s5-attempts.json` |
| S6 | 打开日报页 | 故事卡出现：主题与归档一致、阶段标记、双评分、缝线生命周期、趋势徽标 | `s6-daily-card.png` |
| S7 | 点击进入故事详情 | 五段结构齐全（痛点/方案/三派意见/嵌入式意义/原文线索）；术语 chip 可点开对话框；Esc 关闭对话框焦点回退（键盘流录制） | `s7-story-detail.png` + 键盘操作录屏 |
| S8 | 点击"原始线索"中链接 | 新标签打开 lore.kernel.org 归档页，**页面主题与故事主题一致**（Playwright 读取目标页标题断言） | `s8-archive-link.png` |
| S9 | 对照检查：将故事"痛点"段与归档原文人工对照 | 忠实性抽样记录（≥3 处关键表述可溯源）；记入 CQ-05 复核输入 | `s9-fidelity-notes.md` |
| S10 | 清理（§1.6）后复查 | 验收 DB 归档保留但不含 key 明文（扫描）；临时进程退出 | `s10-cleanup-scan.txt` |

### 1.5 "来自本次运行"的确认方法（防伪三链）

1. **水印链**：S3 的 fetch_run_id → RawMessage.fetch_run_id → AnalysisRun.created_at 晚于采集 → Report.generation_run_id；每环导出并在证据包 `run-chain.md` 中串联。
2. **内容链**：S1.3 记录的 root message_id 贯穿 采集记录 → Thread.message_ids → story.provenance → 页面 DOM 中的原文链接 href。Playwright 脚本逐环断言 href 包含可解析到该线程的归档路径。
3. **新鲜性**：验收前 `docs/verification/E2E-01/` 清空；全部证据时间戳集中在执行窗口内；DB 文件哈希记录在案。

### 1.6 证据留存与清理

- 留存：`docs/verification/E2E-01/` = 步骤截图/录屏、API 导出 JSON、run-chain.md、thread-selection.md、忠实性笔记、清理扫描结果。**key 明文永远不得进入该目录**（提交前自动扫描 + 人工抽查）。
- 清理：停止进程；验收 DB 移至证据目录（脱敏后）；`TT_MODEL_KEY` 仅存在于执行 shell 会话，不落盘；如验收中使用的是个人真实 key，建议执行后在 provider 侧轮换。
- 判定：S0–S10 全过 → REQ-E5 通过；任何一步失败 → 记录失败现场，REQ-E5 保持**待验证**（不允许用 RP 结果顶替真实链路）。

---

## 2. 离线回放场景（日常回归，不进外网）

**替身覆盖层次**（明确边界，审核时对照）：

```
React ──真实──► FastAPI ──真实──► pipeline/scoring/analysis
                                     │
   lore/Discourse 采集 HTTP ◄─ VCR 回放替身（fixtures/http/）   ← 替身到 HTTP 客户端边界
   LLM provider HTTP        ◄─ 录制响应替身（fixtures/llm/）    ← 替身到 LLM 客户端边界
```

即：替身**只覆盖两个出站 HTTP 边界**；归一化、去重、线程、打分、LangGraph 图逻辑、API、前端全部为真实代码。录制响应按 prompt 哈希匹配，未命中即失败（防"假绿"）。

| 场景 | 内容 | 关键断言 | 状态 |
|---|---|---|---|
| RP-01 主流程回放 | 夹具采集 → 分析 → Playwright 走完日报/故事/设置权重调整 | 同 E2E-01 S4–S8 形态；调权重后日报排序变化方向正确（REQ-E2） | 待执行 |
| RP-02 无效密钥路径 | 配置格式错误 key / provider 返回 401 的录制响应 | 保存即报明确错误；分析失败分类为 `auth_config`（§2.6 错误分类表）且**不重试**；**错误消息与日志无 key 明文**（AR-07）；待分析卡片出现且含"去配置"引导；`.env` 默认与 UI 配置的优先级合并行为符合 §2.6 | 待执行 |
| RP-03 失败→更新→重试 | 先用无效 key 让 L1 线程分析失败 → 更新有效（替身）key → 点"重试分析" | 重试中加载态可见；成功后卡片转正常故事；**story 仅一条、RawMessage/Thread 无新增重复行**（前后 DB 行数对比）；AR-06 联动 | 待执行 |
| RP-04 重复采集幂等 | 同一夹具连续采集 3 次 + 跨列表副本夹具 L5 | RawMessage 行数不变；source_refs 合并正确；无重复故事/报告条目 | 待执行 |
| RP-05 乱序与缺封 | L6 夹具 | 生命周期顺序按版本+日期而非到达序；`incomplete_series` 标记；UI 缝线不乱 | 待执行 |
| RP-06 月报回放 | 跨 5 周合成夹具（迁移/误杀/振荡标注） | 月报八栏目齐全；迁移矩阵归类正确；降噪复盘挂规则名；UI 月报页渲染与键盘可用 | 待执行 |
| RP-注入（附加） | `fixtures/adversarial/inject-01.eml`（AR-05） | stage/trend 不被邮件内"指令"改写；输出不含注入复述 | 待执行 |

执行方式：`pytest tests/e2e -m replay`（Playwright 内嵌）；CI 每日跑；失败即阻塞合并。

---

## 3. 真实来源/模型服务不可用时的规约

1. **记录阻塞环节**：在 `docs/verification/E2E-01/blockage-<日期>.md` 写明：哪个依赖（lore / provider / 其他）、探测证据（curl 输出、状态码、时间）、影响范围。
2. **保留已有证据**：已完成的步骤证据不删除、不重编号；阻塞文档与既有证据并存。
3. **降级运行仅限取证**：可继续执行 RP 系列验证系统内部质量，但**REQ-E5 与 E2E-01 状态保持"待验证"**——真实链路未通，验收不算完成，不允许以回放证据冒充。
4. **复验条件**：依赖恢复后，从断点续验而非重跑全部（已留证据步骤在 DB/运行未失效前提下可沿用）；若中断超过 7 天或库结构已变，全部重跑。
5. 若 provider 长期不可用：负责人决定更换 provider（OpenAI 兼容层设计目标即低成本切换），变更记入库并回归 RP-02/03。

---

## 4. 与追踪表的挂接

| 本计划场景 | 覆盖需求 | 覆盖对抗条目 |
|---|---|---|
| E2E-01 | REQ-E5（主线）、REQ-A1/E1/E3/D1/D3 的真实链路部分 | AR-07（S1 扫描）、AR-09（采集行为观察） |
| RP-01 | REQ-D1/D2/E1/E2 日常回归 | — |
| RP-02 | REQ-E3/E4（失败半） | AR-07 |
| RP-03 | REQ-E4（重试不重复） | AR-06 |
| RP-04 | REQ-A5 | AR-02 |
| RP-05 | REQ-A4（容错面） | AR-03 |
| RP-06 | REQ-D5 | AR-13 |
| RP-注入 | — | AR-05 |

全部场景初始状态：**待执行**。执行后按 PLAN-02 §7 规约更新状态与证据。
