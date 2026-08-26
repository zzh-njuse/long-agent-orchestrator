# LangGraph 能力全景调研与取舍档案

> 状态：**永久归档**（2026-08-26 全面调研 + 用户裁决）
> 用途：本项目与 LangGraph 关系的单一权威档案。今后任何 LangGraph
> 相关工作先读本文，不再全盘重新侦察。同时作为"用了哪些、为什么不用
> 其余、我们的实现是否更好"类问题（评审/面试/交接）的答辩依据。
> 调研基线：`refactor/vnext-architecture-compliance-qwen38` @ `ce61d6f`
> （2607 tests），所有结论均为代码级核实，非推测。

---

## 1. 现状事实（代码级核实）

### 1.1 两代生产用法

| 世代 | 模块 | 形状 | checkpoint |
|---|---|---|---|
| 第一代 | `task_graph.py` | plan→inspect→execute→review→verify→recover 流水线 | `checkpoints.sqlite3`，真读真续跑 |
| 第二代 | `autonomous_graph.py` | 单决策扇出：1 个路由节点 → 7 个动作节点 → END | `autonomous-graph.sqlite3`，只写不读 |

### 1.2 第二代图拓扑（"薄星形"）

```text
                    START
                      │
                      ▼
            ┌───────────────────┐
            │ decide_next_action │  ← 纯函数路由（零副作用）
            │  = decide_         │    decide_autonomous_next_action(
            │    autonomous_     │        AutonomousState,
            │    next_action     │        stages_started, max_stages)
            └─────────┬─────────┘
                      │ 条件路由（七选一）
   ┌────────┬─────────┼──────────┬────────────┬───────────┬─────────┐
   ▼        ▼         ▼          ▼            ▼           ▼         ▼
 stop   handle_     run_       run_        run_        stop_     pause_
        waiting_    develop-   completion  recovery    unhand    max_
        input       ment_      _audit                  led       stages
                    stage
   └─────────────────────────────┬───────────────────────────────────┘
                                 ▼
                                END
   每个动作节点输出：{ 更新后的 AutonomousState, reached_node,
                    loop_directive: "continue" | "break" }
```

图内无回路。"循环"在外层 Python：`autonomous_lifecycle.
run_autonomous_lifecycle()` 的 `while True` 每圈调用一次
`run_autonomous_graph_control_step()`。

<!-- A2-TOPOLOGY-PIN:BEGIN -->
下方权威拓扑图由 `autonomous_graph.autonomous_graph_mermaid()`
（编译后的生产图 `draw_mermaid()` 输出）机器生成，由
`tests/test_autonomous_graph_topology.py` 双重钉死：拓扑精确
pin 测试 + 档案同步测试。拓扑变更会直接失败，禁止手工改此块：

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	decide_next_action(decide_next_action)
	stop(stop)
	handle_waiting_input(handle_waiting_input)
	run_completion_audit(run_completion_audit)
	pause_max_stages(pause_max_stages)
	run_development_stage(run_development_stage)
	run_recovery(run_recovery)
	stop_unhandled(stop_unhandled)
	__end__([<p>__end__</p>]):::last
	__start__ --> decide_next_action;
	decide_next_action -.-> handle_waiting_input;
	decide_next_action -.-> pause_max_stages;
	decide_next_action -.-> run_completion_audit;
	decide_next_action -.-> run_development_stage;
	decide_next_action -.-> run_recovery;
	decide_next_action -.-> stop;
	decide_next_action -.-> stop_unhandled;
	handle_waiting_input --> __end__;
	pause_max_stages --> __end__;
	run_completion_audit --> __end__;
	run_development_stage --> __end__;
	run_recovery --> __end__;
	stop --> __end__;
	stop_unhandled --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
<!-- A2-TOPOLOGY-PIN:END -->

### 1.3 每控制步的机制

每一圈：① `prepare_plan_revision_recovery_state` 预处理；② 重建
SQLite checkpointer（`JsonPlusSerializer` 显式白名单，
`checkpoint_serialization.py` fail-closed）；③ 重新编译图；④ 以
**全新 input** `graph.invoke(..., thread_id=task_id,
recursion_limit=20)`；⑤ 出站经 `_validated_graph_state` 重新
`model_validate` + task_id==thread_id + reached_node==next_action
三重校验。

### 1.4 框架 ↔ LangGraph 交互全景

