# 架构缺口后续工作计划（长期维护）

Status: ACTIVE — 本文档是后续所有缺口决策与实施的唯一跟踪源
创建日期: 2026-08-25
基线分支: `refactor/vnext-architecture-compliance-qwen38` @ `1905b93`
前置记录: `docs/tasks/recovery_architecture_master_implementation.md`（Phase 0–H 账本）

## 0. 维护规则（防漂移）

1. 任何一项开工前，把该项 Status 改为 `in_progress` 并登记开工日期；完成改为
   `done` 并附验证摘要；受阻改为 `blocked-on:<事项>`。
2. 每个行为变更阶段必须沿用主账本的验证门槛：聚焦测试 → 架构敏感测试 →
   `uv run pytest -q` → `uv run ruff check .` → `uv run mypy src` →
   `git diff --check`，结果登记进该项。
3. 每次会话结束前，更新第 7 节"工作日志"，追加一行摘要。
4. 新发现的缺口/问题一律先进第 5 节"发现登记"，不允许只在会话里讨论后丢失。
5. 与主账本冲突时：主账本的 Frozen decisions / Forbidden changes 优先于本文档。

## 1. 基线快照（2026-08-25 验证）

| 项 | 值 |
|---|---|
| 分支 / HEAD | `refactor/vnext-architecture-compliance-qwen38` / `1905b93` |
| 测试 | 2386 passed（2026-08-25 基线）；0.1 后 2390。经 WSL 登录 shell 运行；Git Bash 中 `uv` 不可用 |
| 静态检查 | ruff 全过；mypy 142 文件零错误 |
| 主账本进度 | Phase A–F、H complete；Phase G authority-boundary blocked |
| 已知差异 | 已解决（见 §1.1 与 5-N5）：2757 是 Phase H 当时的实测值，含其后被删除的 11 个未跟踪候选测试模块（约 367 tests）；当前收集数 2390（0.1 后） |

**禁区（来自主账本，永久有效）：**
- 不得修改 `/home/agent/.local/state/long-agent-orchestrator` 与
  `/home/agent/projects/delta-loot-simulator-vnext-e2e-r2`，不得 resume/intervene 真实 R2 任务；
- 不得为获取重试而把 context-limit 失败重分类为瞬时故障；
- 分类、模型 prose、timeout、Operator Intervention 永远不得改变
  Requirements/Acceptance/scope/safety/product truth。

### 1.1 环境交接备注（0.3，2026-08-25）

**测试运行方式（必须遵守）：** 仓库位于 WSL 文件系统。Git Bash 里的 `uv`
无法使用 WSL venv（`.venv/lib64` 符号链接导致失败）；WSL 非登录 shell 的
PATH 没有 `uv`。正确调用：

    MSYS_NO_PATHCONV=1 wsl -d Ubuntu-22.04 -- bash -lc "cd /home/agent/projects/long-agent-orchestrator && uv run pytest -q"

ruff / mypy 同理（替换 `uv run` 后的命令）。

`MSYS_NO_PATHCONV=1` 是必需的（2026-08-25 发现）：当 Windows 侧工作目录
位于映射了 WSL 文件树的盘符（如把 `/home/...` 映射为 `Z:\home\...` 的
Z:）时，Git Bash/MSYS 的参数路径转换会把命令串里的 POSIX 路径改写成
`Z:\...`，WSL 无法翻译，`cd` 静默失败、整个调用落到错误目录（表现为
`uv: Failed to spawn` / 找不到 `.venv`）。

**Git：** 经 UNC 路径操作需 safe.directory 全局配置（已添加
`%(prefix)///wsl.localhost/Ubuntu-22.04/home/agent/projects/long-agent-orchestrator`）。

**收集基线：** 2635 tests（2026-08-26，3.4-A4 完成后，A 组全部完成）；2632 tests（2026-08-26，3.4-A3 完成后）；2624 tests（2026-08-26，3.4-A2 完成后）；2621 tests（2026-08-26，3.4-A1 完成后）；2607 tests（2026-08-26，3.6 完成后）；2597 tests（2026-08-25，2.5 完成后）；2585（2.5 Step A–C 期间基线）；2563（2026-08-25，2.2 完成后）；2527（2.3 完成后）；2497（2.4 完成后）；Step C 后 2489；Step B 后 2482；Step A 后 2456；2.1-C2 后 2431；2.1-D 后 2410；2.1-C1 后 2405；2.1-B 后 2402；0.1 后 2390；基线 1905b93 为 2386。

**2757 差异结论：** 主账本 Phase H 的 "2757 full tests / mypy 152 source
files" 是当时工作区的实测值。该工作区包含 11 个未跟踪候选源码模块
（unified_event、unified_event_detection、event_ledger、failure/
verification/decision/authorization_event_hook、shadow_comparator、
shadow_policy、control_context_resolver、human_decisions）与 11 个对应
测试文件（约 367 tests）。候选代码评估后删除、从未提交（`__pycache__`
残留 .pyc 编译于 2026-08-22 为证），因此当前收集数为 2390、mypy 142
文件。主账本数字是历史快照，按"不得重写历史"原则不予更正，仅在此登记
解释。

## 2. 决策登记（P1 —— 阻塞后续实施，需逐个拍板）

| ID | 决策内容 | 解锁 | Status |
|---|---|---|---|
| D1 | **Classification 最终定位**：永远纯描述（维持冻结决定）vs 演进为权威路由输入 | 缺口四深度、v2 是否含 failure-class 路由字段、typed route 是否被消费 | **decided（2026-08-25）**：分类保持描述性、永不持有转换权威；但 Controller 的路由决策（`decide_recovery_policy`）把 failure-class 作为输入，按类分支选择恢复途径——统一"定位与恢复"。约束：(a) 分类仍是对 Controller 自有 typed 事实的确定性纯函数，无模型权威；(b) UNKNOWN_FAILURE/ambiguous/weak 一律回退现有行为（路由等价基线）；(c) class→route 为 Controller 所有的确定性映射，只在现有 6 路由 + 生命周期动作中选择，不引入新转换权威；(d) 冻结决定措辞演进为"Classification is descriptive input. The Controller owns accounting and routing（含在路由决策中读取分类结果）"。此决策即 `recovery_policy.py` 前言要求的"explicit behavior-change approval" |
| D1a | **2.1-C 实施范围裁决**（D1 的执行细则，2026-08-25 用户拍板）：class→route 映射常量与分类投影先落地；三个模糊 LEGACY 分支（PENDING_STAGE_RETRY / AMBIGUOUS_RECOVERY / UNHANDLED）暂不迁移 | 2.1-C1 done；C2（分支迁移）已逐分支拍板并实施，见 D1b | **decided（2026-08-25）**："先动确定的，3 个模糊先不动"。已批准的映射：7 类→6 途径（验证失败/环境→重试当前执行，验证设施→验证修复，产品缺陷→开发修复，审计协议→审计恢复，控制面/未知→人工裁决），权威对齐验证器规则（人工途径⟺HUMAN_REQUIRED）；记录于 `FAILURE_CLASS_ROUTE_MAP`，当前无消费方 |
| D1b | **2.1-C2 逐分支裁决**（D1a 的收尾，2026-08-25 用户逐分支拍板）：三个模糊 LEGACY 分支的类键迁移 | 2.1 全部完成 | **decided（2026-08-25）**：① PENDING_STAGE_RETRY_COMPATIBILITY 迁移——确定性 `VERIFICATION_FAILURE`/`ENVIRONMENT_FAILURE` → `RETRY_CURRENT_EXECUTION`/CONTROLLER（`VERIFICATION_INFRASTRUCTURE` 刻意保留遗留：其规范途径 `VERIFICATION_REPAIR` 与"重跑开发"动作不吻合）；② AMBIGUOUS_RECOVERY_COMPATIBILITY 休眠接线——`ENVIRONMENT_FAILURE` → `RETRY_CURRENT_EXECUTION`/CONTROLLER（可达结果均为 `UNKNOWN_FAILURE`，今天永不点火，为未来可信事实预留接缝）；③ UNHANDLED_STATE 迁移——确定性 `CONTROL_PLANE_FAILURE` → `HUMAN_RESOLUTION`/HUMAN_REQUIRED（动作仍为 `stop_unhandled` 硬停，对齐 §4 矩阵）。共同不变量：纯投影（`next_action` 全状态空间不变；`recovery_route` 当前无消费方，仅 `autonomous_routing` 适配器读 `.next_action`）；分类缺失/weak/ambiguous/UNKNOWN 一律保持逐字节 `LEGACY_COMPATIBILITY` 输出 |
| D2 | **Decision 权限证明方案**：capability-driven schema vs objective-preservation validator vs 永久维持 15 分钟现状 | Phase G、v2 的 DecisionRequestState 形状 | **decided（2026-08-25）**：方案 A——**capability-driven schema（能力驱动 schema）**：封闭决策类型注册表（closed decision-kind registry）+ 封闭答案枚举（closed answer enumeration）+ 能力声明（capability declaration）；对"问题（question）/所有候选答案（all answers）/持久化兜底（persisted fallback）保持 Requirements（需求）/Acceptance（验收）/goals（目标）/scope（范围）/safety（安全）"给出**结构性证明**（答案集封闭即所有答案可证）；注册表外的请求**不可表达**（unrepresentable），fail-closed 改道无超时协议。遗留自由文本三字段（question/recommendation/fallback）的旧 `stage_decision` 保留 `UNPROVEN_LEGACY` 祖父豁免（15 分钟不变）；新 typed 请求投影 `CONTROLLER_SEPARATED`，进入 Phase G 资格门。方案 B 判不可行（自由文本无机械语义证明，退化为 A 的弱化版且"所有答案"不可先验）；方案 C 否决（冻结但不消除风险）。本决策同时钉死 2.2 v2 的 `DecisionRequestState` 形状，解锁 2.4（超时默认归一化约 30 分钟；数字不扩大资格范围） |
| D2a | **决策类型注册表初始内容**（D2 落地细节，2026-08-25 用户拍板"三类示例起步"并批准全部能力声明）：封闭注册表初始三类型及其五保持（requirements/acceptance_criteria/user_goals/scope/safety）+ 逐类型约束 | 2.4 Step A | **decided（2026-08-25）**：`implementation_strategy_choice`（范围：验收不变前提下当前阶段内实现路径选择；约束：选项均为同一验收标准的替代路径、不得删/缓/弱任何验收标准）、`engineering_tradeoff`（范围：验收不变下的非功能权衡；约束：所有选项满足同一验收标准、只在质量属性间权衡、不得借"权衡"之名改功能行为边界）、`resource_allocation`（范围：不改变产品范围的执行资源分配；约束：不得扩缩范围、不得增删交付物）。注册表冻结于 `decision_capability.py`，测试钉死；增改类型属用户批准的裁决 |
| D4 | **诊断器机制裁决**（2.3 的机制选择，2026-08-25 用户三案对比后拍板）：纯规则推断（rules）vs 受约束单次模型调用（方案 B）vs 把模糊失败全交给 stage 开发模型（collapse） | 2.3 | **decided（2026-08-25）**：方案 B——单次受约束语义诊断调用。否决规则：Phase E 冻结措辞 "never guesses attribution from process output"；机械可判定的信号早已在上游分类，剩余模糊区一旦误判即自动路由工作量。否决 collapse：违反冻结裁决 "Controller owns accounting and routing; models may diagnose or propose but do not acquire lifecycle authority" 与 "never let model prose change Acceptance/product truth"；被审判者自任裁判的自利偏置（诊断对象正是开发模型自己的产出）；最坏情形（验收语义被静默改写）无上界。批准方案的五条约束：(a) 无路由权威——诊断不携带 route 字段，Controller 映射独占 disposition；(b) 机械只读——仅 Read/Glob/Grep，无 Bash/写工具；(c) 封闭输出模式——三选一 attribution + rationale ≤2000；(d) 全失败模式 fail-closed 到 UNRESOLVED；(e) 预算经共享调用服务记账 |
| D5 | **2.2 v2 落地定位裁决**（2.2 的深度选择，2026-08-25 用户拍板"只改档案格式和门"）：v2 discriminated union 改到哪一层 | 2.2 步骤拆分 | **decided（2026-08-25）**：v2 是**权威持久格式**——save 输出 v2，在唯一的读/写门（`load_autonomous_state`/`save_autonomous_state`）验证跨字段不变量，非法组合无法落盘；load 同时接受 v1（旧档案/旧 checkpoint 零迁移，§6 规则一）与 v2（边界验证，fail-closed）；内存模型与约 1,150 处访问点基本不动，收尾只加可证安全的内存校验。否决完全内存切换（1,150 处逐簇 codemod，回归面过大，与 §6 规则一"不重写状态机"张力最大）；否决纯持久格式不加边界校验（非法组合仍可落盘）。v2 形状（步骤 A 冻结，e4cae1e）：判别联合冻结封闭六值宏状态词表、并为按状态专属载荷预留结构位置。**实施期复核推翻前期"escalation 载荷结构互斥"假设**——两个反例：`_clear_human_required`（audit_protocol_recovery.py:404）离开 human_required 时只清 reason/detail/at、保留 source 快照；legacy plan_blocked 检查点在 blocked 态保留 `human_required_reason`（human_required_plan_revision_reentry.py:324 的识别条件读它）。故升级载荷降级为**持久历史块**（`HumanRequiredEscalationRecord`，独立于当前宏状态）；pending 字段亦归共享块（blocked 等态合法携带，plan_revision_resolution.py:178-179）。硬不变量一条（两个生产 writer 机械满足）：human_required ⟹ escalation reason 非 None。104 字段分 12 语义块（identity/调用记账/阶段交接/失败记录/人工决策/自治配置/recovery/plan/context guard/progress/环境能力/升级历史）全覆盖、往返无损，105 字段（含 schema_version）逐一登记落点钉死 |
| D3 | **Authorization apply 设计**：运行中能否创建新 revision、Revision↔活跃 PLAN 调和、证据/审计/验证重绑定、PLAN 补 `requirement_revision_id` | 缺口三全部实现 | **decided → implemented（2026-08-25，2.5：A e62fd9f/B 57dcc1d/C 28a3eb6/D e96b71d）**：运行中**可以**创建新 revision，仅经一条显式人工 apply 缝。四项子裁决：**① 触发形态 = 专用 CLI 命令**——Controller lock 下执行、仅 `HUMAN_REQUIRED(requirement_revision_required)` 态可用；与 intervene（恢复基座）/resume/waiting-input 语义各自独立（否决：扩展 intervene 混淆权威变更与恢复职责；否决：waiting-input 带超时语义，与"无超时授权"根本冲突）。**② 源集合范围 = 显式完整源集**——人按 `--requirement-file/--requirement-reference` 显式供应完整新源集（与 bootstrap 同形、允许增删路径）；proposal 工件仅是 drift 的展示投影，不作为权威输入（否决：严格贴合漂移路径——不能增删源文件且把 proposal 抬成权威）。**③ PLAN 调和 = 保留 + 审计复核**——apply 不机械改动 PLAN 完成态；新 audit cycle 按新 revision 重审产品，repair loop 按需补 repair stage；人仍可主动走既有 `plan_revision` 协议改计划（否决：回退 stage——"哪些受影响"是语义判断、机械不可得且浪费已验证工作；否决：强制修订——小变更也被迫全套计划修订）。**④ PLAN `requirement_revision_id` = 仅溯源**——每次 plan revision 盖章当时的 active revision，只供审计/展示，不设阻断门（机械门与③直接冲突）。**共享机械骨架**：apply 冻结新 revision（复用 `create_requirement_revision`）→ 原子翻 `active.json`（复用 `activate_requirement_revision`，先完整性校验）→ 写独立 apply 记录（proposal 保持 PENDING 为历史证据，不重写历史）→ 恢复升级前路由态、由人显式 resume；重绑定**惰性**发生于下一次 continuation：`resolve_vnext_audit_cycle` 的休眠分支（revision id 变化 → 引导新 audit cycle，audit_cycle_resolution.py:301-314，今天不可达）自动点火，Requirement State 由新冻结集重建，旧证据经三元绑定 + §30.1/§30.2 机械降级为历史；拒绝路径不变（手工恢复源字节 + `autonomous-intervene`）。无超时语义不动：人不 apply，任务永停。模型零参与 |

