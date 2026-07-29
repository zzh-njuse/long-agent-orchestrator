# ADR-0001：PLAN 修订采用审计先行的可恢复事务

- 状态：已采纳
- 日期：2026-07-29
- 适用范围：持久化 PLAN、人工审批、CLI 与 LangGraph 恢复流程

## 1. 背景

Long Agent Orchestrator 使用持久化 `PLAN.json` 管理长期任务。

模型可以执行当前 PLAN，也可以在任务目标、关键约束或阶段结构发生重大变化时提出修订请求，但不能直接覆盖权威 PLAN。

PLAN 修订必须满足以下要求：

1. 只有重大且确实需要改变 PLAN 的问题才允许请求人工介入。
2. 普通实现困难、测试失败和临时环境问题应由系统自行处理。
3. PLAN 修订必须由人明确批准，不能使用自动 fallback。
4. 人工作出决定后，进程可能在任意持久化步骤之间崩溃。
5. CLI 和 LangGraph 必须遵守相同的恢复语义。
6. 无法证明状态安全时，系统必须阻断，而不能猜测。

## 2. 决策

PLAN 修订采用：

> 持久化事务意图 + 不可变审计 + 幂等状态收敛

正常写入顺序为：

~~~text
保存 human-resolution.json
→ 写入不可变审计
→ 收敛权威 PLAN.json
→ 同步 autonomous-state.json
→ 清理 PLAN_REVISION_REQUEST.json
→ 最后清理 human-resolution.json
~~~

审计必须先于 PLAN 更新。

审计相当于 write-ahead evidence，记录：

- 修订前的权威 PLAN；
- 模型提交的修订请求；
- 人工作出的决定；
- 人工原始回答；
- 预期的结果 PLAN。

## 3. 权威边界

| 数据 | 权威性 | 说明 |
|---|---|---|
| `PLAN.json` | 权威 | 当前有效计划 |
| `PLAN_REVISION_REQUEST.json` | 候选输入 | 模型提出的修订请求 |
| `human-resolution.json` | 事务意图 | 人工已经作出的决定 |
| `plan-revision-history/*.json` | 不可变审计 | 修订前后完整证据 |
| `autonomous-state.json` | 运行状态 | PLAN 执行状态镜像 |
| `pending-human-input.json` | 临时状态 | 正在等待的问题 |
| `human-response.json` | 临时状态 | 尚未消费的回答 |
| `DECISIONS.md` | 人类可读日志 | 不是事务恢复的唯一依据 |

模型无权：

- 直接修改权威 PLAN；
- 自动批准修订请求；
- 覆盖审计记录；
- 将自己的验证声明作为权威结果；
- 用新的模型输出代替已经存在的人工决定。

## 4. 审计规则

审计文件路径为：

~~~text
<task-directory>/
└── plan-revision-history/
    └── <sha256(request_id)>.json
~~~

使用 `SHA-256(request_id)` 作为文件名，防止路径穿越和非法文件名。

同一 `request_id`：

- 内容完全相同：视为幂等成功；
- 内容不同：视为冲突并阻断；
- 已存在的审计不得被覆盖。

## 5. 人工决定

人工回答被解析为：

- `approve`
- `reject`
- `revise`

明确批准别名包括：

- `approve`
- `approved`
- `批准`
- `同意`

明确拒绝别名包括：

- `reject`
- `rejected`
- `拒绝`
- `不同意`

其他非空回答统一解释为 `revise`，防止带条件的自然语言被误判为批准。

## 6. 恢复规则

CLI 和 LangGraph 在正常路由前都必须检查残留的
`human-resolution.json`。

如果其类型为 `plan_revision`，必须优先恢复 PLAN 修订事务，不得启动：

- 新开发阶段；
- completion audit；
- recovery Claude session；
- 其他普通路由。

恢复时：

1. 无审计记录：重新校验请求并创建审计。
2. 有审计记录：校验其与人工决定一致。
3. PLAN 等于 `audit.current_plan`：写入 `audit.resulting_plan`。
4. PLAN 等于 `audit.resulting_plan`：跳过重复写入。
5. PLAN 两者都不等：进入 `blocked`。
6. 请求仍存在：必须与审计中的请求一致。
7. 请求已清理：允许继续同步 state 和清理 resolution。
8. 所有权威状态收敛后才能删除 resolution。

## 7. Fail-closed 原则

以下情况必须阻断：

- task ID 不一致；
- request ID 不一致；
- 人工决定与审计不一致；
- 当前请求与审计不一致；
- PLAN 与审计中的旧、新 PLAN 均不一致；
- 审计无法可靠读取或保存；
- 权威 PLAN 无法可靠加载或写入。

系统不得自动覆盖、猜测或重新让模型生成结果。

## 8. 不采用的方案

### 先更新 PLAN，再写审计

PLAN 可能已经改变，但没有可靠证据说明谁批准了什么。

### 人工决定只保存在内存

在回答消费后、PLAN 应用前崩溃，会永久丢失审批决定。

### PLAN 修订使用 deadline 或 fallback

重大计划变化必须得到明确人工批准，不能因超时自动生效。

### 通过模型重新生成中间状态

模型输出不能替代已有人工决定和不可变审计。

## 9. 后果

正面影响：

- 人工决定在崩溃后不会丢失；
- PLAN 修订可以幂等恢复；
- 审计不可覆盖；
- CLI 和 LangGraph 保持一致；
- 异常状态不会误启动 Claude；
- 该模式可复用于部署审批和回滚。

代价：

- 多文件事务状态机更加复杂；
- 必须覆盖多个中间持久化状态；
- 每个新运行入口都必须接入恢复前置检查；
- 需要故障注入测试；
- 当前实现需要后续结构性拆分。

## 10. 实现位置

- `human_input_runtime.py`
  - 保存人工决定；
  - 保留 PLAN 修订事务意图。
- `plan_revision_audit.py`
  - 不可变审计；
  - 原子创建；
  - 幂等与冲突检测。
- `plan_revision_resolution.py`
  - 人工决定解析；
  - PLAN 合并；
  - 审计驱动收敛；
  - 恢复状态准备。
- `cli.py`
  - CLI resume 前置恢复。
- `autonomous_graph_store.py`
  - LangGraph 路由前置恢复。
- `autonomous_graph_handlers.py`
  - waiting-input 专用处理。

## 11. 验证要求

任何修改本机制的变更都必须通过：

~~~bash
uv run ruff check .
uv run mypy src/long_agent_orchestrator
uv run pytest -q
git diff --check
~~~

并保留以下恢复测试：

- resolution 已保存但 audit 未写；
- audit 已写但 PLAN 未更新；
- PLAN 已更新但 request 未清理；
- request 已清理但 state 未同步；
- state 已暂停但 resolution 仍残留；
- PLAN 与审计合法状态均不匹配；
- CLI 不得误启动 Claude；
- LangGraph 必须优先进入恢复路径。