```text
Operator (CLI: autonomous-start / resume / status / answer / ...)
   │
   ▼
cli.py ── Controller lock + 调用前语义 + 构造运行时依赖
   │      create_autonomous_runtime_action_handlers(...)
   │      （4 个真实领域 handler 注入图；图不认识 Claude/仓库/文件系统）
   ▼
autonomous_lifecycle.run_autonomous_lifecycle()
   │  ★ 外层 while True；loop_directive 决定 continue/break；
   │    durable-progress fingerprint；no-progress guard（N 步无进展硬停）
   ▼
run_autonomous_graph_control_step() ──► LangGraph（一次 START→END）
   │                                     │
   │   ◄── AutonomousGraphStepResult ────┘
   │       { next_action, autonomous_state, loop_directive, stages_started }
   │       顺手写 checkpoint（生产从不回读）
   ▼
动作节点内部 = 领域层（依赖注入）：
   run_development_stage → DevelopmentStageService → StageExecutionService
        → AutonomousInvocationService → BudgetedClaudeRunner → Claude 子进程
        （stream-json → Progress Monitor + Context Guard）
   run_completion_audit → CompletionAuditService（vNext audit cycle）
   run_recovery → RecoveryService（fresh-session finalizer）
   handle_waiting_input → 文件协议（非 interrupt()）：
        pending-human-input.json / HVRQ / drift fail-closed 守卫
```

### 1.5 持久工件与权威链

- `autonomous-state.json` = **唯一任务权威**（Controller 所有；内存平铺
  104 字段 + 持久 v2 双模型）。崩溃恢复/语义重推全部从它出发。
- `autonomous-graph.sqlite3` = 控制流位置记录；**写而不读**
  （`load_autonomous_graph_state` 零生产调用方，仅测试使用）。
- Phase 3E 裁决：**Checkpoint 不是 Task Authority**。

### 1.6 闲置清单（调研时点的成熟能力使用情况）

| LangGraph 能力 | 使用情况 |
|---|---|
| StateGraph + 条件路由 + checkpointer | ✅ 生产核心（第二代宏观路由引擎） |
| 显式序列化白名单硬化（我方自建防御） | ✅ `checkpoint_serialization.py` |
| 图内循环（条件边回指） | ❌ 外置 Python while 循环 |
| checkpoint resume / `get_state_history` | ⚠️ resume 仍归档不实施（Phase 3E）；`get_state_history` 经 A3 用于只读诊断 |
| 原生 `interrupt()` | ❌ 文件协议承担人工边界 |
| streaming（`astream` / stream_mode） | ❌ 只有模型级 stream-json |
| 节点级可观测性 | ✅ A4 落地：`_measure_node` 全节点墙钟测量 → 转移历史 + `autonomous-status` |
| 拓扑可视化（mermaid） | ✅ A2 落地：`autonomous_graph_mermaid()` 权威渲染 + 测试钉死（§1.2 内嵌块） |
| 运行时对象复用 | ❌ 每步重建（§12.1 门槛拦截） |

---

## 2. 三条冻结裁决（"薄形状"是刻意的，不是疏忽）

1. **迁移原则**："迁移宏观控制权，不重写已经稳定的底层执行协议"
   （`docs/autonomous-langgraph-migration.md` §1）。
2. **Phase 3E**："Checkpoint 不是 Task Authority"——权威永远是
   `autonomous-state.json`，checkpoint 只承载控制流位置。
3. **§12 门槛**：无性能数据前不提前优化；`interrupt()` 替换前必须
   保证现有人工决策机制的审计性和可恢复性不下降。

附加事实：Round 2 起控制循环是所有 `autonomous-start` /
`autonomous-resume` 的默认生命周期；`vnext_control_flow.py` 保证
"连续图入口"与"显式 resume 入口"语义逐字节同一。

---

## 3. 全面评估（A/B/C 三组）

评估标准：①现状是真缺口还是已有等价物；②引入后的语义增量；
③触碰哪些冻结裁决与测试资产。

### 3.1 A 组｜真缺口（2026-08-26 裁决：实施）

| 项 | 缺口事实 | 价值 | 难度 | 代价 | 触碰裁决 |
|---|---|---|---|---|---|
| A1 控制步转移历史 | 每步 `next_action`/`reached_node`/`loop_directive`/耗时返回后即丢弃；`AutonomousState` 无控制流位置字段；已有 history 工件仅 `plan-revision-history` 与 `requirement-revision-apply-history` | 高 | 低 | 低（纯加法） | 无 |
| A2 拓扑权威图 | 零可视化；迁移文档手写 ASCII 且标 "Historical" | 中 | 极低 | 近零 | 无 |
| A3 checkpoint 读/诊断入口 | `load_autonomous_graph_state` / `get_state_history` 零生产读者 | 中高 | 低中 | 低（只读） | 无 |
| A4 节点级观测 | 模型级可观测性强（Progress Monitor / Context Guard），图节点级完全空白 | 中 | 中 | 低中 | 3.8 遥测簇政策 |

### 3.2 B 组｜部分重复（归档：不实施 / 有条件重审）

