# PLAN 修订事务与崩溃恢复设计

## 1. 设计目标

本文描述持久化 PLAN 修订从模型提出请求、人工审批、审计、应用到崩溃恢复的完整流程。

目标：

1. 模型不能直接覆盖权威 PLAN。
2. 只有重大变化才进入人工审批。
3. 人工决定必须显式，不能自动 fallback。
4. 任意持久化步骤之间崩溃后均可恢复。
5. 重复 resume 不得重复审计或产生不同 PLAN。
6. 无法证明安全时必须阻断。
7. CLI 和 LangGraph 行为必须一致。

## 2. 非目标

当前设计不负责：

- 普通测试失败的修复策略；
- Claude session 内部恢复；
- 修订请求提示词的质量；
- 分布式多节点一致性；
- 数据库级跨文件原子提交；
- 硬件断电后的绝对耐久性。

当前重点是单机 Orchestrator 进程崩溃后的可靠恢复。

## 3. 参与者

### 模型

可以：

- 执行当前 PLAN 阶段；
- 提出 PLAN 修订请求；
- 提供 proposed plan 和修订理由。

不可以：

- 直接修改权威 PLAN；
- 自动批准请求；
- 修改审计历史；
- 用自身验证声明代替外部验证；
- 将普通实现困难升级为 PLAN 修订。

### 人工

负责明确：

- 批准；
- 拒绝；
- 提出修改意见。

### Orchestrator

负责：

- 筛查修订请求；
- 创建无 deadline 的人工 pending；
- 保存人工决定；
- 创建不可变审计；
- 更新或保留 PLAN；
- 同步 autonomous state；
- 清理临时文件；
- 崩溃恢复和冲突阻断。

## 4. 持久化对象

### 4.1 权威 PLAN

~~~text
docs/agent/PLAN.json
~~~

只有 Orchestrator 可以应用批准后的修订结果。

### 4.2 修订请求

~~~text
docs/agent/PLAN_REVISION_REQUEST.json
~~~

请求是候选输入，不是权威状态。

请求至少包含：

- `request_id`
- `task_id`
- `base_revision`
- 请求阶段
- 修订摘要
- 修订理由
- 变化类型
- proposed plan

### 4.3 人工输入文件

~~~text
pending-human-input.json
human-response.json
human-resolution.json
~~~

- pending：正在等待的问题；
- response：尚未消费的原始回答；
- resolution：已经解释完成的持久化决定。

对于 `stage_decision`，resolution 可由通用流程清理。

对于 `plan_revision`，resolution 是事务意图，必须由 PLAN 专用事务最后清理。

### 4.4 审计记录

~~~text
plan-revision-history/<sha256(request_id)>.json
~~~

审计记录包括：

- 旧 PLAN；
- 修订请求；
- 人工决定；
- 人工原始回答；
- 决定时间；
- 结果 PLAN。

## 5. 正常事务流程

~~~text
PLAN 修订请求通过筛查
→ 创建 plan_revision pending
→ 人工提交回答
→ 保存 human-resolution.json
→ 写入 DECISIONS.md
→ 清理 pending 和 response
→ 创建或校验不可变审计
→ 收敛权威 PLAN
→ 同步 autonomous state
→ 清理 PLAN_REVISION_REQUEST.json
→ 清理 human-resolution.json
→ 事务完成
~~~

## 6. 审批语义

### Approve

1. 使用当前 PLAN 和 proposed plan 生成结果 PLAN。
2. 保留未改变阶段的可信运行状态。
3. 重置改变、新增或依赖失效阶段的运行状态。
4. 忽略模型提交的 Orchestrator-owned runtime fields。
5. 审计中的 resulting plan 为批准后的 PLAN。
6. 权威 PLAN 收敛到 resulting plan。

### Reject

1. 当前 PLAN 保持不变。
2. 审计 resulting plan 等于 current plan。
3. 清理当前请求。
4. 记录拒绝决定。

### Revise

1. 当前 PLAN 保持不变。
2. 审计 resulting plan 等于 current plan。
3. 清理当前请求。
4. 模型根据人工反馈创建新的修订请求。
5. 原 request ID 不得被复用于不同内容。

## 7. 恢复前置路由

CLI 和 LangGraph 在普通动作选择前检查：

~~~text
human-resolution.json
~~~

若它存在且类型为 `plan_revision`，将运行状态准备为：

~~~text
status = waiting_input
pending_input_type = plan_revision
last_stage_result = plan_revision_pending_input
handoff_ready = false
~~~

该恢复优先级高于：

- 新开发阶段；
- completion audit；
- recovery session；
- stop-unhandled。

## 8. 恢复状态矩阵

| Resolution | Audit | Request | PLAN | 动作 |
|---|---|---|---|---|
| 有 | 无 | 有且匹配 | current | 创建审计并继续 |
| 有 | 有且匹配 | 有且匹配 | current | 写入 resulting plan |
| 有 | 有且匹配 | 有且匹配 | resulting | 跳过 PLAN 写入 |
| 有 | 有且匹配 | 无 | resulting | 同步 state 并清理 resolution |
| 有 | 有且匹配 | 无 | current | 依据审计完成 PLAN 收敛 |
| 有 | 有 | 有但不匹配 | 任意 | blocked |
| 有 | 有 | 任意 | 既非 current 也非 resulting | blocked |
| 有 | 审计决定不匹配 | 任意 | 任意 | blocked |
| task ID 不匹配 | 任意 | 任意 | 任意 | blocked |
| 无 | 有 | 无 | resulting | 已完成，仅保留历史 |
| 无 | 无 | 无 | 任意 | 无待恢复事务 |

