# Autonomous LangGraph 迁移设计与运行手册

> **Historical architecture note:** This document records the architecture and
> migration state at the time it was written. Runtime semantics have continued
> to evolve after that point. For the current operational contract, use
> `README.md` and `docs/agent/PROTOCOL.md` as the sources of truth.
>
> Subsequent hardening through commit `d337d6d` includes authoritative external
> verification, read-only structured persistent-plan finalization, bounded
> failed-stage evidence injection, optional non-authoritative human diagnosis,
> explicit `--reverify-current-stage`, timeout-session recovery hardening,
> persisted Claude effort configuration, and large-prompt stdin transport.
>
> Round 2 (2026-08-15) made this control loop the DEFAULT lifecycle for every
> `autonomous-resume` / `autonomous-start` invocation (no longer gated behind
> `--continuous`), centralized the loop driver with a no-progress guard in
> `autonomous_lifecycle.py`, and let routing — not the development node —
> own the `plan_exhausted` -> Completion Audit handoff. The current contract
> is specified in `docs/autonomous-lifecycle.md`.

> 状态：主循环迁移完成  
> 迁移分支：`refactor/autonomous-langgraph`  
> 基线提交：`18d1169`  
> 最终验收：438 tests passed  
> 文档日期：2026-07-28

## 1. 迁移目标

本次改造将 Autonomous 原先由 `cli.py` 中自定义 `while/if`
结构承担的宏观控制逻辑迁移到 LangGraph。

迁移前，CLI 同时负责：

- 判断下一步动作；
- 处理人工输入；
- 执行开发阶段；
- 执行完成度审计；
- 执行恢复 finalizer；
- 判断阶段上限；
- 决定循环继续或退出；
- 保存运行状态。

迁移后：

- LangGraph 负责路由、动作节点执行和循环控制；
- SQLite checkpointer 保存 Graph checkpoint；
- CLI 负责构造运行时依赖并调用 Graph control step；
- 原有 Claude Code 执行、计划协议、交接验证和人工决策机制继续作为领域能力保留。

核心原则：

> 迁移宏观控制权，不重写已经稳定的底层执行协议。

---

## 2. 架构变化

### 2.1 迁移前

~~~text
CLI _continuous_loop()
├── 判断 AutonomousState
├── 处理 waiting_input
├── 判断 max_stages
├── 执行 completion audit
├── 执行 development stage
├── 执行 recovery
└── continue / break
~~~

### 2.2 迁移后

~~~text
CLI 创建 Runtime Handlers
        ↓
run_autonomous_graph_control_step()
        ↓
LangGraph decide_next_action
        ↓
条件路由
├── stop
├── pause_max_stages
├── handle_waiting_input
├── run_completion_audit
├── run_development_stage
├── run_recovery
└── stop_unhandled
        ↓
SQLite Checkpoint
        ↓
返回 AutonomousGraphStepResult
├── autonomous_state
├── stages_started
├── next_action
└── loop_directive
        ↓
CLI 根据 continue / break 控制外层循环
~~~

当前 `_continuous_loop()` 只承担：

1. 创建运行时 Action Handlers；
2. 调用 LangGraph control step；
3. 接收更新后的状态和阶段计数；
4. 根据 `loop_directive` 继续或退出。

CLI 不再包含具体 Autonomous 动作的业务分支。

---

## 3. 核心模块

### 3.1 `autonomous_routing.py`

负责纯路由决策。

输入：

- `AutonomousState`
- `stages_started`
- `max_stages`

输出：

- `AutonomousNextAction`

该模块不执行文件写入、Claude 调用或其他副作用，因此可以独立进行单元测试。

语义（Phase 3D）：`max_stages` 只限制一次 continuous run 内启动的
**distinct logical stages** 数量（`LOGICAL_STAGE != DEVELOPMENT_ATTEMPT`）。
同一 PLAN stage 的重试（verification_failed /
finalizer_stage_acceptance_incomplete 等 same-stage retry）不消耗 global
stage 额度，因此路由在 `pause_max_stages` 判断之前先放行 same-stage
retry；重试自身的上限是 stage-local attempt budget（PLAN.json
`attempts` / `max_attempts`，见 docs/agent/PROTOCOL.md），耗尽时升级
`HUMAN_REQUIRED(development_blocked)`。