| 项 | 重复面 | 诚实评估 | 结论 |
|---|---|---|---|
| B1 图内循环 | 外层 while + `loop_directive` + no-progress guard ↔ 条件边回指 + `recursion_limit` | **性能收益为零**（重建开销毫秒级，步间隔分钟级）；唯一实值是语义性的（B2/B3 前置）；`recursion_limit=20` 与长任务冲突，分段续 invoke 又把外层循环请回来；回归面=整个生命周期测试族 | 单独做不值；仅随 B2/B3 |
| B2 checkpoint 崩溃续跑 | 我方已有**更强**的恢复：从 `autonomous-state.json` 权威重推 + 节点内部事务化持久工件；当主机制直接冲突 Phase 3E（双权威对账） | 增量只剩"动作节点内部精确续跑"，缝隙极小 | 降级为 A3 诊断证据用途 |
| B3 原生 `interrupt()` | 文件协议功能上**强于** `interrupt()`：审计工件（pending/HVRQ/intervention 账本）、deadline+fallback（Phase G 30 分钟归一化）、非交互语义、typed decision 封闭集、drift fail-closed 守卫；interrupt 只有"暂停+恢复" | 增量 = 标志性能力与生态接口，非功能补缺；§12.2 门槛要求审计性/可恢复性不下降 → 上述机制需在 interrupt 之上等价重建；前置 B1 | 最后、单独呈批；触发条件见 §6 |
| B4 `Command(goto)` 动态路由 | `decide_next_action` 已是确定性纯函数 | 路由权威从"一个可证明纯函数 + exact-set 契约"散落进各节点，稀释 vNext 分类→恢复政策的可证确定性 | 不引入（纯负资产） |

### 3.3 C 组｜完全重复 / 冲突（归档：不引入）

| 项 | 重复/冲突对象 |
|---|---|
| C1 节点 `retry_policy` | `BudgetedClaudeRunner` 瞬时重试 + RecoveryService + HUMAN_REQUIRED 升级（三层已完备） |
| C2 `Store` / 跨线程记忆 | 任务目录工件体系 + 状态双模型 |
| C3 `Send` 并行 fan-out | 严格顺序权威纪律（逐阶段验收、单写者、Completion Authority） |
| C4 LangGraph Platform / 托管 | local-first CLI + 单机部署现实 + 受保护路径纪律 |
| C5 Functional API（`@entrypoint`）迁移 | 全量重写，零语义增量 |

### 3.4 总体成本注记

每多用一项 LangGraph 成熟能力，就多一个版本耦合面
（checkpoint serializer 白名单即为防御其默认反序列化行为而建）。
A 组只新增"读与观测"，耦合面几乎不扩大；B 组每项都显著加深耦合。

---

## 4. 裁决记录

**2026-08-26（用户）**：
1. 实施 A 组四项（A1–A4）。
2. B/C 组归档于本文档；本档案为永久调研结论，后续工作先读本文。
3. 直接动因（用户原话要旨）：LangGraph 是项目亮点与成熟现实技术，
   不应让其看起来被边缘化；同时归档须能回答"用了哪些、其余为什么
   不用、你的实现是否更好"。

**既有裁决维持不变**：§2 三条冻结裁决 + `vnext_control_flow`
双入口同一契约 + 3.8 平铺遥测政策（A4 遥测归机械遥测簇）。

**实施进度**：
- A1 控制步转移历史：**done**（2026-08-26，8b40f24）——任务目录工件
  `graph-transition-history.ndjson`，每持久化图控制步一条（序列号跨
  进程续号、动作、loop directive、stages_started、步后宏状态、耗时），
  上限 500；记录点在 `run_autonomous_lifecycle`（start/resume 同一
  驱动层，可注入）；`autonomous-status` 文本/JSON 呈现。写失败
  fail-open、解析逐行 fail-closed；不动状态模型（不触 v2 frozen
  shape）。
- A2 拓扑权威图：**done**（2026-08-26，50fc4bb）——`autonomous_graph_mermaid()`
  直接渲染编译后的生产图；`tests/test_autonomous_graph_topology.py`
  三重钉死（拓扑精确 pin、薄星形结构不变量、档案同步）；权威图内嵌
  本文 §1.2（`A2-TOPOLOGY-PIN` 标记块，禁止手工修改）。
- A3 checkpoint 只读诊断：**done**（2026-08-26，d4e0ff7）——
  `inspect_autonomous_graph_checkpoints`（`get_state_history` 计数 +
  最新快照经既有 `_validated_graph_state` fail-closed 校验 +
  task_id==thread_id 守卫）为 checkpoint 数据库的唯一许可读路径；
  新 CLI `autonomous-graph-status`（文本/JSON）报告数据库、计数、
  最新 checkpoint 与对 `autonomous-state.json` 的**提示性**一致性结论。
  只读契约：无锁、无写、无路由输入——checkpoint 保持诊断证据
  （Phase 3E），B2 的"续跑"诉求到此转化为"可查证诊断"。