依赖关系：D1 → 2.1、2.2；D2（+D2a）→ 2.4；D4 → 2.3；D3 → 2.5；D5 → 2.2（落地定位）。各决策互不阻塞。

## 3. 工作项（按优先级）

### P0｜零风险清场（无决策依赖）

| # | 事项 | Status | 备注 |
|---|---|---|---|
| 0.1 | 定性 `_escalate_verification_failure_diagnosis`（autonomous_plan_runtime.py:361-373）：忽略 `reason`/`task_directory` 是 bug 还是死参数；按结论修复或清理，补运行时路径测试 | done（2026-08-25） | **定性：bug（未完成的实现）**。修复：镜像同文件 `_escalate_verification_recovery` 的完整模式（局部事实 → `enter_human_required` → 字段回拷 → `save_autonomous_state`）。新增 `tests/test_verification_failure_diagnosis_escalation.py` 4 个集成测试（首次失败保持可重试、两次未决→development_blocked 硬停、不可修复基础设施归因→verification_infrastructure_unresolved 硬停、诊断历史损坏→development_blocked 硬停）。验证：2390 passed（2386+4）、ruff/mypy 全过、diff --check 通过，零回归 |
| 0.2 | 回填文档漂移（见 5-N2 全部条目） | done（2026-08-25） | 7 项漂移全部回填，8 个文件。每条已决事项均先机械核实再引用证据：protocol-repair 上限 2（`audit_protocol_budget.py:42-44` 三常量 + `audit-repair-loop.md` §64 裁决）、fingerprint→Project Snapshot v0.1（`project_snapshot.py`）、human-verification CLI→`autonomous-verify`（foundation Phase 3D-5b2c13，`cli.py:6055`）、兼容→legacy compatibility path（无 active.json 时 `bootstrap_audit_runtime` 返回 None、坏指针 fail closed）、迁移→`schema_version` 显式检测、`human_rejected` 已实现（`repair_request.py:63-67/964-989`）、langgraph 验收清单全部勾选（合并提交 `18db73a` = tag `autonomous-langgraph-v1`，main/origin 祖先关系与 tag push 均核实）。范围扩展：发现第三份平行"待完成清单" `requirement-state-and-evidence.md` §37，一并回填。门槛：2390 passed、ruff/mypy 全过、diff --check 通过 |
| 0.3 | 交接环境备注：测试运行方式（必须经 WSL 登录 shell）；排查 2386 vs 2757 测试数差异 | done（2026-08-25） | 环境备注写入 §1.1；差异查明：2757 为 Phase H 当时实测值，含其后删除的 11 个未跟踪候选模块的测试（2757−2390=367，pyc 残留佐证），非测试丢失（见 5-N5） |

### P2｜实施（依赖 P1 决策）

| # | 事项 | 依赖 | Status | 备注 |
|---|---|---|---|---|
| 2.1 | **缺口四**：信号归一化接线（按 D1 定案），四步走：**A** 补 producer（诊断升级 development_blocked 挂 provenance）；**B** 分类器快照读 provenance（按冻结契约窄化歧义标量）；**C** `RecoveryPolicyContext` 接入 failure-class，`decide_recovery_policy` 按类分支（UNKNOWN/歧义/weak 回退现行为）；**D** 定位/解释消费：恢复状态报告、HUMAN_REQUIRED detail、修复上下文 | D1 decided | **done**：A d067b96；B 9885351；C1 483f039；D 3fc1769；C2 7deb546 | A：裸奔 producer 仅两处诊断升级路径（N6 范围修正，原 verification.py:1252 不在视野）。B：`_PROVENANCE_RULES` 四对窄化（3×CONTROL_PLANE、1×ENVIRONMENT），耗尽/未决归因三对只挂证据不窄化（绝不指向 PRODUCT_DEFECT），信号种类不匹配即忽略（fail closed）；契约表写入 failure-classification-map.md §3.6，exact-set 测试钉死；2402 passed。**C 用户裁决（2026-08-25）：先动确定的，3 个模糊先不动（D1a）；随后逐分支拍板迁移（D1b）。** C1（已实施）：`RecoveryPolicyContext` 增加分类投影三字段（仅状态字段、无 I/O）+ `FAILURE_CLASS_ROUTE_MAP` 冻结常量（7 类→6 途径/权威，按 §4 矩阵，已呈用户批准）；2405 passed。C2（已实施，D1b）：三个兼容分支按批准子集从 `FAILURE_CLASS_ROUTE_MAP` 命名途径——分支①（PENDING_STAGE_RETRY_COMPATIBILITY）确定性 `VERIFICATION_FAILURE`/`ENVIRONMENT_FAILURE` → `RETRY_CURRENT_EXECUTION`/CONTROLLER（`VERIFICATION_INFRASTRUCTURE` 刻意保留：其规范途径 `VERIFICATION_REPAIR` 与重跑动作不吻合）；分支②（AMBIGUOUS_RECOVERY_COMPATIBILITY）休眠接线 `ENVIRONMENT_FAILURE` → `RETRY_CURRENT_EXECUTION`/CONTROLLER（可达结果 no_marker/structured_finalizer_invalid 均归 `UNKNOWN_FAILURE`，今天永不点火）；分支③（UNHANDLED_STATE）确定性 `CONTROL_PLANE_FAILURE` → `HUMAN_RESOLUTION`/HUMAN_REQUIRED（动作仍 `stop_unhandled`，对齐 §4 矩阵）。迁移纯投影：`next_action` 全状态空间不变（路由字段当前无消费方，`autonomous_routing` 只读 `.next_action`）；分类缺失/weak/ambiguous/UNKNOWN/未批准类一律保持逐字节 `LEGACY_COMPATIBILITY`（12 行批准矩阵 + 4 组置信门 + 逐字节回退 + 休眠钉死测试共同覆盖；真实点火态 = 重试已授权 + `failure_kind=api_error/rate_limited` 且无弱结果信号冲突——弱信号冲突即回退 UNKNOWN）。2431 passed。D（已实施，见 N7）：`HumanRecoveryStatus` 携带 confidence/ambiguous/grounding signals/provenance 视图（全部可选默认值、extra=forbid 兼容），文本报告新增 signals 行与 provenance 行，JSON `human_recovery` 自动携带；detail/repair-schema 不改持久化语义（N7 裁决）；2410 passed |
| 2.2 | **缺口六**：v2 discriminated union 冻结 + 分阶段迁移（按 D5：持久权威 + 边界验证） | D1+D2+D3 形状（均已定案）+ D5 | **done**（2026-08-25）：A e4cae1e；B 100fb00；C 643e131；D da02531 | 五步走：**A** 形状冻结（新模块 `autonomous_state_v2.py`：12 语义块 + 六值判别联合 + 升级历史块 + 无损往返转换；22 测试钉死形状/落点/往返；escalation 载荷经复核为持久历史块而非变体独占，见 D5 更正）。**B**（100fb00）读门按 `schema_version` 分派：v1 逐字节不变（旧档案/旧 checkpoint 零迁移）、v2 经 `AutonomousStateV2` 边界验证 fail-closed、未知版本拒绝；顶层块改必需（缺块即损坏）；10 测试。**C**（643e131）写门落盘前经 `state_to_v2` 投影+验证，非法组合无法落盘；on-disk 固件实测仅 4 处触线（test_autonomous resume 前态钉、test_autonomous_lifecycle_continuation 持久 checkpoint 钉、test_stage_attempt_budget 重试标记钉、本项 loader 测试改造为写门契约+拒写测试），全部显式更新。**D**（da02531）硬化两条可证安全不变量（episode⟹required：4 处 producer 成对写/清；cycle⟹requirement_verification：唯一非 None producer 同置 + 恢复路径同源成对还原；13 处固件全部成对核实）；否决 `active_call=False ⟹ pid None`（反例：enter_human_required:114 只清旗标）与反向蕴含。**E** 文档回填 + 平铺退休政策入 P3（3.8）。每步全门禁 + 提交；旧档案/旧 checkpoint 全程可读。实测规模见 N8。终值 2563 passed、mypy 145 文件 clean |
| 2.3 | **缺口五**：接入受约束语义诊断器（产品错/验证器错判定） | 无 | **done**（2026-08-25；9ec0002） | 机制裁决见 D4。实现：新增 `verification_failure_diagnoser.py`——单次有界调用、机械只读（`allowed_tools=("Read","Glob","Grep")`，无 Bash/写工具）、封闭模式 `SemanticDiagnosisProposal`（三选一 attribution + rationale ≤2000，extra=forbid，route 等多余字段一律拒绝）、全失败模式 fail-closed（调用异常/不成功/缺 `structured_output`/schema 违背 → None → Controller 记 UNRESOLVED，等价于诊断器不存在）；prompt 只装 Controller 自有事实（stage/attempt/acceptance/验证命令/逐命令事实 + 有界 stdout/stderr 尾部摘录 ≤2000 字符、命令 ≤20 条），原始验证器输出永不入持久诊断工件；预算经共享 `AutonomousInvocationService.run` 记账。接线缝：`_diagnose_executed_verification_failure`/`apply_plan_progress` 增可选 `semantic_diagnoser` 参数（缺省 → 历史行为与 rationale 措辞逐字节不变）；幂等复用前置于任何调用（同 digest 同 identity → 直接复用、零调用；同 digest 异 identity → 冲突错误；上限已满 → 不调用）。Controller 映射 `map_verification_failure_diagnosis` 不变、disposition 消费面不变；两处 CLI 缝（`_create_recovery_service`/`_create_stage_outcome_processor`）均已接线。测试：新增 30 个（封闭 schema/prompt 权威规则与界/五种失败闭合/接缝矩阵含逐字节同一/经 `apply_plan_progress` 端到端）；2527 passed、ruff/mypy/diff --check 全过 |
| 2.4 | **缺口二**：Phase G timeout 归一化（15→约30 分钟），按批准四步走：**A** schema + 能力注册表（零运行时变更）；**B** Controller 验证缝 + pending typed 载荷；**C** 封闭集答案与兜底应用；**D** Phase G 门消费 + 超时归一化 | D2/D2a 落地 | **done**（2026-08-25；A 2103ef0；B e448a25；C 68e871c；D 55c37de） | 四步均遵守"每步全门禁 + 提交；legacy stage_decision 逐字节不变"。Step A：`decision_capability.py` 冻结注册表（D2a 三类型）+ `stage_result.py` 严格接纳第二形态（`request_schema=capability_v1` discriminator、注册类型、闭合选项、兜底∈选项）；非法形态走既有 `STAGE_RESULT_INVALID` fail-closed 路径；typed 请求在 producer 接缝保持惰性；2456 passed。Step B：Controller 验证缝接通——`create_pending_for_stage` 接受两种形态，typed 分支重新校验注册表成员资格（不信任上游）并创建携带 `TypedDecisionPayload`（kind/闭合选项集/兜底选项 id）与 `CONTROLLER_SEPARATED` 权威标记的 pending（`question`=展示文案、`fallback`=兜底选项 id、`recommendation`=空）；`PendingHumanInput.typed_decision` 附加式扩展（旧记录缺省 None、读取侧严格校验、非法载荷拒读，`typed_decision` 仅限 `stage_decision` input_type）；legacy 序列化键集/顺序逐字节不变；2482 passed。Step C：封闭集答案——`autonomous-answer` 提交点即时拒绝集外回答并展示合法选项 id；决议缝纵深防御再拒一次（清理 response、继续等待）；deadline 到期显式应用创建时登记的 `fallback_option_id`（`source="fallback"`），决议记录携带选项 id + source；legacy 自由文本答案与兜底逐字节不变；2489 passed。Step D：`project_human_request` 对携带已验证 typed 载荷的 `stage_decision` 投影 `CONTROLLER_SEPARATED` → 冻结门 `phase_g_timeout_eligible` 首次有合格者（无 pending 记录时保持 `UNPROVEN_LEGACY`，无事实可证）；超时归一化 `PHASE_G_NORMALIZED_WAIT_MINUTES=30` 作为**合格请求的协议下限**——更短的抬到下限（错误方向偏向给人更多时间）、更长的显式值生效、legacy 严格保持 `created_at + human_wait_minutes`；数字不扩大资格（准入仍是注册表成员资格）；2497 passed。文档回填：边界文档 §3 表/投影段/§3.3 权威证明段/§4.2 TARGET/§7 非目标；主账本 Phase G 行 + addendum |
| 2.5 | **缺口三**：Authorization 通用 apply 实现（按 D3 四项子裁决） | D3 decided；2.2 已完成（**已解锁**） | **done**（2026-08-25）：A e62fd9f；B 57dcc1d；C 28a3eb6；D e96b71d | 五步走，全部零模型参与、无超时语义。**A**（e62fd9f）核心 apply 机制：新模块 `requirement_revision_apply.py`——门序先于任何持久变更（宏状态/原因/升级前快照可恢复性/active 指针存在）→ 复用 `create_requirement_revision` 冻结新 revision → 复用 `activate_requirement_revision`（先完整性校验）原子翻 `active.json` → 写独立不可变 apply 记录（`requirement-revision-apply-history/{revision}.json`，同内容幂等/异内容冲突；proposal 保持 PENDING 为历史证据）→ `restore_human_required_source_state` 恢复升级前路由态；11 测试（含拒态无痕、无效源集无半翻、历史排序、apply 后漂移守卫放行）。**B**（57dcc1d）CLI 缝：`autonomous-apply-requirements`（子裁决①）——Controller 主锁下执行、双门 `human_required`+`requirement_revision_required`、`--requirement-file/--requirement-reference` 显式完整源集（子裁决②，≥1 必需、与 bootstrap 同形）、drift 预期内（`require_clean=False`）、成功后 paused + 要求显式 resume；10 测试（含锁占用/二次调用/非法契约拒态）。**C**（28a3eb6）惰性 rebind 端到端证明（子裁决③）：apply 后 `resolve_vnext_audit_cycle` 休眠分支首次真实点火——新 cycle + 新三元身份 + Requirement State 全 pending 重建；PLAN 逐字节不动、旧 audit-context 与旧证据留旧 cycle（§30.1/§30.2）；1 测试。**D**（e96b71d）PLAN 溯源盖章（子裁决④）：`AutonomousPlanDocument.requirement_revision_id`（可选、legacy None、字节兼容）+ `stamp_plan_requirement_provenance`（指针只读、缺失/损坏一律原样返回——溯源永不阻断）+ 三个物化缝接线（首调引导/修订批准/Repair 意图，盖章前置于审计记录与 digest 保持等值一致）；12 测试。**E** 文档回填（边界文档 §3.5 改为已解决、主账本缺口三行、本档案）。终值 2597 passed、ruff/mypy(146)/diff --check 全过 |