### 3.2 `autonomous_graph.py`

负责定义：

- `AutonomousGraphState`
- LangGraph 节点；
- 条件边；
- Action Handler 接口；
- 默认 fail-closed handler；
- `loop_directive` 类型。

核心 Graph 状态包括：

~~~text
autonomous_state
stages_started
max_stages
next_action
reached_node
loop_directive
~~~

`loop_directive` 只有两个合法值：

~~~text
continue
break
~~~

当前节点如下：

| 节点 | 作用 |
|---|---|
| `decide_next_action` | 根据状态选择下一动作 |
| `stop` | 终态退出 |
| `pause_max_stages` | 达到阶段额度后暂停并持久化 |
| `handle_waiting_input` | 读取并处理人工决策 |
| `run_completion_audit` | 执行计划完成度审计 |
| `run_development_stage` | 启动一个正常开发阶段 |
| `run_recovery` | 执行一次独立 finalizer 恢复 |
| `stop_unhandled` | 未支持状态下安全退出 |

默认 handler 采用 fail-closed 策略。运行时动作没有注入时，Graph
不会误启动 Claude Code 或修改仓库。

### 3.3 `autonomous_graph_handlers.py`

负责将具体任务的运行时依赖绑定到 Graph 节点。

主要注入能力：

- waiting-input handler；
- completion-audit handler；
- development-stage handler；
- recovery handler；
- AutonomousState 保存函数；
- Claude executable；
- max turns；
- human wait timeout；
- task directory；
- repository path。

Graph Builder 不直接依赖 CLI 内部函数，而是通过
`AutonomousGraphActionHandlers` 接收具体实现。

这样可以：

- 独立测试 Graph 拓扑；
- 在测试中替换副作用；
- 避免测试启动真实 Claude Code；
- 逐步将领域函数从 CLI 拆分到独立模块。

### 3.4 `autonomous_graph_store.py`

负责 Graph 编译、运行和 checkpoint 持久化。

关键行为：

- 使用 LangGraph `SqliteSaver`；
- checkpoint 数据库路径：

~~~text
<task_directory>/autonomous-graph.sqlite3
~~~

- Graph thread ID 使用 Autonomous `task_id`；
- 每次 control step 返回：

~~~text
next_action
autonomous_state
loop_directive
stages_started
~~~

### 3.5 `cli.py`

CLI 当前保留：

- 命令参数解析和输入校验；
- 任务锁管理；
- 输出、状态摘要和退出码；
- `autonomous-start` 的初始化与首阶段调用前语义；
- `autonomous-resume` 的 waiting-input、旧 Session 和新 Session 选择；
- Runtime Service 的依赖组装和兼容包装器；
- 构造运行时 handlers；
- 调用 LangGraph control step；
- 对 `continue` 和 `break` 做循环响应。

以下逻辑已经从 CLI 的主要执行路径中迁出：

- Claude Code 单阶段调用和调用状态管理；
- development-stage 编排；
- handoff、PLAN、人工请求和 recovery 的共享后处理；
- recovery finalizer；
- completion audit；
- Autonomous PLAN 的选择、状态同步和阶段推进；
- continuous-loop 中基于动作名的业务分支。

CLI 中仍保留少量同名私有函数，作为旧测试、monkeypatch 和调用入口的
兼容包装器。包装器只负责组装依赖并委托 Runtime Service，不再实现主要
领域状态机。

以下逻辑已经从 `_continuous_loop()` 删除：

- waiting-input 分支；
- completion-audit 分支；
- development-stage 分支；
- recovery 分支；
- stage-limit 持久化；
- 基于动作名的循环控制。

---
## 4. 持久化设计