- A4 节点级耗时：**done**（2026-08-26，07acece）——全部八个图节点经
  `_measure_node` 闭包测量墙钟耗时，写入图状态
  `node_duration_seconds`（`NotRequired`，旧 checkpoint 仍可校验）；
  生命周期把它持久进每条转移记录，`autonomous-status` 同屏呈现
  `step=` 与 `node=` 两个维度——二者之差即单控制步基础设施开销
  （路由 + checkpointer 重建 + 序列化），这正是 §12 门槛在未来
  审议任何"运行时复用"优化前所要求的性能数据。机械遥测簇
  （3.8 政策）：永不进路由与预算。

**A 组四项至此全部完成**：A1 8b40f24 / A2 50fc4bb / A3 d4e0ff7 /
A4 07acece。B/C 组维持归档不实施（§3、§4 裁决不变）。

---

## 5. 答辩材料（"为什么不用 X"）

**问：你们用了 LangGraph 的哪些能力？**
答：StateGraph 状态图 + 条件路由承担自主生命周期的宏观路由（每个
`autonomous-start`/`resume` 的每一步都经图决策）；SQLite checkpointer
持久化每步控制流位置；并且自建了序列化白名单硬化（显式
`allowed_msgpack_modules`/`allowed_json_modules`、禁 pickle、
fail-closed），防御其默认宽松反序列化。第一代任务流水线
（`task_graph.py`）还使用了 checkpoint 真续跑。

**问：为什么不用图内循环，而在外面套 while？**
答：三个理由。(1) 权威纪律：任务权威永远是 `autonomous-state.json`
（Phase 3E 裁决），外层驱动保证每步之间都从权威状态重推，崩溃丢的
只是当前步；(2) 安全守卫外置：no-progress fingerprint guard 需要跨步
语义比较，放驱动层比塞进图节点更清晰可测；(3) 诚实评估过性能：重建
开销毫秒级、步间隔分钟级，图内循环收益为零。不是不会用，是权衡后
不用。

**问：为什么不用原生 `interrupt()`？**
答：我们的人工边界协议在 `interrupt()` 的能力超集上运行——不可变
审计工件、15/30 分钟 deadline + 封闭集兜底、非交互环境语义、
typed decision 封闭注册表、Requirement source drift fail-closed
守卫。迁移到 `interrupt()` 需在它之上等价重建全部这些，且迁移文档
§12.2 明文要求"审计性/可恢复性不下降"。这是门槛未过，不是否定该
能力——已列入触发条件（§6）等待重审。

**问：为什么不用 checkpoint 做崩溃恢复？**
答：我们做了更强的事：从权威状态语义重推（durable state + 领域工件
双保险），恢复不依赖"图走到哪了"这种位置信息。checkpoint 续跑当主
机制会制造双权威（图内位置 vs JSON 语义）对账问题。checkpoint 保留
为诊断证据（A3 读路径），不是恢复机制。

**问：你们的实现难道比 LangGraph 原生更好？**
答：不这么说。准确表述是：**路由与持久层用图，权威与人工协议自建**——
图承担它擅长的（结构化路由、检查点、可注入节点），我方保留它给不了的
（审计工件、确定性权威、可证明的路由策略、双入口同一性）。B4
（`Command(goto)`）评估是反例证明：那边界上原生机制反而是负资产。

---

## 6. 重开触发条件

| 项 | 触发条件 |
|---|---|
| B1 图内循环 | 仅当 B2/B3 任一立项时连带评估 |
| B2 checkpoint 续跑 | 出现"节点内部精确续跑"的真实需求证据（当前无） |
| B3 `interrupt()` | 需接入 LangGraph 生态接口（如外部 human-in-the-loop UI），且能证明审计性/可恢复性等价不降；须单独呈批 |
| A5 graph streaming | 出现非 CLI 消费形态（UI/监控服务） |
| C 组 | 各自前提颠覆时（如并行阶段语义被裁决允许） |

---

## 7. 关键文件索引

| 主题 | 位置 |
|---|---|
| 图构建/拓扑 | `src/long_agent_orchestrator/autonomous_graph.py` |
| 动作节点适配 | `src/long_agent_orchestrator/autonomous_graph_handlers.py` |
| checkpoint 存取 | `src/long_agent_orchestrator/autonomous_graph_store.py` |
| 序列化白名单 | `src/long_agent_orchestrator/checkpoint_serialization.py` |
| 外层循环驱动 | `src/long_agent_orchestrator/autonomous_lifecycle.py` |
| 双入口同一契约 | `src/long_agent_orchestrator/vnext_control_flow.py` |
| 迁移历史文档 | `docs/autonomous-langgraph-migration.md` |
| 生命周期契约 | `docs/autonomous-lifecycle.md` |
| 3.4 裁决与进度 | `docs/tasks/architecture_followup_plan.md` P3 表 |