### P3｜Backlog（不阻塞主线，按需取用）

| # | 事项 | Status |
|---|---|---|
| 3.1 | 审计级无进展检测（audit-repair-loop §41，有意 deferred） | **维持 deferred**（closed，2026-08-26）：§41 明说需真实基准数据支撑（"may be added later using real benchmark data"），目前无数据；现行架构刻意依赖确定性硬修复上限。触发重开：积累真实多 cycle 阻塞数据后 |
| 3.2 | 外部可变引用（URL 类）冻结/溯源政策（四份文档留白） | **done**（2026-08-26）：保守不定权政策定案——URL 引用仅展示性上下文，永不抓取/冻结/指纹/漂移追踪；Requirement 权威只在冻结的仓库内文件；URL 内容永不作已验证证据。回填协议 §10 + 四处开放清单（task-audit-architecture §34、requirement-state-and-evidence §37、audit-repair-loop §64、task-auditor-protocol §63）；顺带回填 §63 第 5 项 PLAN 调和（2.5/D3 已解决） |
| 3.3 | selective/targeted re-audit（`audit_mode` 占位中） | **维持锁死**（closed，2026-08-26）：v0.1 机械锁死 `full_reaudit_after_repair=true`（`RepairRequestPolicy` validator 拒绝 false）；`audit_mode` 仅为协议保留位（task-auditor-protocol §6 明说留给未来）。放开 = 改审计信任语义（局部重审可能漏掉别处回归），需专门裁决；v0.x 不立项 |
| 3.4 | LangGraph：checkpoint 复用、原生 `interrupt()`、可观测性增强 | **A 组全部完成**（2026-08-26 专项启动 + 用户裁决；B3 若未来呈批为单独后续项）：全面代码级调研完成并归档为永久档案 `docs/langgraph-capability-assessment.md`（现状事实/三条冻结裁决/A·B·C 三组评估/答辩材料/重开触发条件/文件索引）。**裁决：实施 A 组四项真缺口**——A1 控制步转移历史（**done**，8b40f24：`graph-transition-history.ndjson` 每控制步一条、lifecycle 驱动层记录、`autonomous-status` 文本/JSON 呈现，纯观测、写失败 fail-open）、A2 拓扑权威图（**done**，50fc4bb：`autonomous_graph_mermaid()` 渲染编译后生产图，三重钉死——精确 pin + 薄星形结构不变量 + 档案同步，权威图内嵌调研档案 §1.2）、A3 checkpoint 只读诊断入口（**done**，d4e0ff7：`inspect_autonomous_graph_checkpoints` 唯一许可读路径 + `autonomous-graph-status` 命令，提示性一致性结论，只读契约）、A4 节点级耗时观测（**done**，07acece：`_measure_node` 全八节点墙钟测量 → 图状态 `NotRequired` 字段 → 转移历史 + `autonomous-status` `step=/node=` 双维度，为 §12 门槛积累基础设施开销数据）；**B/C 组归档不实施**——B1 图内循环（性能收益为零，仅随 B2/B3）、B2 checkpoint 续跑（与 JSON 权威重推重复且触 Phase 3E，降级为诊断证据）、B3 原生 `interrupt()`（文件协议为其能力超集，§12.2 门槛未过，最后单独呈批）、B4 `Command(goto)`（稀释路由可证确定性，纯负资产）、C1–C5（retry_policy/Store/Send/Platform/Functional API 全与既有机制重复或冲突）。三条冻结裁决与双入口同一契约全部维持 |
| 3.5 | operator 命令统一（fresh-audit/revise-plan/answer/verify 归入干预基座） | **不动**（closed，2026-08-26）：侦察确认四命令的锁/状态门/模型参与度差异全是刻意设计（answer 故意避开主锁以免与持锁等待的主进程冲突、revise-plan 唯一跑模型、verify 门在 waiting_input）；operator-intervention-runtime.md §14 定性为可选未来方向（"可成为共享基座上的 specialized actions，但 authority 语义不得削弱"），非欠债；大重构风险大收益不明确 |
| 3.6 | context-guard 通用化改造（原"并发请求不可区分"，2026-08-26 用户裁决转项） | **done**（2026-08-26）：实现 A 889be8f；B 05861d6；C f2d039f；D e265042；E 文档回填（PROTOCOL.md §8.2 重写为 two-source 设计） | 用户裁决原文："这个本身是对 nvidia 的 api 的特殊处置层，现在的模型 api 暂时不需要它，也就是说这个 shim 应该现在没有启用，不过如果现在缺少这样的监控（即实际流程里没用），那有必要对其进行改造变为通用而不是 Nvidia 的专属"。**通用化定案**：guard 不再依赖 NVIDIA shim，同一 guard contract 背后两个观察源——①默认 `UsageContextMonitor`（provider 无关）：逐请求 context size = `input_tokens + cache_read_input_tokens + cache_creation_input_tokens`（拒绝累计 `result` usage），信号来自受守护进程自身 stream 的逐事件投递，归因天然成立（原并发互染问题消解）；②opt-in `ContextMetricsMonitor`（byte 文件 tail）：仅当 `--context-metrics-file` 显式配置。**阈值裁决**（调研依据：Codex 源码 `COMPACT_USER_MESSAGE_MAX_TOKENS=20_000`、fallback window 272k×95%、实测约 94.7% 触发 auto-compact；Claude Code 约 80–83%）：percentage-of-window、可配置——window 默认 200,000，warning 70%（140,000），hard 85%（170,000，留 15% 余量给最后一轮请求/响应）；rotation 类交接（总结+状态汇总+新会话）定位在更早区段，避免反复 compaction 降解质量。不变量全保：fail-open（liveness 永不依赖 guard）、v2 往返完备、旧状态可读、shim byte 路径（字节阈值/专用流 caveat）原样保留且收窄为 opt-in 源。基线 2607 passed |
| 3.7 | Skill/MCP 加载机制细化、AUDITING/REPAIR_REQUIRED 中的 recovery 语义细化 | **done**（2026-08-26）：两份 Implementation ruling 获用户批准并回填——①审计期恢复行为（AUDITING = 快照冻结、仅 Auditor protocol repair line、fail closed 到 HUMAN_REQUIRED(audit_protocol_failed)、永不消耗 repair_round；REPAIR_REQUIRED = 短命修复事务、fail closed、round 仅在 commit 时消耗、耗尽 → HUMAN_REQUIRED(repair_limit_reached)；无新 status/计数器/权威/超时/模型）入 audit-repair-loop §64 项 7；②Skill/MCP 加载（Controller 不实现加载；Skills 属 host concern、永不获 verified 地位；无 MCP 配置时只读消毒探测、失败 ≠ 不存在；排除面不变：Phase A 零工具 + 跳过探测、Phase B Controller-owned workspace + safe_mode、structured finalizer MCP 禁令；未来机制需显式协议版本变更）入 §64 项 11；紧凑版 + 指针同步入 task-audit-architecture §34、requirement-state-and-evidence §37、task-auditor-protocol §63 |
| 3.8 | **平铺读取退休政策**（2.2 步骤 E 登记）：内存模型仍是 104 字段平铺、约 1,150 处访问点不动（D5）。政策：**语义簇按需迁移**——路由/决策/升级语义相关的读取点（escalation 载荷、pending 语义、recovery 指针等）在后续工作触碰时逐点改走 `autonomous_state_v2` 的类型化投影；**机械遥测保持平铺**（约 40 个零读者字段：调用/进度/context-guard 遥测，写入集中于 6 文件，无路由语义，不值得迁移成本）。整体淘汰内存平铺模型非目标：收益递减且与 §6 规则一张力大。触发条件：某语义簇下一次被修改时顺带迁移 | 纯政策，无独立工作（2026-08-26 确认 closed）：政策描述即交付物，随语义簇触碰机会性执行 |
| 3.9 | **Harness-neutral Task Pack 演进方向**：先将 Claude 从架构地基降为 `HarnessBackend` 的默认 Adapter，再以 `LegacyTaskPack` 保持现有行为，随后交付 Task Pack SDK、Conformance & Fault Lab、两个结构不同的参考 Pack，最后接入第二个真实 Harness。完整边界、接口草案、完成门与对外状态口径见 `docs/architecture/harness-neutral-task-pack-roadmap.md` | **design archived（2026-08-27），未实施；A0 done（2026-08-27）**：当前仍只有 Claude 实际后端；不得宣称 Backend 解耦、Task Pack SDK 或跨 Harness 验证已经完成。A0 交付三份纯文档（coupling inventory、ADR-0001、A1–A4 实施计划），A1–A4 均 `planned` |

## 4. 六缺口 ↔ 工作项映射（防重复立项）

| 缺口 | 核实结论 | 归属 |
|---|---|---|
| 一 分类未接管路由 | 属实。已由 D1（2026-08-25）定案：分类作为路由决策输入（按类分支、确定性回退），统一散乱的定位与恢复 → **已解决**（2026-08-25，2.1 按 D1/D1a/D1b：`RecoveryPolicyContext` 携带分类投影、`FAILURE_CLASS_ROUTE_MAP` 冻结映射、三分支按批准矩阵命名途径、未知/歧义/未批准一律逐字节回退） | 2.1/2.2 done |
| 二 Decision 权限未证明 | 属实；`UNPROVEN_LEGACY` 恒打，Phase G 门无人能过 | **已解决**：D2/D2a（方案 A，capability-driven schema）→ 2.4 done（typed 请求结构性证明过关；legacy 保留祖父豁免） |
| 三 Authorization 无 apply | 属实；运行中无法创建新 revision，唯一出口带外重启 → **已解决**（2026-08-25，2.5 按 D3）：人工专用 `autonomous-apply-requirements` 缝（仅 `requirement_revision_required` 硬停态 + 主锁）冻结新 revision、原子翻 active、写不可变 apply 记录、恢复升级前路由态；PLAN 保留 + 新 audit cycle 复核（rebind 惰性发生于 `resolve_vnext_audit_cycle` 休眠分支，已被端到端测试首次点火）；PLAN revision 盖溯源章（仅审计/展示，永不设门）；proposal 保持 PENDING 为历史证据、历史不重写 | 2.5 done |
| 四 历史信号重载 | 属实；5 族 writer 已有，读端未接，两处 producer 仍裸奔 → **已解决**（2026-08-25，2.1：A 补 producer（诊断升级挂 provenance，N6 范围修正后裸奔清零）、B 分类器按冻结契约快照读、D 恢复报告/HUMAN_REQUIRED detail/修复上下文消费视图） | 2.1 done |
| 五 诊断器缺位 | 属实；attribution 硬编码 `UNRESOLVED`，契约侧已完整 → **已解决**（2026-08-25，2.3）：受约束语义诊断器接入（机械只读、封闭模式、失败闭合 UNRESOLVED；路由权仍归 Controller 映射） | 2.3 done |
| 六 宏状态未拆分 | 属实；`AutonomousState` 无跨字段 validator，reason 实际 8 值（实测 104 字段/56 文件/~1,150 处，N8）→ **已解决**（2026-08-25，2.2 按 D5）：v2 为权威持久格式，唯一读/写门做边界验证（3 条可证安全硬不变量），非法组合无法落盘；内存模型与访问点基本不动，旧档案/旧 checkpoint 零迁移可读 | 2.2 done |