当前同时保留两种持久化机制。

| 持久化 | 作用 |
|---|---|
| SQLite LangGraph checkpoint | 保存 Graph 控制流、节点输出和恢复状态 |
| `autonomous-state.json` | 保存现有 Autonomous 领域状态和兼容协议 |

二者暂时不合并。

原因是 `autonomous-state.json` 仍被以下逻辑使用：

- CLI 命令；
- 阶段恢复；
- 人工决策；
- finalizer；
- 现有测试和外部工具。

LangGraph checkpoint 负责控制流恢复，而 JSON 状态继续承担领域状态协议。

### 4.1 职责边界：Checkpoint 不是 Task Authority（Phase 3E）

| 数据 | 权威来源 | 职责 |
|---|---|---|
| `autonomous-state.json` 及 Controller artifacts（PLAN、Requirement State、human-resolution 等） | Controller authority | 任务的权威持久状态；resume/continue 决策只读这里 |
| LangGraph checkpoint（SQLite） | 仅 Graph execution | workflow continuation / 控制流持久化；每个控制步骤由 Controller 用权威状态重新喂入 |

约束：

- checkpoint 内容不得覆盖 `autonomous-state.json`；
- 不得从 checkpoint 自动恢复 REQREV / Requirement State；
- 不得借 checkpoint 绕过 Requirement source guard、Completion Authority、
  HUMAN_REQUIRED 或 durable PLAN state；
- checkpoint 与权威 artifacts 冲突时，保持现有 fail-closed / reconciliation
  语义：以 Controller authority 为准。

### 4.2 Checkpoint Serializer 安全策略（Phase 3E）

LangGraph 的 `JsonPlusSerializer` 默认是 permissive 模式：checkpoint payload
里出现未注册的自定义类型时只打 warning（"Deserializing unregistered type
..."），并将在未来版本升级为 hard error。本项目不使用该默认模式。

策略（集中在 `checkpoint_serialization.py`，禁止第二处构造）：

- **显式 allowlist**：`CHECKPOINT_SERIALIZER_ALLOWLIST` 只登记真实以独立
  serializer envelope 进入 checkpoint 的类型。当前仅
  `long_agent_orchestrator.autonomous_state.AutonomousState`。
  `BudgetUsage` / `EnvironmentCapabilitySnapshot` / `McpServerCapability`
  等嵌套模型以 `model_dump()` 字典形式包含在 `AutonomousState` envelope 内，
  由其 Pydantic 构造器重建，不需要（也不允许）单独注册。
- **无 wildcard、无模块前缀、无 `long_agent_orchestrator.*` 自动导入**：
  allowlist 是精确 `(module, name)` 符号集合；未知类型 fail closed。
- **禁止 pickle / 任意对象反序列化**：`pickle_fallback` 保持关闭；
  不使用自定义 ext hook 绕过库的安全检查，也不 suppress warning。
- **统一 factory**：所有 production 与 test 的 saver 构造点都必须经过
  `open_checkpoint_saver()`（`SqliteSaver(conn, serde=make_checkpoint_serializer())`），
  保证不存在"production 安全、test 不安全"的分叉构造路径。
- **边界 fail-closed 校验**：checkpoint 读取边界
  （`autonomous_graph_store._validated_graph_state`）对恢复出的
  `AutonomousState` 重新走完整 Pydantic 校验，拒绝库在反序列化失败时
  回退产生的未校验 `model_construct` 实例或退化为字典的 payload。

Restart guarantee：

> NEW PROCESS + SAME CHECKPOINT DATABASE = SAME SEMANTIC NEXT ACTION

由于允许的类型全部经过显式注册，即使未来 LangGraph 把 unregistered-type
warning 升级为 hard error，restart 依然成立；未注册类型出现在 payload 中
时会以结构化错误失败，而不是静默构造任意 Python 对象。

兼容性策略：

- 旧 checkpoint（permissive writer 写出的 msgpack payload）与新 allowlist
  读取路径字节级兼容，可直接恢复；