## 9. 崩溃窗口

### 窗口 A：resolution 保存前崩溃

pending 和 response 仍存在，下次继续消费回答。

### 窗口 B：resolution 已保存，audit 未创建

下次 resume 发现事务意图并重新创建审计。

### 窗口 C：audit 已创建，PLAN 未更新

根据审计中的 current/resulting plan 补写 PLAN。

### 窗口 D：PLAN 已更新，state 未同步

PLAN 已等于 resulting plan，跳过重复写入并同步 state。

### 窗口 E：state 已同步，request 未清理

校验 request 与 audit 一致后清理。

### 窗口 F：request 已清理，resolution 未清理

audit 和 resulting plan 足以证明事务已经完成，清理 resolution。

### 窗口 G：PLAN 被其他操作修改

PLAN 与 audit.current_plan 和 audit.resulting_plan 都不一致，进入 blocked。

## 10. 核心不变量

### 身份一致

~~~text
resolution.task_id
= audit.task_id
= request.task_id
= PLAN.task_id
= autonomous_state.task_id
~~~

~~~text
resolution.request_id
= audit.request_id
= request.request_id
~~~

### Revision 一致

批准时：

~~~text
audit.current_plan.revision = request.base_revision
audit.resulting_plan.revision = request.base_revision + 1
~~~

拒绝或要求修改时：

~~~text
audit.resulting_plan = audit.current_plan
~~~

### 决定一致

~~~text
parse(resolution.message) = audit.decision
resolution.message = audit.human_message
resolution.resolved_at = audit.resolved_at
~~~

### 清理顺序

~~~text
human-resolution.json 只有在
PLAN、state 和 request 都已收敛后才能删除
~~~

## 11. 幂等要求

以下操作必须可安全重复：

- 保存相同审计；
- 将 current plan 更新为 resulting plan；
- 发现 PLAN 已经是 resulting plan；
- 同步 autonomous state；
- 清理已不存在的 request；
- 清理已不存在的临时文件；
- CLI 或 LangGraph 重复进入恢复流程。

## 12. 故障分类

### 可重试写入失败

例如一次性文件写入错误。

保留 resolution 和审计证据，下一次 resume 再试。

### 永久内容冲突

例如 PLAN 被其他流程修改，无法匹配审计。

必须进入 blocked，不得自动覆盖。

### 非法事务输入

例如 task ID、request ID、决定或时间戳不一致。

必须进入 blocked。

## 13. 测试矩阵

### 正常路径

- approve 应用修订；
- reject 保留旧 PLAN；
- revise 保留旧 PLAN；
- unchanged stage runtime 保留；
- changed/new stage runtime 重置；
- 模型提交的 runtime fields 被忽略。

### 审计

- round-trip；
- 相同记录幂等；
- 不同记录冲突；
- 路径穿越安全；
- 审计写入失败不修改 PLAN；
- 原子创建失败不留下临时记录。

### 崩溃恢复

- resolution 存在但 audit 不存在；
- audit 存在但 PLAN 仍是 current；
- PLAN 已是 resulting，但 request 仍存在；
- request 已删除；
- state 已 paused，但 resolution 仍存在；
- blocked 状态存在残留事务；
- PLAN 与审计均不匹配；
- request 与审计不匹配；
- 人工决定与审计不匹配。

### 入口一致性

- CLI resume 优先恢复；
- LangGraph control step 优先恢复；
- 恢复期间不得调用 Claude；
- Graph 不得原地修改输入 state。

## 14. 当前结构问题

`plan_revision_resolution.py` 当前同时负责：

- 决定解析；
- PLAN 合并；
- 审计持久化；
- 审计校验；
- 恢复状态准备；
- PLAN 收敛；
- autonomous state 同步；
- 清理和 blocked 处理。

该文件职责已经过多，但当前阶段先完成文档沉淀，不立即重构。

## 15. 后续重构边界

后续重构只拆职责，不改变：

- JSON schema；
- 审计格式；
- approve/reject/revise 语义；
- 持久化顺序；
- CLI 和 LangGraph 恢复优先级；
- blocked 条件；
- public function 行为；
- 当前测试期望。

建议结构：

~~~text
plan_revision_decision.py
    决定解析

plan_revision_merge.py
    approved plan 合并规则

plan_revision_transaction.py
    审计创建和状态收敛

plan_revision_recovery.py
    中断事务识别和恢复

plan_revision_resolution.py
    保留薄的公共入口
~~~

第一轮重构不修改外部 import 路径，可通过旧模块重新导出已移动符号。

## 16. 重构验收标准

1. 不改变任何持久化 schema。
2. 不增加新的状态源。
3. 不改变写入和清理顺序。
4. CLI 与 LangGraph 保持相同语义。
5. 全量测试继续通过。
6. Ruff、Mypy 和 `git diff --check` 通过。
7. 正常 CLI E2E 继续证明不会误调用 Claude。