重叠关系：缺口四与六是同一次迁移的读写两面；缺口二的 schema 物理落在缺口六的
v2 `DecisionRequestState`；缺口三包含"Revision↔活跃 PLAN 调和"子问题。

## 5. 发现登记

### N1｜疑似实现缺口（→ 0.1）
`_escalate_verification_failure_diagnosis`（autonomous_plan_runtime.py:361-373）
签名接收 `reason: HumanRequiredReason` 与 `task_directory` 但函数体全部忽略，
只设 `paused + verification_failed`。按 Phase E 语义，诊断耗尽应产生带 typed
reason 的 Failure Escalation 硬停；实际落回旧 `verification_failed` 同阶段重试
路径（attempt 预算兜底，无越权风险，但语义与设计不符）。路径零测试覆盖。
Status: resolved（2026-08-25，0.1）。定性为未完成实现：同文件
`_escalate_verification_recovery`（Phase D）是完整版（局部事实 →
`enter_human_required` → 字段回拷 → `save_autonomous_state`），诊断版缺失
后半。已按同一模式修复并补 4 个集成测试
（`tests/test_verification_failure_diagnosis_escalation.py`）。

### N2｜文档漂移清单（→ 0.2）
1. `human-autonomy-boundary.md` §3.2：reason 称"六值"，实际 8 值；
2. `recovery-architecture-implementation-plan.md` 残留缺口 #5 及多处"preserved
   uncommitted Unified Event/shadow candidate"表述——候选代码已被删除，仅
   `__pycache__` 残留 .pyc；
3. `task-auditor-protocol.md` L644、L1359-1360：protocol-repair 上限称"未定"，
   实际已 ruling（`DEFAULT_MAX_*_PROTOCOL_REPAIRS = 2`）；
4. `task-audit-architecture.md` §34 / `task-auditor-protocol.md` §63 两份"待完成
   清单"未回填已决事项（预算上限、human-verification CLI→`autonomous-verify`、
   兼容迁移、fingerprint→Project Snapshot）；
5. `task-audit-architecture.md` L502：fingerprint 算法称"未定"，实际已由
   Project Snapshot 实现；
6. `audit-repair-loop.md` §30 L741-744：`blocker_type=human_rejected` 称
   "将来可能"，实际已实现；
7. `autonomous-langgraph-migration.md` §13：合并验收清单全未勾选，实际已完成。
Status: resolved（2026-08-25，0.2）。实际存在三份平行"待完成清单"
（task-audit-architecture.md §34、task-auditor-protocol.md §63、
requirement-state-and-evidence.md §37），已一并回填。仍保持 open 的
条目：JSON Schema 实现文件、Revision↔活跃 PLAN 调和（→D3）、
Skill/MCP 加载、外部可变引用冻结政策（→P3）。

### N3｜关键设计输入（缺口三相关，勿丢）
- PLAN 不携带 `requirement_revision_id`（autonomous_plan.py 仅 `repair_for`）；
- `requirement_bootstrap.py:82-90` 拒绝运行中再 bootstrap；
- `requirement-state-and-evidence.md` §31 开放项 5、`task-auditor-protocol.md`
  §63 条目 5、`task-audit-architecture.md` §34 条目 5 三处留白的
  "Revision↔活跃 PLAN 调和"是同一问题。
Status: 已并入 D3 设计输入

### N6｜2.1-A 范围修正：verification.py:1252 不在统一路由视野内
2.1 原清单把 `verification.py:1252` 的 `process_error` 列为裸奔
producer。实施时核实：该处位于 `verify_step`（legacy task_graph
管线的 dict 状态机），其 `failure_kind` 只流入旧式恢复/复核分支，
从不写入 `AutonomousState`；而分类器与 `decide_recovery_policy`
只读 `AutonomousState`，`FailureSignalProvenance` 也只挂在
`AutonomousState` 上。因此它不是本次"定位与恢复统一"的对象，
予以出界（legacy 管线整体属 P3 级遗留议题）。自主运行时内真正的
裸奔 producer 是诊断升级的两处 `development_blocked`
（autonomous_plan_runtime.py），已在 2.1-A 补齐。
Status: resolved（2026-08-25，2.1-A）

### N7｜2.1-D 范围裁决：detail/repair context 走视图层承载，不改持久化语义
计划原文要求 "HUMAN_REQUIRED detail 与修复上下文携带分类"。实施裁决：
(1) **不改持久化 detail 文本**——detail 是人读 prose，而定位所需的
结构化事实已由 `human_required_reason`（权威）+ `failure_signal_provenance`
（typed）持久化在状态里；状态报告已把 detail 与分类/证据信号/ provenance
并排呈现，改写持久化 prose 只增历史漂移、不增区分力。
(2) **不改 `RepairRequestDocument` schema**——`extra="forbid"` 冻结
schema，加字段属 schema 变更；其三种 blocker（confirmed_gap /
insufficient_evidence / human_rejected）按 §3.5 本就确定映射
PRODUCT_DEFECT，无歧义可消；分类字段留给 2.2 的 v2 discriminated
union 一并承载更干净。2.1-D 因此交付为：恢复视图（`HumanRecoveryStatus`）
携带 confidence/ambiguous/grounding signals/provenance，文本+JSON 报告
渲染之（为 2.3 诊断器提供现成的定位输入）。
Status: resolved（2026-08-25，2.1-D；若用户要求持久化层承载，另立子项）

### N8｜2.2 规模修正 + 天然判别缝（→ 2.2 / D5）
2.2 侦察实测修正原估"消费面约 20 文件 35+ 处"：`AutonomousState`
（autonomous_state.py:77-285，SCHEMA_VERSION=1，无跨字段 validator）共
**104 字段**、被 **56 文件**引用、**约 1,150 处**直接访问；其中约 40 字段
零读者（只写遥测：last_unhandled_stop、last_result、last_call_* 族、
orchestrator_pid、active_claude_executable、latest_request_*、
context_guard_triggered_at、7 个 liveness 字段、3 个 *_session_id 等）。
原估值只覆盖了语义路由/决策面。写入侧：26 个写入文件、约 70% 集中在 6 个
（autonomous_plan_runtime / autonomous_recovery / autonomous_invocation /
autonomous_completion_audit / cli / stage_runner）。持久化只有 4 个咽喉点：
`save_autonomous_state`（52 直接 + 12 经 handler 间接）、
`load_autonomous_state`（9 处）、autonomous_graph_store.py:46
（checkpoint 恢复）、checkpoint_serialization.py:46（registry）。
`human_required` 恰好 2 个写入点（canonical：human_required_escalation.py:99；
再升级：human_required_plan_revision_reentry.py:93）。15 处 `model_copy`
克隆-变更。status setter 分布：running 2 / paused 35 / completed 2 /
blocked 15 / waiting_input 4 / human_required 2。
由此得出两条设计输入：(1) 判别缝天然存在——escalation 载荷
（reason/detail/at + 5 个 source 快照）只经两条升级缝写入；
**但步骤 A 实施期复核发现其并非变体独占**：`_clear_human_required`
（audit_protocol_recovery.py:404）只清 reason/detail/at、保留 source
快照，legacy plan_blocked 检查点在 blocked 态保留
`human_required_reason`（human_required_plan_revision_reentry.py:324
读取）——故 v2 将其降级为持久历史块；`restore_human_required_source_state`
与干预恢复路径才是全清者。(2) `pending_input_type` 等共享字段在
blocked 等态亦合法携带（plan_revision_resolution.py:178-179），
同样归共享块。
§3 给出 split 目标（human_required→Failure Escalation 终态、
requirement_revision_required→Human Authorization Required、
human_decision_required→保留无运行时 setter），但**全文档无命名子状态清单**
——v2 形状由 2.2 冻结。钉住当前形状的测试：test_checkpoint_serialization
（model_dump 往返相等）、test_failure_classification.py:251/547-548、
test_human_recovery_status.py:160（逐字节相等）、
test_repair_runtime_routing、test_autonomous_stage_cli 原始
schema_version=1 dict（含 test_F41_old_state_without_new_fields :2960）、
test_progress_state_recovery.py:32 等；约 35 个测试文件直接构造
AutonomousState、48 处调用 save/load。
Status: resolved（2026-08-25，侦察）→ 落地方案见 D5

### N5｜2757 vs 2386 测试数差异（→ 0.3）
主账本 Phase H 记录 2757 full tests / mypy 152 source files，基线实测
2386 / 142。排查结论：差异 = 11 个未跟踪候选源码模块 + 11 个对应测试
文件（约 367 tests），属 Unified Event / event hooks / shadow 候选代码，
评估后删除、从未提交（`git log --all` 无记录；`__pycache__` .pyc 残留
编译于 2026-08-22 为证）。不是测试丢失或回归。主账本数字按历史快照
保留。
Status: resolved（2026-08-25，0.3）

### N4｜低优先独立开放项（→ P3 已收编）
审计级无进展检测、外部引用冻结政策、selective re-audit、LangGraph
复用/原生 interrupt/可观测性、operator 命令统一、context-guard 并发、
Skill/MCP 加载机制。
Status: 已收编入 P3

## 6. 关键事实速查（避免重复探索）

| 事实 | 位置 |
|---|---|
| 真实持久化状态模型 | 内存模型 `autonomous_state.py`（`AutonomousState`，非 `task_state.py`），104 字段平铺（13 个注释簇），无跨字段 validator（N8）。**2.2 后持久格式 = v2**（`autonomous_state_v2.py`：12 语义块 + 六值判别联合 + 升级历史块 + 3 条边界硬不变量）；读门双格式（v1 零迁移）、写门只出 v2；checkpoint/registry 仍序列化内存模型 |
| status 取值 | running/paused/completed/blocked/waiting_input/human_required |
| pending_input_type | stage_decision（默认）/plan_revision/requirement_verification |
| human_required_reason | 8 值：repair_limit_reached、audit_protocol_failed、verification_environment_unavailable、verification_infrastructure_unresolved、verification_recovery_state_invalid、requirement_revision_required、human_decision_required（无生产 writer）、development_blocked |
| 15 分钟默认 | `cli.py:2896`（`human_wait_minutes=15`）；deadline 算术 `human_input_runtime.py`。2.4 后：typed（合格）请求受 `PHASE_G_NORMALIZED_WAIT_MINUTES=30` 协议下限约束，legacy 严格保持原值 |
| 唯一 Decision 生产入口 | `STAGE_RESULT.json.human_request` → `_check_and_create_pending`（cli.py:1500）→ `create_pending_for_stage` |
| Phase G 门 | `human_request_semantics.py` `phase_g_timeout_eligible`，要求 `CONTROLLER_SEPARATED`。2.4 后：携带已验证 `typed_decision` 载荷的 `stage_decision` pending 投影 `CONTROLLER_SEPARATED` 过关；无载荷/旧形态仍 `UNPROVEN_LEGACY` |
| 诊断 attribution 产生者 | 2.3 后：受约束语义诊断器（`verification_failure_diagnoser.py`：仅 Read/Glob/Grep、封闭模式、失败闭合 UNRESOLVED）；缺省（不传 `semantic_diagnoser`）仍硬编码 `UNRESOLVED` 且逐字节不变；attribution→disposition 只经 Controller 映射 `map_verification_failure_diagnosis` |
| 诊断上限 | `MAX_VERIFICATION_FAILURE_DIAGNOSES = 2` |
| recovery_policy 输入 | `RecoveryPolicyContext`（recovery_policy.py:106-124）：无 failure_kind、无 FailureClass |
| typed route 被丢弃处 | `autonomous_routing.py:23-27` 只取 `.next_action` |
| Requirement 冻结 | `requirement_revision.py:917-1071`；活性指针 `requirements/active.json` |
| drift 检测 | `requirement_source_authority.py:170-239`，只看字节指纹不看 mtime/git |
| Authorization proposal | `human_authorization.py`：deadline/fallback 结构性 None，工件本身永无 apply 符号（apply 走独立人工缝，见下行） |
| Requirement apply 缝（2.5） | `requirement_revision_apply.py`（门序→冻结→原子翻 active→不可变 apply 记录→恢复路由态）+ CLI `autonomous-apply-requirements`（主锁 + 双门）；apply 历史 `requirement-revision-apply-history/{revision}.json`；rebind 惰性于 `resolve_vnext_audit_cycle` 休眠分支；PLAN 溯源章 `AutonomousPlanDocument.requirement_revision_id`（三物化缝：首调引导/修订批准/Repair 意图，`stamp_plan_requirement_provenance` 缺失/损坏指针永不阻断） |
| 状态字段消费面 | 实测约 56 文件 ~1,150 处（N8；原估"20 文件 35+ 处"只覆盖语义路由/决策面）；持久化 4 咽喉点：save（52+12）/load（9）/graph_store:46/checkpoint_serialization:46 |
| 迁移规则出处 | `docs/human-autonomy-boundary.md` §3（Split 目标）、§6（只增不改、分类先于路由） |

## 7. 工作日志