- 旧 shape（缺少 Phase 2/3 新增 optional 字段）由 Pydantic 默认值补齐；
- truncated / malformed / unknown-type payload 明确抛错，绝不静默返回
  部分初始化的状态。

测试把相关 serializer warning 升级为 error：通过官方
`register_serde_event_listener` 事件通道 + serde logger 捕获
（库用 logging 而非 `warnings.warn` 报告未注册类型，事件通道不受其
进程级日志去重影响）。见 `tests/test_checkpoint_serialization.py`。

---

## 5. 主要状态流转

### 5.1 Development Stage

~~~text
run_development_stage
→ 准备下一计划阶段
→ 生成新阶段 Prompt
→ 保存阶段快照
→ 启动全新 Claude Code session
→ 更新 stages_started
→ 验证 STAGE_RESULT / HANDOFF
→ 更新计划进度
→ 检查人工决策
→ 必要时执行一次 recovery
→ 返回 continue 或 break
~~~

### 5.2 Recovery

~~~text
run_recovery
→ 判断当前阶段是否允许恢复
→ 启动独立 fresh-session finalizer
→ 检查恢复后的 handoff
→ 检查人工决策
→ 成功则继续
→ 仍无有效 handoff 则暂停并退出
~~~

### 5.3 Waiting Input

~~~text
handle_waiting_input
→ 读取 pending / resolution
→ 状态损坏则 blocked
→ 决策完成则记录 decision source
→ 恢复 development 或 completion audit
→ 检查阶段额度
→ 返回 continue 或 break
~~~

### 5.4 Completion Audit

~~~text
run_completion_audit
→ 执行一次完成度审计
→ completed：break
→ waiting_input：continue
→ paused / blocked：break
~~~

---

### 5.5 Transient API retry

Claude Code 调用增加了有限的瞬时 API 故障重试机制，但不改变
LangGraph 的宏观阶段路由、提示词或文件协议。

默认策略为：

~~~text
首次调用
├── 成功：正常继续
└── 瞬时错误
    ├── 等待 5 秒后重试
    ├── 再失败，等待 15 秒后重试
    └── 再失败，等待 45 秒后进行最后一次重试
~~~

因此一次逻辑调用最多包含四次实际 Claude CLI 尝试。

每次实际尝试都会：

- 单独写入调用日志；
- 单独累计预算调用次数、token 和费用；
- 保留原有 process monitor 与 context guard；
- 在失败结果返回 session ID 时，下一次重试续接该 session。

自动重试范围包括：

- 通用瞬时 `api_error`；
- `rate_limited`。

明确的认证、权限、套餐、额度、账号冻结和账号封禁错误不会自动重试。
路由服务可能临时将可用模型报告为 selected model 或 model not found，
因此不单独根据这类文案将错误判定为永久故障。

重试耗尽后的处理取决于是否已有执行进展：

~~~text
retry_exhausted
├── num_turns > 0
│   └── 标记 api_retry_exhausted
│       └── 使用 fresh-session finalizer 恢复
└── num_turns 为 0 或缺失
    └── blocked，等待人工处理
~~~

finalizer 自身发生 API 错误时不会再次递归进入 recovery，避免无限循环。
Recovery 成功后会清除并立即持久化 recovery 状态。

`autonomous-status` 会显示：

- `API attempts`
- `API retries`
- `Retry exhausted`
- `Retry delays`

这些字段只描述最近一次逻辑调用。总实际调用量仍以预算中的 `Calls`
为准。

---

## 6. 保留的底层协议

以下能力没有被重写，而是成为 LangGraph 节点调用的领域服务：

- Claude Code CLI subprocess；
- `PLAN.json`；
- `STAGE_RESULT.json`；
- `HANDOFF.md`；
- 阶段开始前工作区快照；
- 阶段结果解析；
- handoff 完整性验证；
- 持久化计划进度；
- pending human decision 文件；
- human resolution 文件；
- finalizer recovery；
- `AutonomousState` JSON；
- 任务锁和锁生命周期。

LangGraph 负责“下一步做什么”，原有领域服务负责“这一步具体怎么做”。

---

## 7. 关键设计决策

### 7.1 Action Handler 注入

没有把 CLI、文件系统和 Claude Code 依赖直接写入 Graph Builder。

这样做可以：

- 独立验证 Graph；
- 替换节点副作用；
- 避免测试启动真实进程；
- 支持未来的模块拆分；
- 保持 LangGraph 拓扑与领域执行解耦。

### 7.2 显式节点 Wrapper

直接把 dataclass 中保存的通用 `Callable` 传给
`StateGraph.add_node()` 时，Mypy 无法满足 LangGraph 的节点 Protocol，
曾将输入类型推断为 `Never`。

最终使用显式 wrapper：

~~~python
def run_recovery_node(
    state: AutonomousGraphState,
) -> dict[str, object]:
    return handlers.run_recovery(state)
~~~

这样：

- LangGraph 能识别标准节点签名；
- Mypy 能正确推断输入类型；
- handler 注入仍然保留；
- 不需要使用 `type: ignore`。

### 7.3 Fail-closed 默认行为

未注入运行时 handler 时，默认节点安全退出，不执行真实副作用。

可避免：

- 测试误启动 Claude；
- Graph 配置不完整时修改仓库；
- 未支持状态进入无限循环。

### 7.4 分阶段迁移

迁移顺序为：

~~~text
纯路由
→ Graph 骨架
→ SQLite checkpoint
→ CLI 接入 Graph
→ stage-limit 状态转换
→ Action Handler 注入
→ loop directive
→ waiting_input
→ completion audit
→ development stage
→ recovery
→ stage-limit 持久化
→ legacy 清理
→ 完整控制循环测试
~~~

每一步均保持全量测试通过，避免一次性重写整个状态机。

---

## 8. 测试策略

### 8.1 测试数量

迁移前：

~~~text
393 passed
~~~

迁移完成后：

~~~text
438 passed
~~~

净增加 45 个测试。

### 8.2 测试层次

#### 纯路由测试

验证不同 `AutonomousState` 到 `AutonomousNextAction` 的映射。

#### Graph 测试

验证：

- 条件路由；
- 节点到达；
- loop directive；
- stage-limit 状态转换；
- 默认 fail-closed 行为；
- handler 注入。

#### Store 测试

验证：

- SQLite checkpoint；
- thread ID；
- control-step 返回值；
- handler 状态持久化；
- 阶段计数传递。

#### Runtime Handler 测试

验证：

- waiting-input；
- completion audit；
- development stage；
- recovery；
- stage-limit persistence；
- 输入状态对象不被原地修改。

#### CLI 集成测试

验证：

- completed 状态通过 Graph 退出；
- max-stages 通过 Graph 暂停；
- checkpoint 内容；
- continuous loop 期间任务锁保持。

#### 完整控制循环测试

最终集成测试在同一次 `_continuous_loop()` 中经过：

~~~text
run_recovery
→ handle_waiting_input
→ run_development_stage
→ run_completion_audit
→ completed
~~~

同时验证：

- handler 调用顺序；
- `stages_started` 跨轮传递；
- AutonomousState 跨节点更新；
- human decision source；
- 最终 SQLite checkpoint；
- 最终 completed 状态。

---

## 9. 验证命令

全量测试：

~~~bash
uv run pytest -q
~~~

当前预期：

~~~text
438 passed
~~~

迁移模块 Ruff：

~~~bash
uv run ruff check \
  src/long_agent_orchestrator/autonomous_graph.py \
  src/long_agent_orchestrator/autonomous_graph_handlers.py \
  src/long_agent_orchestrator/autonomous_graph_store.py \
  src/long_agent_orchestrator/autonomous_routing.py
~~~

迁移模块 Mypy：