| 日期 | 摘要 |
|---|---|
| 2026-08-25 | 完成现状核实：六缺口全部确认，新发现 N1–N4，基线测试全绿（2386 passed）。计划建档。 |
| 2026-08-25 | 0.1 完成：定性 N1 为未完成实现（非死参数），按 `_escalate_verification_recovery` 模式修复 `_escalate_verification_failure_diagnosis`，新增 4 个集成测试。全量 2390 passed、ruff/mypy/diff --check 全过，零回归。已提交（3249de0）。 |
| 2026-08-25 | 0.2 完成：N2 全部 7 项文档漂移回填（8 文件），每条先机械核实代码/git 证据再写入；发现并覆盖第三份平行待完成清单（requirement-state-and-evidence.md §37）；langgraph 验收清单全部勾选并附证据（18db73a/tag/origin 核实）。门槛：2390 passed、ruff/mypy 全过、diff --check OK，零回归。已提交（27b1082）。 |
| 2026-08-25 | 0.3 完成：环境交接备注写入 §1.1（WSL 登录 shell 测试调用、safe.directory、收集基线）；2757 vs 2386 差异查明（N5：11 个未跟踪候选模块及其测试删除所致，非回归），主账本按历史快照保留。P0 全部完成。 |
| 2026-08-25 | **D1 定案**（用户拍板）：分类保持描述性、无转换权威；但作为 `decide_recovery_policy` 的路由输入按类分支，统一"定位与恢复"；UNKNOWN/歧义/weak 回退现行为。构成 recovery_policy.py 前言的显式行为变更批准。下一步：2.1 实施计划。 |
| 2026-08-25 | 2.1-A 完成：两处诊断升级 development_blocked 硬停挂上 `FailureSignalProvenance`（diagnosis_exhausted / diagnosis_history_invalid），升级 helper 增加可选 provenance 参数，escalation 测试钉住持久化内容；N6 范围修正登记。门槛全过，已提交（d067b96）。 |
| 2026-08-25 | 2.1-B 完成：分类器消费 provenance——快照新增 3 个投影字段（`from_mapping` 兼容 dict/model 两种 dump 形态）、新信号名 `failure_signal_provenance`、`_PROVENANCE_RULES` 冻结契约表（4 对窄化：3×CONTROL_PLANE、1×ENVIRONMENT；耗尽/未决归因 3 对只挂证据，绝不 PRODUCT_DEFECT）、`development_blocked` 升级与 `process_error`（含 error:<kind> 组合）两条窄化路径、信号种类不匹配忽略（fail closed）、冲突信号仍回退 UNKNOWN；cli `_status_failure_snapshot` 投影 provenance；契约表写入 failure-classification-map.md §3.6 并更新 §3.1/§3.3；新增 12 测试（含 exact-set 钉死契约表）。2402 passed、ruff/mypy 全过，已提交（9885351）。另登记环境修正：Windows cwd 在 Z:（WSL 树映射盘）时需 `MSYS_NO_PATHCONV=1` 防参数路径改写。 |
| 2026-08-25 | 2.1-C1 完成（用户裁决"先动确定的，3 个模糊先不动"，登记 D1a）：`RecoveryPolicyContext` 追加分类投影三字段（仅状态字段、无 I/O、可能比状态视图更粗——粗即回退）；`FAILURE_CLASS_ROUTE_MAP` 冻结常量落地（7 类→6 途径/权威，exact-set 测试钉死，权威与验证器规则互锁校验）；三个模糊 LEGACY 分支零迁移，全组合回归与新钉死测试共同保证决策输出逐字节不变。2405 passed、ruff/mypy/diff --check 全过。已提交（483f039）。C2（分支迁移）暂缓待逐分支拍板。 |
| 2026-08-25 | 2.1-D 完成：恢复视图携带完整定位事实——`HumanRecoveryStatus` 新增 confidence/ambiguous/grounding signals/provenance 视图字段（全部可选、冻结、extra=forbid），`build_human_recovery_status` 从分类与状态 provenance 填充（provenance 仅随当前失败呈现，防陈旧记录误导）；文本报告新增"Failure classification signals"与"Failure provenance"行，JSON `human_recovery` 同步携带，为 2.3 诊断器备好定位输入。N7 裁决：不改持久化 detail prose、不改 RepairRequest schema（理由见 N7）。2410 passed、ruff/mypy/diff --check 全过。已提交（3fc1769）。2.1 主线除 C2 外全部完成。 |
| 2026-08-25 | 2.1-C2 完成（用户逐分支拍板，登记 D1b；呈现格式裁决：英文精确标签在前、中文解释在后）：三个兼容分支按批准子集从 `FAILURE_CLASS_ROUTE_MAP` 命名途径——分支①（PENDING_STAGE_RETRY_COMPATIBILITY）确定性 `VERIFICATION_FAILURE`/`ENVIRONMENT_FAILURE` → `RETRY_CURRENT_EXECUTION`/CONTROLLER（`VERIFICATION_INFRASTRUCTURE` 刻意保留：规范途径 `VERIFICATION_REPAIR` 与重跑动作不吻合）；分支②（AMBIGUOUS_RECOVERY_COMPATIBILITY）休眠接线 `ENVIRONMENT_FAILURE` → `RETRY_CURRENT_EXECUTION`/CONTROLLER（可达结果均归 `UNKNOWN_FAILURE`，今天永不点火）；分支③（UNHANDLED_STATE）确定性 `CONTROL_PLANE_FAILURE` → `HUMAN_RESOLUTION`/HUMAN_REQUIRED（动作仍 `stop_unhandled` 硬停）。共同不变量：迁移纯投影——`next_action` 全状态空间不变（路由字段当前无消费方，`autonomous_routing` 只读 `.next_action`）；分类缺失/weak/ambiguous/UNKNOWN/未批准类一律保持逐字节 `LEGACY_COMPATIBILITY`；弱结果信号与确定性 failure_kind 冲突即回退 UNKNOWN（fail closed）。核实真实点火态：重试已授权 + `failure_kind=api_error/rate_limited` 且无弱结果信号冲突。测试：12 行类准入矩阵 + 4 组置信/歧义门 + 逐字节回退等价 + 分支②休眠钉死。2431 passed、ruff/mypy/diff --check 全过。已提交（7deb546）。**2.1（缺口四）全部完成。** |
| 2026-08-25 | **D2 定案**（用户拍板，三案对比后选 A）：Decision 权威证明采用 **capability-driven schema（能力驱动 schema）**——封闭决策类型注册表 + 封闭答案枚举 + 能力声明，结构性证明问题/所有答案/兜底保持用户自有语义；注册表外请求不可表达、fail-closed 改道无超时协议；旧自由文本 `stage_decision` 保留 `UNPROVEN_LEGACY` 祖父豁免（15 分钟不变），新 typed 请求投影 `CONTROLLER_SEPARATED` 进 Phase G 门。方案 B（目标保持验证器）判不可行（自由文本无机械语义证明）；方案 C（永久维持现状）否决。核实的事实基础：唯一 producer `_check_and_create_pending`（cli.py:1500）消费模型写的三字段（`STAGE_RESULT.json.human_request`），到期直接应用模型写的 fallback；`phase_g_timeout_eligible` 门（要求 `CONTROLLER_SEPARATED`）零通过、生产无消费方；边界文档 §3.3 先决条件要求证明"question、all answers、persisted fallback"。解锁 2.4 实施；`DecisionRequestState` 形状同时钉死供 2.2 v2。下一步：2.4 分步实施计划呈批。 |
| 2026-08-25 | **D2a 定案 + 2.4 四步批准**（用户拍板）：注册表初始内容取"三类示例起步"（implementation_strategy_choice / engineering_tradeoff / resource_allocation），五保持 + 逐类型约束的能力声明全部批准（登记 D2a）；四步实施计划（A schema/注册表 → B 验证缝 → C 答案接线 → D 门消费+超时归一化，每步全门禁+提交，legacy 逐字节不变）批准开工。 |
| 2026-08-25 | 2.4 Step A 完成：新增 `decision_capability.py`（D2a 冻结注册表：三类型、五保持、逐类型约束、`capability_v1` discriminator）；`stage_result.py` 严格接纳第二形态——`request_schema` 存在即走 typed 校验（注册类型、非空展示 question、非空闭合选项且 id/summary 非空唯一、兜底 ∈ 选项、拒绝旧字段混入），`TypedHumanRequest`/`TypedDecisionOption` 冻结数据类，序列化往返等价；非法形态走既有 `StageResultSchemaError` → `STAGE_RESULT_INVALID` fail-closed 路径；cli `_check_and_create_pending` 对 typed 请求保持惰性（返回 False，状态不变，无 pending 文件）——Step A 运行时恒等。测试：4 个注册表钉死 + 21 个形态/接缝测试。2456 passed、ruff/mypy/diff --check 全过。已提交（2103ef0）。 |
| 2026-08-25 | 2.4 Step B 完成：Controller 验证缝接通两种请求形态——`create_pending_for_stage` typed 分支重新校验注册表成员资格（缝不信任上游，绕过 schema 直构的未注册类型亦被拒），创建携带 `TypedDecisionPayload`（request_schema/kind/闭合选项集/兜底选项 id/`CONTROLLER_SEPARATED` 权威标记）的 pending；字段映射：`question`=展示文案、`fallback`=兜底选项 id（闭合集规范值）、`recommendation`=空（typed 形态无推荐字段）；`PendingHumanInput.typed_decision` 附加式扩展——旧记录缺省 None 照常读取、写入只在非 None 时追加于既有字段之后（legacy 序列化键集与顺序逐字节不变，双钉死测试）、读取侧严格校验（封闭键集/注册类型/非空闭合选项/兜底∈选项/权威标记，任何违背整份拒读，16 个变异拒读钉死）、`typed_decision` 仅限 `stage_decision` input_type；deadline 算术不变（归一化留待 Step D）。测试：接缝接线 + 持久层往返/幂等/冲突/逐字节不变 + 拒读矩阵。2482 passed、ruff/mypy/diff --check 全过。已提交（e448a25）。 |
| 2026-08-25 | 2.4 Step C 完成：封闭集答案与兜底应用——`autonomous-answer` 提交点即时拒绝集外回答（展示合法选项 id，不落盘）；`resolve_pending_input` 纵深防御再拒一次（集外 response 与过期回答同等清理、继续等待）；deadline 到期对 typed pending 显式应用创建时登记的 `fallback_option_id`（`source="fallback"`），决议工件携带选项 id + source；legacy 自由文本答案与自由文本兜底逐字节不变。测试：3 个 CLI 提交缝（合格 id/集外拒绝/legacy 自由文本照旧）+ 4 个决议缝（集内采纳/集外纵深拒绝后兜底/typed 兜底/legacy 兜底回归）。2489 passed、ruff/mypy/diff --check 全过。已提交（68e871c）。 |
| 2026-08-25 | 2.4 Step D 完成 + **2.4（缺口二）全部完成**：`project_human_request` 对携带已验证 `typed_decision` 载荷的 `stage_decision` pending 投影 `CONTROLLER_SEPARATED`——冻结门 `phase_g_timeout_eligible` 首次有合格者；无 pending 记录时无事实可证、保持 `UNPROVEN_LEGACY`；legacy 投影逐字节不变。超时归一化落地为**合格请求的协议下限**：`PHASE_G_NORMALIZED_WAIT_MINUTES=30`，更短的等待抬到下限（错误方向偏向给人更多时间）、操作者更长的显式值生效、legacy 严格保持 `created_at + human_wait_minutes`（15/5/45 参数化双向钉死）；数字不扩大资格范围（准入仍是封闭注册表成员资格）。测试：2 个投影/门 + 6 个归一化参数化。2497 passed、ruff/mypy/diff --check 全过。已提交（55c37de）。文档回填：边界文档（§3 机制表、投影段、§3.3 权威证明段、§4.2 TARGET 落地、§7 非目标措辞）、主账本（Phase G 行 + addendum）。 |
| 2026-08-25 | **D4 裁决 + 2.3（缺口五）完成**：诊断器机制三案对比后拍板方案 B（见 D4：否决规则——模糊区误判即自动路由；否决"交给开发模型"——违反 Controller 独占记账/路由裁决、裁判即被裁判、最坏情形无上界）。新增 `verification_failure_diagnoser.py`（受约束语义诊断器：机械只读、封闭模式、失败闭合）与 30 个测试；`_diagnose_executed_verification_failure`/`apply_plan_progress` 增可选 `semantic_diagnoser` 缝（缺省逐字节不变），幂等复用前置于调用，两处 CLI 缝接线，Controller 映射与证据所有权不变；另修正 `test_autonomous_stage_cli.py` 假脚本以应答诊断调用并升级断言（诊断不计入 Development 调用、持久诊断记录被钉死）。2527 passed（2497+30）、ruff/mypy/diff --check 全过。已提交（9ec0002）。文档回填：本文件基线链、2.3 条目、缺口五行、D4 登记、§6 诊断事实行更新。 |
| 2026-08-25 | **D3 定案**（用户拍板四项子裁决，见决策登记）：apply 采用专用 CLI 命令（仅 `requirement_revision_required` 硬停态可用）+ 显式完整源集 + 保留 PLAN 审计复核 + 溯源字段。侦察确认：proposal 工件唯一 writer 为 drift guard（14 处 seam 全部复检）、全库无 approve/apply；rebind 基建大多现成——`resolve_vnext_audit_cycle` 已有"revision 变化→新 audit cycle"休眠分支、§30.1/§30.2 与三元绑定机械隔离旧证据、`plan_revision` 协议可复用为调和出口；今日逃生路径仅"恢复源字节+intervene"（作废变更）或弃船重启。缺口三设计闭环，解锁 2.5（排序仍在 2.2 之后）；2.2 的三个形状依赖（D1/D2/D3）至此全部定案。下一步：2.2 v2 实施计划。 |
| 2026-08-25 | **2.2 侦察完成 + D5 拍板**（用户选"只改档案格式和门"）：规模修正登记（N8：104 字段/56 文件/~1,150 处，原估严重低估；4 个持久化咽喉点；human_required 恰好 2 个写入点；escalation 载荷存在天然判别缝）。D5 落地定位：v2 = 权威持久格式，唯一读/写门做跨字段不变量验证；内存模型与访问点基本不动；五步走（A 形状冻结→B 读门→C 写门→D 不变量硬化→E 文档回填与平铺退休政策），每步全门禁 + 提交。§6 规则一（旧档案零迁移）与规则二（旧值可作历史读取）由双格式读门承载。下一步：步骤 A 实施。 |
| 2026-08-25 | 2.2 步骤 A 完成：`autonomous_state_v2.py` 形状冻结——12 语义块 + 以 `status` 为判别键的六值封闭联合 + `HumanRequiredEscalationRecord` 持久历史块 + 无损往返转换器；硬不变量 human_required ⟹ reason 非 None。实施期复核推翻"载荷结构互斥"假设（两个反例：`_clear_human_required` 保留 source 快照；legacy blocked 检查点保留 reason——见 D5/N8 更正）。22 个钉死测试：顶层/块字段集合冻结、105 字段落点登记表逐一覆盖、判别词表封闭、未知态拒绝、不变量、顶层与块级 extra 拒绝、冻结、五形状语料无损往返（含残留与 legacy 形状）、JSON 往返、生产 writer（`enter_human_required`）产物往返、语料全字段非默认覆盖证明。零运行时变更（读/写门仍是 v1）。2549 passed（2527+22）、ruff/mypy（145 文件）/diff --check 全过。已提交（e4cae1e）。 |
| 2026-08-25 | 2.2 步骤 B 完成：读门按 `schema_version` 分派——v1（含缺省键旧档案）逐字节不变、v2 经 `AutonomousStateV2` 边界验证（fail-closed）后 `state_from_v2` 还原、未知版本拒绝静默解释；顶层块改为必需（缺块即损坏）；局部导入化解反向模块依赖。10 测试（v2 读入还原、v1 写读不变、无版本号旧载荷回填、五种非法形状拒读、缺文件 None）。2559 passed。已提交（100fb00）。 |
| 2026-08-25 | 2.2 步骤 C 完成：写门落盘前经 `state_to_v2` 投影 + 边界验证，非法组合无法落盘。on-disk 固件实测仅 4 处触线并全部显式更新（远小于侦察最坏估计）：test_autonomous（resume 前态 8 键 → lifecycle/failure/invocation 嵌套 + schema_version=2 钉）、test_autonomous_lifecycle_continuation（持久 checkpoint 4 键 → plan/handoff 嵌套）、test_stage_attempt_budget（重试标记 → handoff 嵌套）、步骤 B loader 测试改造为写门契约 + 新增"裸构造 human_required 无 reason 拒写且零落盘"测试。2560 passed。已提交（643e131）。 |
| 2026-08-25 | 2.2 步骤 D 完成：硬化两条可证安全不变量——(2) `verification_recovery_episode_id` 非 None ⟹ `verification_recovery_required`（4 处 producer 成对写/清，无单侧写者）；(3) `pending_human_verification_cycle` 非 None ⟹ `pending_input_type="requirement_verification"`（唯一非 None producer 同置、恢复路径同源成对还原、其余写者一律 None；13 处固件逐一核实成对）。审计否决两条：`active_call=False ⟹ pid None`（反例 enter_human_required:114 只清旗标）与反向蕴含（置位先于 episode 分配合法、legacy blocked 携带升级历史合法）。3 测试。2563 passed。已提交（da02531）。 |
| 2026-08-25 | **2.2（缺口六）全部完成**（步骤 E）：文档回填——基线链 2563、2.2 条目 done（A e4cae1e/B 100fb00/C 643e131/D da02531）、缺口六行已解决、§6 状态模型事实行更新（内存平铺 + 持久 v2 双模型并存）、平铺退休政策入 P3 3.8（语义簇按需迁移、机械遥测保持平铺、整体淘汰非目标）。2.5（按 D3 实施 apply）成为下一主线项。 |
| 2026-08-25 | 2.5 步骤 A 完成：核心 apply 机制——新模块 `requirement_revision_apply.py`。门序先于任何持久变更（宏状态/原因/升级前快照可恢复性/active 指针）；复用 `create_requirement_revision` + `activate_requirement_revision`（先完整性校验后原子翻 `active.json`）；独立不可变 apply 记录 `requirement-revision-apply-history/{revision}.json`（同内容幂等、异内容冲突、按结果 revision 命名）；`restore_human_required_source_state` 恢复升级前路由态；proposal 保持 PENDING 为历史证据、历史不重写。11 测试（翻转+记录+恢复、无 proposal 路径、五种拒态无痕、无效源集无半翻、记录幂等/冲突、两次 apply 历史排序、apply 后漂移守卫放行）。已提交（e62fd9f）。 |
| 2026-08-25 | 2.5 步骤 B 完成：CLI 缝 `autonomous-apply-requirements`（子裁决①/②落地）——Controller 主锁、双门（`human_required` + `requirement_revision_required`）、显式完整源集（`--requirement-file/--requirement-reference`，≥1 必需、与 bootstrap 同形）、`require_clean=False`（漂移预期内）、成功输出新指针 + "Run autonomous-resume to continue."、`--json` 形态；错误英文、退出码 2/0 与既有命令一致。10 测试（含锁占用、成功后二次调用拒态、非法契约、缺失任务）。已提交（57dcc1d）。 |
| 2026-08-25 | 2.5 步骤 C 完成：惰性 rebind 端到端证明（子裁决③）——`resolve_vnext_audit_cycle` 休眠分支（此前生产不可达：active.json 唯一生产 writer 是一次性 bootstrap）在 apply 后首次真实点火：新 audit cycle（REQREV-000002 + 新 snapshot + cycle-002）、Requirement State 全 pending 重建并覆盖磁盘、PLAN 逐字节不动、旧 audit-context/旧证据留 cycle-001（§30.1/§30.2）、新 cycle 无继承证据。1 测试。已提交（28a3eb6）。2585 passed。 |
| 2026-08-25 | 2.5 步骤 D 完成：PLAN 溯源盖章（子裁决④）——`AutonomousPlanDocument.requirement_revision_id`（可选、pattern 钉死、legacy None、字节级向后兼容）；`stamp_plan_requirement_provenance`（audit_runtime：指针只读、缺失/损坏/schema 非法一律原样返回——溯源永不阻断）；三个物化缝接线且盖章前置于审计记录与 digest（`apply_plan_progress` 首调引导、`apply_plan_revision_resolution` 批准分支、`create_repair_plan_application_intent` 归一化后重建 proposal），保持 finalize 全模型等值与 `resulting_plan == proposed_plan` + digest 一致。12 测试（助手四分支 + 刷新旧章、schema 兼容、三缝 ×（vNext/legacy））。2597 passed。已提交（e96b71d）。 |
| 2026-08-25 | **2.5（缺口三）全部完成**（步骤 E）：文档回填——边界文档 §3.5 "Deliberate remaining boundary" 改为已解决（D3 人工 apply 缝全描述）；主账本缺口清单第 1 项标记已解决（含四项子裁决落点与提交链）+ Phase F 历史段加注（不改写历史表述）；本档案 2.5 条目 done（A e62fd9f/B 57dcc1d/C 28a3eb6/D e96b71d）、缺口三行已解决、基线链 2597、D3 状态 → implemented、§6 增 apply 缝事实行。至此六缺口全部解决（一/四经 2.1、二经 2.4、三经 2.5、五经 2.3、六经 2.2）。 |
| 2026-08-26 | **P3 backlog 逐项侦察 + 用户裁决第一批**。侦察（并行 4 路 + 内联）：3.1 缺基准数据（§41 明说后做）；3.2 代码对 URL 零处理、四份文档留白、协议留 `kind:"url"` 形态位；3.3 `RepairRequestPolicy` 机械锁死 full re-audit、`audit_mode` 仅协议保留位；3.4 三子项全被迁移文档自身门槛卡住（LangGraph 现状 = 每步"路由→七选一→END"薄基石、权威在 Controller、checkpoint 写多读少）；3.5 四命令锁/门/模型差异全是刻意设计、§14 定性可选方向；3.6 监控器 tail shim 全局共享 NDJSON、解析字段无客户端标识；3.7 两份 Implementation ruling 待起草（§64 项 7/11）；3.8 纯政策。**用户裁决**：3.2 保守不定权、3.5 不动、3.1/3.3/3.8 登记关闭、3.7 起草呈审、3.4/3.6 看完事实核查再定。 |
| 2026-08-26 | **3.2 完成 + 四项登记关闭**：URL 保守不定权政策定案（永不抓取/冻结/指纹/漂移；权威只在冻结仓库文件；URL 内容永不作已验证证据）——回填协议 §10 + 四处开放清单；顺带回填 task-auditor-protocol §63 第 5 项（PLAN 调和，2.5/D3 已解决）。3.1（维持 deferred：无基准数据）、3.3（维持锁死：放开需改审计信任语义）、3.5（不动：刻意设计 + 可选方向）、3.8（纯政策确认）登记关闭。3.7 两份 ruling 草案呈用户待审。全程纯文档，无代码变更，基线 2597 不变。 |
| 2026-08-26 | **第二批裁决落地**：3.7 两份 ruling 获批准并回填（audit-repair-loop §64 项 7/11 全文 + 三处紧凑版指针）。3.4 用户裁决搁置（待 LangGraph 后续专项讨论）。3.6 用户裁决转通用化改造项（shim 是 NVIDIA API 专属处置层、现模型 API 不走它 → 实际流程无监控信号；改造为 provider 无关机制）——侦察完成：`ClaudeRunResult` 已从四路结果构造路径解析 `input_tokens`/`cache_read_input_tokens`/`cache_creation_input_tokens`；`BudgetTracker.record` 只做累计（非 context size）；stream-json 事件经 `stream_event_callback` 已逐事件可达（运行中可观测）；监控器经 `runtime.create_context_monitor` + `_process_monitor` 轮询接入。设计呈批后再动代码。全程纯文档，基线 2597 不变。 |
| 2026-08-26 | **3.6 阈值调研与裁决**：用户点名调研行业阈值（记忆中的"Codex 28k"）。一手核实（curl 直取源码/源码级检索）：Codex CLI `compact.rs` `COMPACT_USER_MESSAGE_MAX_TOKENS = 20_000`、fallback 模型元数据 `context_window: 272_000` × `effective_context_window_percent: 95`、社区实测约 94.7%（244,800/258,400）触发 auto-compact、`model_auto_compact_token_limit` 可配（默认约 90%）——"28k"在现行源码中不可验证，最接近的确认常数是 20k 上限与 10–15% 余量。Claude Code 内部 compaction 约 80%（旧，~147k/200k）至 83%（新，~167k）。结论：业界共识是"窗口百分比 + 末轮余量"而非固定值。呈批方案获用户批准：percentage-of-window 可配置——window 默认 200,000、warning 70%（140,000）、hard 85%（170,000，留 15% 余量）；rotation 类交接定位在 70–85% 早区段（反复 compaction 降解质量，而 Codex 式 90–95% 是最后手段）。 |
| 2026-08-26 | **3.6（context-guard 通用化）全部完成**：四步实施，每步全门禁 + 提交。**A**（889be8f）`context_guard.py` 通用原语：`extract_context_usage` 接受三形态逐请求 usage 事件（`assistant.message.usage`、包装 `stream_event`→`message_start`、平铺 `message_start`），拒绝累计 `result` 与畸形/负值/布尔；`UsageContextMonitor`（`threading.Lock`、每个新 snapshot 恰服务一次、级别由 token 阈值判定、`utc_now_iso` 可注入）；`ContextGuardConfig` 增三 token 阈值字段（`warning < hard` validator），解除 enabled→metrics_file 强制。**B**（05861d6）状态双模型：平铺 `AutonomousState` 7 新字段（3 配置 + 4 逐请求 token 遥测）镜像进 `ContextGuardBlock` + 双向投影 + frozen-shape 钉显式更新（旧档案经默认值可读）。**C**（f2d039f）CLI 源切换：新三 token flag（help 注明 70%/85% of 200k）；`--context-metrics-file` 语义改为 shim 源 opt-in；**删除 `_default_context_metrics_file()`**——resume 不再静默代入 shim 默认路径（无文件 = usage 源）；status 输出源感知（usage 源展示 token 阈值/窗口/逐请求 token，shim 源保持字节行）。**D**（e265042）stream 接线：`_on_stream_event` 将逐事件 usage 喂给 usage monitor；`_process_monitor` 按 `total_context_tokens` 分支写 token 遥测、签名含 token 维度、hard-limit 错误消息按源措辞；E2E 测试钉死全链（fake claude 单条 assistant usage → hard_limit → paused → rotation → fresh finalizer，metrics_file None、字节遥测全 None）。**E**：PROTOCOL.md §8.2 重写为 two-source 设计（默认源归因天然成立、专用流 caveat 收窄至 opt-in shim 源、阈值行为两源同一）。不变量全保：fail-open、shim byte 路径原样（显式 metrics-file E2E 仍绿）、2607 passed（2597+10）、ruff/mypy（146 文件）/diff --check 全过。 |
| 2026-08-26 | **3.4 LangGraph 专项启动 + 全面调研归档**：用户裁决"去边缘化"专项开始。全面代码级侦察（两代生产用法、薄星形拓扑、每步重建/重编译/重 invoke、checkpoint 写而不读、人工边界走文件协议、图级可观测性零暴露）→ 呈全景交互图 → 用户要求逐项盘点缺口/重复/价值/代价 → A·B·C 三组评估呈批。**用户裁决：落 A 组四项（A1 转移历史 / A2 拓扑权威图 / A3 checkpoint 诊断 / A4 节点观测），B/C 组归档**（动因：面试/评审必问"用了哪些、其余为何不用、你的实现更好吗"，调研须永久保留免重复侦察）。归档落地为新永久档案 `docs/langgraph-capability-assessment.md`（含答辩材料与重开触发条件）；既有冻结裁决（迁移原则 / Phase 3E / §12 门槛）全部维持。 |
| 2026-08-26 | **3.4-A1 完成**（8b40f24）：控制步转移历史。新模块 `graph_transition_history.py`——任务目录工件 `graph-transition-history.ndjson`，每个持久化图控制步一条记录（sequence 跨进程续号、next_action、loop_directive、stages_started、步后宏状态、耗时），上限 500 条裁旧留新；写入 fail-open（观测永不阻断生命周期）、逐行解析 fail-closed（坏行跳过不传染）。记录点在 `run_autonomous_lifecycle` 唯一生产驱动层（start/resume 同一入口，`clock`/`transition_recorder` 可注入）；`autonomous-status` 文本与 JSON 呈现最近 20 条 + 总数。设计刻意不动状态模型（不触 v2 frozen shape、3.8 机械遥测政策）。14 新测试（模块 11：往返/续号/裁剪/坏行/不可写路径 fail-open/负耗时钳零等；集成 3：no-progress 三步续号单调、break 记录、注入式 recorder 断言耗时）。2621 passed、ruff/mypy（147 文件）/diff --check 全过。 |
| 2026-08-26 | **3.4-A2 完成**（50fc4bb）：图拓扑权威图。`autonomous_graph.autonomous_graph_mermaid()` 直接渲染编译后的生产图（`draw_mermaid()`，无 checkpointer——拓扑与持久层无关），图与文档同一来源、漂移即失败。`tests/test_autonomous_graph_topology.py` 三重钉死：① mermaid 精确 pin（拓扑变更必须有意更新）；② 薄星形结构不变量（决策节点唯一入口来自 START、七个动作节点全部只指向 END、无回边、条件路由恰好覆盖七动作）——独立于渲染格式的语义防线；③ 档案同步（调研档案 §1.2 `A2-TOPOLOGY-PIN` 标记块必须与实时渲染逐字节一致，禁手工修改）。闲置清单"拓扑可视化"行翻正。2624 passed、ruff/mypy/diff --check 全过。 |
| 2026-08-26 | **3.4-A3 完成**（d4e0ff7）：checkpoint 只读诊断入口。store 层 `inspect_autonomous_graph_checkpoints` 成为 checkpoint 数据库的唯一许可读路径（此前生产零读者）：`get_state_history` 计数 + 最新快照经既有 `_validated_graph_state` fail-closed 重校验 + task_id==thread_id 守卫。新命令 `autonomous-graph-status`（`--task-id/--state-root/--json`，与 `autonomous-status` 同族）：报告数据库存在性、计数、最新 checkpoint（status/next_action/reached_node/loop_directive/stages_started）、权威状态对照与**提示性**一致性结论（不一致不报错、不改退出码——checkpoint 是诊断证据，`autonomous-state.json` 才是权威，Phase 3E 原样维持）。只读契约钉死：无锁、无写、不调模型、输出永不进路由。闲置能力 `get_state_history` 翻正；B2"续跑"诉求转化为"可查证诊断"。8 测试（store 三 + CLI 五：一致/漂移提示/缺库/JSON/未知任务退出码 2）。2632 passed、ruff/mypy/diff --check 全过。 |
| 2026-08-26 | **3.4-A4 完成，A 组四项全部收官**（07acece）：节点级耗时观测。全部八个图节点（决策 + 七动作）经 `_measure_node` 闭包测量墙钟耗时，写入图状态新字段 `node_duration_seconds`（`NotRequired`——旧 checkpoint 零迁移仍可校验）；生命周期把它持久进每条转移记录（A1 工件 schema 演进：旧行缺键解析为 None、坏值整行拒绝，向后兼容钉死）；`autonomous-status` 同屏呈现 `step=`（整步）与 `node=`（节点）双维度——二者之差即单控制步基础设施开销（路由 + checkpointer 重建 + 序列化），正是 §12 门槛要求先有性能数据、再谈任何运行时复用优化的那份数据。实施细节：埋点放闭包体内而非高阶包装——langgraph `add_node` 的 mypy overload 推断只接受局部函数定义。3 新测试（图级直测 + 旧行兼容 + 坏值拒绝）；既有集成测试全部升级为断言节点耗时非空。2635 passed、ruff/mypy（147 文件）/diff --check 全过。至此 A1 8b40f24 / A2 50fc4bb / A3 d4e0ff7 / A4 07acece，B/C 组维持归档。 |
| 2026-08-26 | **积压完成核实**（用户提问，逐项对照本档案而非凭记忆）：①已完成——P0 三项、P1 全部决策、P2 六缺口全链（2.1–2.5）、3.4 A 组四项，基线 2635、树干净；②裁决关闭——3.1 维持 deferred（等基准数据、重开触发条件在案）、3.3 维持锁死、3.5 不动、3.8 纯政策、3.4 B/C 组归档不实施（理由与重开条件见 `docs/langgraph-capability-assessment.md` §3/§6）；③遗留两条：B3 原生 `interrupt()` 明确"若未来呈批为单独后续项"（门槛未过，非欠账）；§1 基线快照"主账本 Phase G authority-boundary blocked"系 2026-08-25 建计划时历史快照——两个 authority-boundary 缺口已分别由 2.4（Phase G timeout 归一化，D2/D2a）与 2.5（Authorization 通用 apply，D3）解决，主账本收口记录与 addendum 已如实回填。结论：本后续计划积压 100% 清账，无下落不明悬置项。 |
| 2026-08-26 | **回到真实 R2 任务：断点定位 + 禁区解除裁决**。只读侦察定位 `delta-loot-simulator-qwen38-vnext-e2e-r2` 断点：`paused` / `verification_rejected`（2026-08-20T06:15Z，PLAN revision 14，41/45 stages）——性质为**协议级卡壳而非产品失败**：records closure 把含管道命令（`grep -n '^### ' docs/agent/DECISIONS.md \| tail -1`）写入 STAGE_RESULT.json 验证命令，外部验证执行器禁 shell operators 守卫 exit 126 fail-fast 整体判 rejected（全程 78 微秒、零实际检查）；实体工作与三项记录收尾均已在树中（含人工批准的 plan revision 13→14），无未答人工决策、无活动调用、无残留进程。路由语义：`verification_rejected` ∈ `SAME_STAGE_RETRY_RESULTS` → 同阶段 development 重试（不消耗全局 `max_stages`），重试会话携 `last_error` 启动；attempt budget 若判尽则安全重升级 HUMAN_REQUIRED（fail-closed）。**用户裁决**：解除主账本禁区"不得 resume/intervene 真实 R2 任务"限制（限本次恢复；状态目录由系统自身经 CLI 写入）；运行方式为**用户自行在 WSL 执行** `autonomous-resume --task-id delta-loot-simulator-qwen38-vnext-e2e-r2 --continuous --human-wait-minutes 30`（附 `--human-diagnosis` 说明管道卡壳根因，非权威输入），我方仅交付命令、不触碰状态目录与 R2 仓库。 |
| 2026-08-27 | **未来定位总设计归档**：新增 `docs/architecture/harness-neutral-task-pack-roadmap.md`，归档三段式路线——A 去 Claude 硬绑定（Backend Port / ClaudeBackend / ScriptedBackend / contract tests / 历史恢复），B Task Pack SDK（LegacyTaskPack、schema、约束、失败、验证、恢复与回滚），C Conformance & Fault Lab，并登记两个参考 Pack 与第二个真实 Harness 的完成门。明确 Claude Skill/Hook/MCP 可以实现同类能力，差异只在统一、可移植、可版本化、可测试的任务合同；同时冻结 `implemented/validated/designed/planned` 对外口径。本次为纯文档归档，不宣称新增运行能力。 |
| 2026-08-27 | **Track A0 完成（纯侦察与文档，零运行时变更）**：逐符号 Claude/Anthropic/ModelArts 耦合清单交付 `docs/architecture/harness-backend-coupling-inventory.md`——147 个生产模块中 42 个含匹配，全部检查并分类（24 个含架构耦合，登记 C1–C17：owner/阶段/风险/保护测试；含 `verification.py` 同名碰撞等假阳性剔除；ModelArts 五错误码仅存于 `claude_runner.py:185-201`）；91 个测试文件属兼容资产。边界裁决交付 `docs/architecture/ADR-0001-harness-backend-boundary.md`（同步 v0 端口、四类规范化增量事件、opaque `HarnessSessionRef`、fail-closed 版本/Backend 校验、追加式状态三元组、明确语义损失清单）。实施计划交付 `docs/tasks/harness_backend_a1_a4_implementation_plan.md`（A1 类型 → A2 ClaudeBackend 行为等价 → A3 状态兼容/幂等重放 → A4 ScriptedBackend+contract tests+静态 import guard；每阶段入口/出口门 + `uv run pytest -q`/`ruff check .`/`mypy src`/`git diff --check` 全门禁 + 回滚点；C1–C17 追溯矩阵 + 风险登记）。A0 修正路线图两处假设：v0 必须同步（非 §5.2 草案的 async）；不能 outcome-only（progress/context 监控依赖逐事件事实）。验证：`git diff --check` 通过、diff 仅含 5 个许可文档文件、三份交付物非空且无 TODO/TBD 占位、`grep -rilE 'claude\|anthropic\|modelarts' --include='*.py' src` 的 42 文件全部在清单中。A1–A4 维持 `planned`，未实施。 |
| 2026-08-27 | **A0 复审修正（评审 blocking 项，仅改五份许可文档）**：① 操作模型统一为单一同步 `invoke(request) -> outcome`——请求携带 prompt/options/`call_kind`/稳定 `invocation_id`/可选前置 `HarnessSessionRef`，会话创建与执行合一，`call_kind` 移到请求侧，`HarnessSessionRef` 纯 opaque（ADR §2.1，清单 §5.4 同步）；② 取消改为面向活动调用（`cancel(invocation_id)`，幂等可观测），保留 SIGTERM-drain 证据（ADR §2.3）；③ `FailureKind` 迁移方向统一：定义移入 `harness_backend.py`、`claude_runner.py` import/re-export，删除"A1 禁改 claude_runner"的矛盾规则，等价性以既有分类套件为 oracle（ADR §2.2、计划 A1）；④ 幂等记账更正：真实 provider/API 重试每次照计，仅同一调用尝试的重复投递/重放只生效一次，删除"BudgetTracker 已如此"的不实表述（ADR §2.3、计划 A3）；⑤ 不兼容 Backend 定案为调用前确定性 `BackendCompatibilityError`：状态字节不变、任务保持 paused、不复用无关 HUMAN_REQUIRED reason（ADR §2.6、计划 A3，测试文件为新）；⑥ 删除不存在的 `check.sh` 表述；`tests/test_autonomous_state_v2.py`（不存在）替换为实际钉形/加载测试（`test_checkpoint_serialization.py`、`test_autonomous_stage_cli.py` 含 `test_F41_old_state_without_new_fields`、`test_progress_state_recovery.py` 等，均已核实存在）；⑦ 新增唯一 Backend 组合根 `backends/registry.py`（新）为仅许可导入具体适配器的模块，import guard 不再宽免 `cli.py`/`autonomous_runtime.py`（ADR §2.5、计划 A2/A4）；⑧ 必需能力缺失 fail-closed 与可选观测（environment probe）fail-open 明确二分（ADR §2.2/§4）。新增引用路径已复核存在，规划新路径均标注 new。验证：`git diff --check` 通过，变更仍限于同五份文档。 |
| 2026-08-27 | **A0 第二轮收窄修正（六项裁决，仅改同五份文档）**：① 能力检查改为**请求门控**——全新 invoke 不要求 `session_resume`，携带前置 ref 才要求；structured-output schema/事件观察者/effort/权限策略各自触发对应能力检查（ADR §2.2、计划 A1）；② 删除 `cancel_observable` 可选观测——规范化幂等 `cancel` 与 `CancellationResult` 对所有 Backend 必备，唯一可选观测只剩 `environment_probe`（ADR §2.1/§2.2）；③ `UnsupportedCapability` 定案为**调用前异常**：无进程启动、无状态变更、无 usage、无 outcome；`ExecutionStatus` 移除 `unsupported` 值（ADR §2.2、计划 A1/A4）；④ `Usage` 为**每次 provider 尝试的不可变计量**，与 Controller 累计账本 `BudgetUsage`（budget.py）明确区分，不再作 alias；`BackendFailure.provider` 为中性字符串、由 ClaudeBackend 置 `"claude"`（ADR §2.2、计划 A1）；⑤ 路线图 §5.2 的 async `start/execute/resume/cancel` 最小接口草案在原处醒目标注 **SUPERSEDED by ADR-0001**（§0.1 与清单 §5.1 同步指向）；⑥ `BackendCompatibilityError` 语义收敛为"持久化状态与状态文件字节原样不动"——不再宣称任务"保持 paused"或发生任何转换（ADR §2.6、计划 A3；更正上一行⑤中"任务保持 paused"的表述）。前轮全部修正保留。验证：`git diff --check` 通过，变更仍限于同五份文档。 |
| 2026-08-27 | **A1 评审修正（attempt 级 invoke 裁决，ADR-0001 新增 §2.7，仅改类型、文档与测试，无 A2 实现）**：① 一次 `HarnessBackend.invoke` = 恰好一次 Backend 执行尝试（对 Claude 为一次 CLI 进程调用，内部 api_retry 不另增 attempt_ordinal）——逻辑调用复用稳定 `invocation_id`，重试自 1 递增 `attempt_ordinal`；`ExecutionOutcome.usage`/`ArtifactRef` 仅描述该次尝试；② 预算检查、重试策略/调度、用量聚合、重放去重归 Controller——A2 将 `BudgetedClaudeRunner` 的预算检查与瞬时重试循环改造为围绕 port 的中性 Controller 侧 invoker，`transient_api_retry` 留在 core，适配器不得在 invoke 内隐藏重试（logged 单次执行可留 Claude 适配器内）；③ 预算拒绝不触发 invoke、不产生 Usage；每次返回的 Usage 恰记一次，`(invocation_id, attempt_ordinal)` 重复投递仅记重放证据（A3 重放身份由 turn ordinal 更正，ADR §2.3/计划 §3 同步改写）；④ A1 类型补正：`InvocationRequest` 增 `attempt_ordinal`（≥1）、`process_monitor_interval_seconds`（默认 1.0、必须为正，保住 watchdog 节拍）、`call_kind` 改为可扩展非空 Controller 角色串（autonomous 与 `plan_task`/`review_step` 等 legacy 角色，Backend 只透传不解释）、中性 artifact/log 上下文（`task_id`/`operation_name` 取代 node_name/`metadata`）；`BackendCapabilities` 增声明 `provider_options` 名称（未声明名调用前失败，effort 另要求值属 `effort_levels`）与 `tool_controls`（非空 allowed_tools 或任何非 None available_tools 触发；permission_mode/safe_mode 检查独立保留）；构造期 fail-closed 校验（非空 invocation_id/prompt/call_kind、attempt_ordinal≥1、正 max_turns、可选正 timeout、正 monitor 间隔）。每尝试 Usage/单数 outcome/调用级 cancel/唯一可选观测 environment_probe/FailureKind 同一对象迁移均保持。同步修订：ADR §2.1/§2.2/§2.3/§2.5/§4 原位更正 + 新增 §2.7；计划 A1 词汇表、A2 invoker 裁决、A3 重放身份、C9/C10/C14 追溯行；清单 C10/C11/C14 target-owner 更正（roadmap 无相悖规范性语句，未改）。测试：`tests/test_harness_backend_types.py` 重钉（可扩展角色、14 组畸形输入 fail-closed、tool_controls/provider-option 两级门控、attempt 身份递增、artifact 上下文、8 能力缺失序）。验证：聚焦 107 passed（含未改动的 `test_failure_classification.py` oracle）；全门禁 `uv run pytest -q` 2707 passed、`ruff check .` 通过、`mypy src` 148 文件零错、`git diff --check` 通过。A1 维持 `planned` 待 Codex 验收；生产代码唯一改动仍是 `claude_runner.py` 的机械 FailureKind 迁移；本行随 A1 验收提交。 |
| 2026-08-27 | **A2 实现并通过（ClaudeBackend 落于中性 port 之后，行为等价；A3/A4 未动）**：① 机械迁移（`git mv` 保史）——`claude_runner.py` → `backends/claude/process.py`（ModelArts/限流映射抽出 `backends/claude/errors.py`，`classify_error_text_failure`/`extract_provider_code` 复用原词表与正则，`context_limit` 永不瞬时）、`logged_claude_runner.py` → `backends/claude/logged_claude_runner.py`（新增 `run_with_artifacts` 返回 events 路径，`run` 两元组签名不变）、`effort.py` → `backends/claude/effort.py`；新增 `backends/claude/backend.py`（`ClaudeBackend`：请求门控 `ensure_request_supported` 调用前失败、attempt 级 `invoke` 映射 `InvocationOutcome`——status=completed⟺原 success、`BackendFailure` 携 provider_code/terminal_reason/subtype/stderr_excerpt、`Usage`/`ArtifactRef`/opaque `HarnessSessionRef`、raw_payload=原结果 dump+failure_kind；幂等 `cancel(invocation_id)` 经监控回调注入 kill reason 复用 SIGTERM-drain 路径 + 直接 killpg 兜底，unknown/already_terminal/重复取消为上报 no-op）、`backends/claude/events.py`（流事件抽取为四类规范化事件，吸收 classify_stream_event/extract_context_usage 生产侧形状）、`backends/claude/probe.py`（`claude mcp list` 解析、mcp__ 权限语法、settings 读取迁入适配器；快照模型与 prompt 渲染留 core——v2 冻结 schema 与 Controller prompt 权）、`backends/registry.py`（唯一具体适配器组合根，另暴露 effort 词表与探针的中性入口）。② Controller 侧 invoker——新 `backend_invoker.py`：`BackendInvoker`（保留兼容名 `BudgetedClaudeRunner`）持有预算检查、瞬时重试循环（stable `invocation_id` + `attempt_ordinal` 自 1 递增、预算拒绝零 invoke 零 Usage、每尝试 Usage 恰记一次、resume 链按 session 重链、api_attempt/api_retry_* 元数据键与拒绝日志字节不变）；`BackendAttemptResult` 为 port 侧每次尝试事实镜像（`failure_kind` 为字段且 exclude 自 dump，工件字节不变）；`budget.py`/`transient_api_retry.py`/`run_logger.py` 经结构化 Protocol 去类型耦合（ duck 兼容原 `ClaudeRunResult`）。③ 消费者迁移——`autonomous_runtime.create_runner` 经 registry 组合（工作目录覆盖保持）、`autonomous_invocation._on_backend_event` 消费规范化事件（`progress_monitor.observe_backend_event`/`UsageContextMonitor.observe_snapshot` 新增，原 raw 路径与 `classify_stream_event` 保留为钉形单测兼容面）、`autonomous_stage_execution`/`structured_finalizer`/`task_runtime`/`execution.py` legacy 链仅改类型导入；`autonomous_state`/v2 `effort` 字段改 opaque `str`（默认 "max"，词表校验移至 Backend 能力门）；`cli.py` effort choices 经 registry；顶层 `budgeted_claude_runner.py` 删除。④ 有意保留/语义注记：`stream_event_sequence` 在规范化路径计"收到的规范化事件数"（usage snapshot 不计流事件，message_start+usage 一条原始事件对应两条规范化事件时序列计数与旧口径至多差 1/事件——观测遥测，无测试钉运行值）；ToolPhase 不携带工具名（状态仅持久化 id）；environment_probe 的"无能力则省略 prompt 块"fail-open 机制随第二 Backend 才可达（当前唯一后端必探针）。⑤ 测试——新 `tests/test_claude_backend_port.py`（9 测：registry/能力、fresh+resume invoke argv、规范化事件序、ModelArts 失败溯源 provider_code、能力缺失调用前拒绝零进程、invoker attempt_ordinal 线程化、cancel 幂等三态 + SIGTERM-drain 保留 flushed session/usage）；既有等价套件仅改导入路径（含 `test_autonomous_runtime` 的 monkeypatch 目标机械重指向新 seam），断言零改动。验证：聚焦套件（budgeted/resume/result/classification/transient/monitor/timeout/usage/permissions/context_guard/environment_capabilities/invocation/stage_execution/autonomous/stage_cli/recovery/task_resume/idle_timeout）全绿；全门禁 `uv run pytest -q` 2716 passed、`ruff check .` 通过、`mypy src` 155 文件零错、`git diff --check` 通过；`backends.claude` 导入仅存 `backends/registry.py`，legacy 模块顶层路径已不存在。本行随 A2 提交（`refactor: route Claude execution through backend port`）。 |
| 2026-08-27 | **A3 实现并通过（持久 Backend 身份、resume 兼容门与幂等终态重放；A4 未动）**：① 追加式状态字段——v1 `AutonomousState` 与 v2 `InvocationAccountingBlock` 同步新增八键：`backend_id="claude"`/`opaque_session_ref`/`backend_contract_version=0`（ADR-0001 §2.6 三元组，旧档案缺省即唯一历史写入方）、`active_invocation_id`/`active_attempt_ordinal`（重放身份意图，尝试启动前持久化）、`last_terminal_invocation_id`/`last_terminal_attempt_ordinal`/`terminal_replay_count`（首达终态账本+重放证据）；`state_to_v2`/`state_from_v2` 往返扩展，`stage_runner.update_state_after_stage` 在写 `claude_session_id` 处并行镜像 `opaque_session_ref`；冻结形测试仅按计划"新增键"更新（invocation 块字段集 + V1_FIELD_HOMES + 语料覆盖——语料以非 claude 写入方钉中性往返传输，生产态恒 claude/v0）。② resume 兼容门——新中性 `backends/resume_guard.py`：`ensure_backend_resume_compatibility` 校验持久 `backend_id` ∈ registry 已知集 且 `backend_contract_version` ≤ SUPPORTED(0)，违规抛确定性 `BackendCompatibilityError`；接线 `autonomous_invocation.run` 顶部（探针/任何状态写入/调用之前）与 CLI `autonomous-resume`/`autonomous-intervene` 装载后首步——拒绝路径零状态写入（状态文件字节不变，读前后字节断言钉死）、零调用（fake claude 无 argv 捕获文件）、无生命周期宣称、不复用 HUMAN_REQUIRED reason；`main()` 经 RuntimeError 通道打印并退出码 2。③ 幂等重放——`autonomous_invocation.apply_invocation_terminal` 抽出终态应用（终态遥测、预算快照、segment 记账、活跃调用清理）并内嵌首达账本：同 `(invocation_id, attempt_ordinal)` 重复投递仅 `terminal_replay_count += 1`（证据），无二次状态转换或预算入账；invoker 新增 `on_attempt` 回调（每次 `backend.invoke` 前 `(invocation_id, attempt_ordinal)` 交 Controller 持久化——"扩展 active_call_sequence 语义，每次后端执行尝试一条"）并在 `BudgetedRunResult` 增加 `invocation_id`（默认 ""，兼容 duck-typed fakes 经 `getattr` 保持 A3 前行为）；记账不变——真实尝试每次照计（既有 budgeted 套件 + 新 distinct-attempts 测试），预算快照赋值幂等，重放仅拒二次应用。④ 测试——新 `tests/test_backend_resume_guard.py`（8：未知 backend/未来版本 单元拒绝、经 `AutonomousInvocationService.run` 的调用前 fail-closed + 状态字节不变 + 零调用、兼容态正常 resume 传 `--resume`、CLI resume 非零退出 + stderr + 字节不变、pre-A3 v2 档案 fixture `tests/fixtures/autonomous_state_v2_pre_a3.json` 载入即 claude/v0 默认并可存取往返）；新 `tests/test_invocation_idempotent_replay.py`（7：首达应用一次、重复投递仅证据、distinct attempt 各计、重放不得双记 Usage、mid-attempt 状态快照证明重放身份先于进程启动持久化、两次逻辑调用各计预算、重启重放不二次转换）。验证：聚焦套件（checkpoint_serialization/stage_cli 含 F41/progress_state_recovery/failure_classification/human_recovery_status/repair_runtime_routing + 两新文件）156 passed；全门禁 `uv run pytest -q` 2731 passed、`ruff check .` 通过、`mypy src` 156 文件零错、`git diff --check` 通过。pre-A3 档案证据为手工构造的冻结 v2 形状 fixture（真实 corpus 状态目录按合同不可触碰）。本行随 A3 提交（`feat: persist backend resume identity and replay state`）。 |
| 2026-08-27 | **A4 实现并通过（ScriptedBackend + 共享 contract suite + 静态 import guard + README 能力行；Track A 收官）**：① 新 `backends/scripted.py`——`ScriptedBackend`：确定性离线 Backend，`ScriptedAttempt` 序列（events/usage/session/result/结构化输出/`ScriptedFailure` 溯源/`delay_seconds` 模拟在飞）；能力默认声明全量（environment_probe=False——演示无探针 Backend），可用 `capabilities=` 覆盖以驱动 `UnsupportedCapability`；取消语义与 ClaudeBackend 一致（活动调用注册表、幂等、首次 reason 生效、终止后 already_terminal、unknown→unknown_invocation）；在飞延迟期间可取消，取消产出 SIGTERM-drain 形状（flushed usage/session 保留、reason 拥有 terminal status）；每次尝试写确定性工件（JSON + 有事件时 .events.ndjson）；末位脚本条目重复。② 共享契约套件——`tests/backends/contract_common.py` 的 `assert_backend_contract(case)` 单源断言集：fresh/携带 prior ref 的继续调用（事件序与完整性、usage/num_turns/result、session ref、工件句柄含 events 路径）、失败归一化（kind/provider/provider_code/terminal_reason 溯源）、断流独立 kind、经 Controller 侧 invoker 的用量记账（2 次真实尝试各计一次 + 稳定 invocation_id）与 `apply_invocation_terminal` 首达账本去重（重复投递仅证据）、取消三态幂等 + drain 证据（flushed usage/session 断言）、能力缺失调用前拒绝且零启动（backend_launched 探针）；`tests/test_backend_contract_claude.py` 以顺序分派 fake-claude + 冻结 fixtures 驱动真实适配器（含 Run 2 限流压过附带 denial 的先例断言、`--resume` argv、api_retry 事件、能力拒绝零进程）；`tests/test_backend_contract_scripted.py` 以等价 ScriptedAttempt 场景驱动离线侧（重复末位确定性、无探针声明、空脚本 ValueError）。③ 冻结 fixtures `tests/fixtures/backends/`：stream_success.ndjson / stream_rate_limit_modelarts.ndjson（Run 2 形状：terminal api_error + "[Too many requests]"→modelarts.81101 + 附带 permission_denials）/ stream_context_limit.ndjson / stream_interrupted_no_result.ndjson。④ 静态 import guard `tests/test_import_boundary.py`：AST 遍历 src 全部生产模块——legacy 顶层模块（claude_runner/budgeted_claude_runner/logged_claude_runner/effort）必须不存在且无处引用；`backends.claude.*` 导入仅限 backends/claude/ 内部 + 恰好 `backends/registry.py`（allowlist 钉死且测试自证无 cli/autonomous_runtime 宽免，组合根确为唯一适配器导入者）。⑤ 迁移 shim 复核：legacy 模块路径 A2 已删除；保留项均为冻结兼容面（`backend_invoker.BudgetedClaudeRunner` 别名与 `backends/claude/process.py` 的 FailureKind 再导出——等价套件按名导入；`LoggedClaudeRunner.run` 两元组包装为 API 兼容而非临时 shim）。⑥ README 新增 "Backend port capability status" 能力行：port/共享套件/guard=implemented，真实 Backend=1（Claude）+1 scripted 离线，跨 Harness 兼容 **明确不宣称**（仅离线契约符合性；第二真实 Harness 为后续工作）；A1–A4 计划状态更新为全 implemented+validated，路线图 §0.1/§10 同步（A2/A3/A4 行）。⑦ 打包调整：`tests/__init__.py` + `tests/backends/__init__.py`（共享套件以 `tests.backends.contract_common` 导入），5 个 fake_claude_helpers 导入者与 checkpoint 序列化测试的模块名钉（tests. 前缀）机械跟进——断言语义零变化。验证：共享契约两套件 + guard 14 passed；全门禁 `uv run pytest -q` 2745 passed、`ruff check .` 通过、`mypy src` 157 文件零错、`git diff --check` 通过。本行随 A4 提交（`test: add backend conformance harness and import guard`）。 |