~~~bash
uv run mypy \
  src/long_agent_orchestrator/autonomous_graph.py \
  src/long_agent_orchestrator/autonomous_graph_handlers.py \
  src/long_agent_orchestrator/autonomous_graph_store.py \
  src/long_agent_orchestrator/autonomous_routing.py
~~~

项目仍存在迁移前的历史 Ruff/Mypy 技术债，因此当前验收原则为：

- 全量 pytest 不回退；
- 新增和修改的迁移模块通过 Ruff；
- 新增和修改的迁移模块通过 Mypy；
- 不在本次迁移中全局清理历史静态检查问题。

---

## 10. 迁移提交记录

| 提交 | 内容 |
|---|---|
| `8f43177` | 提取纯 Autonomous 路由决策 |
| `5ba3093` | 建立 LangGraph 路由骨架 |
| `52cd7c0` | 增加 SQLite checkpoint |
| `072505d` | CLI 路由接入 LangGraph |
| `ac6c42c` | stage-limit 状态转换进入 Graph |
| `02ca0da` | 增加可注入 Action Handlers |
| `8b3f98e` | Handler 贯通 Store 层 |
| `8deba7f` | Graph 接管 loop directive |
| `ea93db8` | waiting-input 迁入 Graph |
| `2badfce` | completion audit 迁入 Graph |
| `63d5a84` | development stage 迁入 Graph |
| `a9ee43f` | recovery 迁入 Graph |
| `ef5c914` | stage-limit 持久化迁入 Graph |
| `cd2fb65` | 删除 legacy 路径 |
| `677c038` | 增加完整控制循环集成测试 |

---

## 11. 迁移中遇到的问题

### 11.1 LangGraph 泛型被推断为 `Never`

表现：

~~~text
Argument 2 to add_node has incompatible type ...
expected _Node[Never]
~~~

原因：

- handler 存储在 dataclass 字段中；
- Mypy 无法将通用 `Callable` 与 LangGraph 的节点 Protocol 对齐。

解决：

- 添加显式节点 wrapper；
- 明确 `AutonomousGraphState` 输入；
- 不使用 `type: ignore`。

### 11.2 精确字符串补丁脆弱

脚本失败的主要原因：

- Ruff 改变函数签名换行；
- 相同代码片段在文件中出现多次；
- 使用整块字符串作为唯一定位条件。

后续修改原则：

1. 优先按函数或类范围定位；
2. 脚本在写盘前完成全部验证；
3. 修改脚本应当幂等；
4. 大段独立模块优先完整覆盖；
5. 复杂源码修改考虑 AST/CST 工具。

### 11.3 CLI 格式化噪声

对 `cli.py` 执行全文件 `ruff format` 会产生大量无关 diff。

本次采用：

- CLI 只做局部文本修改；
- 不格式化整个 `cli.py`；
- 每次提交前单独检查 CLI diff。

### 11.4 意外生成 Diff 文件

一次 Shell 引号错误生成了：

~~~text
tage into LangGraph"
~~~

该文件实际包含 `git diff` 输出，未被 Git 跟踪，确认后已删除。

后续要求：

- 提交信息使用成对引号；
- diff 重定向使用明确路径；
- 提交前检查 `git status --short`。

---

## 12. 当前限制与后续方向

### 12.1 Graph Runtime 生命周期

当前每个 control step 会创建 checkpointer、编译 Graph 并运行一次。

后续可以根据性能数据评估：

- 一次 continuous loop 内复用已编译 Graph；
- 复用 SQLite checkpointer；
- 减少重复构建开销。

没有性能数据前不提前优化。

### 12.2 LangGraph 原生 Interrupt

人工输入仍使用现有 pending/resolution 文件协议。

未来可以研究：

- LangGraph `interrupt()`；
- checkpoint resume；
- CLI 和文件协议兼容；
- 非交互环境下 fallback。

替换前必须保证现有人工决策机制的审计性和可恢复性不下降。

### 12.3 可观测性

后续建议增加：

- 节点开始、结束和耗时日志；
- checkpoint revision；
- action transition history；
- task ID 与 Claude session ID 关联；
- 长阶段健康状态；
- 可选 tracing 接入。

### 12.4 领域模块拆分

Claude-Native Control Plane 重构已经完成以下职责拆分：

~~~text
autonomous_runtime.py
autonomous_stage_execution.py
autonomous_stage_outcome.py
autonomous_development_stage.py
autonomous_recovery.py
autonomous_completion_audit.py
autonomous_plan_runtime.py
~~~

当前职责边界：

- `StageExecutionService` 负责 Claude 调用和调用级状态；
- `StageOutcomeProcessor` 负责共享的阶段结果收敛；
- `DevelopmentStageService` 负责正常新开发阶段；
- `RecoveryService` 负责 fresh finalizer 和异常恢复；
- `CompletionAuditService` 负责计划耗尽后的最终审计；
- Autonomous PLAN Runtime 负责计划选择、同步和阶段推进；
- LangGraph Handler 负责图动作适配和状态转换；
- CLI 负责命令、锁、输出、调用前语义和兼容组装。

本轮不继续提取 `VerificationService` 或 `TaskLifecycleService`。

原因是：

- verification 已有独立底层模块；
- start 与 resume 仍具有不同的命令和 Session 恢复语义；
- 强行统一会增加抽象层和兼容风险；
- 当前主要领域状态机已经离开 CLI；
- 后续结构调整应由真实任务数据驱动，而不是以文件行数为目标。

后续只有在出现新的 API、Use Case 或复用需求时，才重新评估这些抽象。

### 12.5 真实任务回归

合并后至少验证三类真实任务：

1. 单阶段正常完成；
2. 多阶段持续开发并完成；
3. 缺失 handoff，触发 recovery 或人工决策。

需要记录：

- 最终 Autonomous 状态；
- Graph checkpoint；
- `autonomous-state.json`；
- Claude session；
- 实际阶段数量；
- 是否出现重复执行；
- 是否可以从中断状态恢复。

---

## 13. 合并验收清单

验收已完成（回填于 2026-08-25）。迁移已随合并提交 `18db73a`
（`feat: migrate autonomous control loop to LangGraph`，双父
`18d1169` + `2ad79eb`）进入 `main` 的第一父链，里程碑 tag
`autonomous-langgraph-v1` 即指向该合并提交。

合并前：

- [x] 工作区干净；
- [x] 迁移文档已提交；
- [x] `git diff --check main...HEAD` 通过；
- [x] `uv run pytest -q` 全量通过；
- [x] 迁移模块 Ruff 通过；
- [x] 迁移模块 Mypy 通过；
- [x] 无 `legacy` loop directive；
- [x] 无旧兼容路由接口；
- [x] 无 CLI 动作分支；
- [x] 完整控制循环测试通过。

本地合并后：

- [x] 在 `main` 再运行全量测试；
- [x] 检查 merge commit；
- [x] 检查工作区干净；
- [x] 创建迁移里程碑 tag；
- [x] push `main`；
- [x] push tag。

验收证据（2026-08-25 机械核实）：

- 合并提交 `18db73a` 是 tag `autonomous-langgraph-v1` 所指对象，
  且为 `main` 与 `origin/main` 的祖先（合并后 `main` 已前进 136
  个第一父提交）；
- 迁移文档提交 `2ad79eb`、控制循环测试提交 `677c038` 均为合并的
  第二父祖先；
- `src/long_agent_orchestrator/autonomous_graph.py`、
  `autonomous_graph_handlers.py`、`autonomous_graph_store.py`
  存在于 `main`；
- tag 已存在于 `origin`（`refs/tags/autonomous-langgraph-v1`）。

---

## 14. 回滚方式

尚未合并时：

~~~bash
git switch main
~~~

使用 `--no-ff` 合并后，如需完整回滚：

~~~bash
git revert -m 1 <merge_commit>
~~~

回滚后重新运行：

~~~bash
uv run pytest -q
~~~

不建议在共享远程分支上使用 `reset --hard` 重写已经 push 的历史。
