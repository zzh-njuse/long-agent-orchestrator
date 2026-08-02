# Claude-Native Harness 重构总结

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

## 1. 状态

本轮 Claude-Native Control Plane 结构重构已完成。

完成时间：2026-07-30

最终代码基线：

~~~text
ac49d68 refactor: extract autonomous plan runtime
~~~

验证基线：

~~~text
576 passed
Ruff: All checks passed
Mypy: Success in 48 source files
~~~

本轮停止继续拆分运行模块，后续进入 Delta v3 真实任务回归。

## 2. 核心定位

`long-agent-orchestrator` 是 Claude Code 外层的长期任务控制器。

Claude Code 负责：

- 理解当前开发阶段；
- 使用工具修改和验证代码；
- 管理当前 Session 上下文；
- 自主决定是否使用 Skills、Subagents 或其他 Claude 原生能力。

Orchestrator 负责：

- 跨 Session 的计划和状态持久化；
- 阶段边界和确定性验证；
- 长时间调用监控；
- 中断与异常恢复；
- 人工决策协议；
- 最终完成审计和长期任务收敛。

核心原则：

> 不限制 Claude 如何完成当前阶段，但确保长期任务不会丢失、失控、
> 伪完成或无法恢复。

## 3. 已确认的设计决策

1. 保留自定义 LangGraph 控制平面。
2. 不建设通用 Model Profile 系统。
3. 不引入虚拟文件系统或通用存储 Backend。
4. 不改变现有 CLI、Prompt、状态文件和人工决策协议。
5. 上下文治理等待 Delta v3 实际运行反馈。
6. Completion Audit 能力升级暂不纳入本轮。
7. Ultra、动态工作流、Skills 和 Subagents 激发方式在 Delta v3 后评估。

## 4. 最终结构

~~~text
CLI Command Adapters
├── 参数解析与输入校验
├── 任务锁管理
├── 输出与退出码
├── autonomous-start 调用前语义
├── autonomous-resume 调用前语义
└── 兼容包装与依赖组装
             │
             ▼
LangGraph Control Plane
├── 状态路由
├── waiting-input 动作
├── development 动作
├── recovery 动作
├── completion-audit 动作
└── stage-limit 控制
             │
             ▼
Runtime Services
├── AutonomousInvocationContext
├── StageExecutionService
├── StageOutcomeProcessor
├── DevelopmentStageService
├── RecoveryService
└── CompletionAuditService
             │
             ▼
Autonomous PLAN Runtime
├── 选择下一计划阶段
├── 同步 PLAN 与 AutonomousState
├── 应用外部验证结果
├── 推进、重试或阻塞计划阶段
└── 维护 PLAN runtime snapshot
             │
             ▼
Existing Infrastructure
├── Claude Code runner
├── Autonomous state storage
├── LangGraph checkpoint storage
├── stage and PLAN snapshots
├── handoff validation
├── human-input runtime
├── verification commands
├── logging
├── Context Guard
└── budget and activity monitors
~~~

## 5. 已完成阶段

### Phase 0：建立基线

已完成：

- 创建独立分支与 worktree；
- 确认 main、refactor 和 benchmark 仓库边界；
- 运行完整测试、Ruff 和 Mypy；
- 记录原始调用链和行为基线。

### Phase 1：提取运行时上下文

已完成：

- 新增 `AutonomousInvocationContext`；
- 集中保存 task directory、repository 和 Claude executable；
- 保持原有状态与调用语义。

### Phase 2：提取 StageExecutionService

已完成：

- 单次 Claude 调用；
- Session 状态更新；
- Context Guard 和进程监控；
- 结构化阶段结果解析；
- 调用异常与中断状态收尾。

### Phase 3：提取 RecoveryService

已完成：

- recovery 资格判断；
- fresh-session finalizer；
- recovery 次数与状态管理；
- 有效 handoff 和 PLAN 结果应用；
- 中断恢复。

### Phase 4：提取 CompletionAuditService

已完成：

- 计划耗尽检查；
- 完成审计 fresh session；
- PLAN runtime snapshot 保护；
- 最终 `task_complete` 校验；
- 审计后的人工请求处理。

### Phase 5：瘦身 Handler 和 CLI

已完成：

- 提取 `DevelopmentStageService`；
- 提取共享 `StageOutcomeProcessor`；
- start、resume 和 development 统一调用后处理；
- 提取 Autonomous PLAN Runtime；
- LangGraph Handler 保持图状态转换职责；
- CLI 中保留兼容包装器和依赖组装。

原始目标中“CLI 只剩参数解析和 Use Case 调用”未被机械执行。

为保持以下兼容性，CLI 仍保留部分适配层：

- start 与 resume 的调用前语义差异；
- 旧 Session resume 规则；
- 测试 monkeypatch 入口；
- handoff 和 human-input 协议适配；
- 服务工厂和兼容包装器。

这些内容不再包含主要阶段执行状态机。

## 6. 本轮新增模块

~~~text
autonomous_runtime.py
autonomous_stage_execution.py
autonomous_stage_outcome.py
autonomous_development_stage.py
autonomous_recovery.py
autonomous_completion_audit.py
autonomous_plan_runtime.py
~~~

职责分别为：

| 模块 | 职责 |
|---|---|
| `autonomous_runtime.py` | 单次调用共享运行上下文 |
| `autonomous_stage_execution.py` | Claude 调用和调用级状态 |
| `autonomous_stage_outcome.py` | handoff、PLAN、人工请求和 recovery 后处理 |
| `autonomous_development_stage.py` | 正常新开发阶段编排 |
| `autonomous_recovery.py` | fresh finalizer 和异常恢复 |
| `autonomous_completion_audit.py` | 计划耗尽后的最终审计 |
| `autonomous_plan_runtime.py` | PLAN 选择、同步和阶段推进 |

## 7. 行为保持

本轮没有修改：

- CLI 命令名称和参数语义；
- `autonomous-state.json` 格式；
- PLAN schema；
- STAGE_RESULT schema；
- HANDOFF 协议；
- 人工输入 pending/resolution 文件协议；
- Claude Prompt 合同；
- LangGraph 路由判断；
- Session generation 和 stage count 规则；
- Context Guard 策略；
- recovery 和 completion audit 判断标准。

## 8. 未继续抽取的内容

### VerificationService

外部验证能力已有独立 verification 模块。

当前 CLI 仅负责将运行时依赖接入 PLAN 和阶段执行流程，暂时没有必要再增加一层 Service。

### TaskLifecycleService

start 和 resume 包含大量不同的命令语义、锁管理、旧状态兼容和 Session 恢复规则。

在没有新 Use Case 或 API 入口需求时，强行统一会增加抽象复杂度和回归风险。

### Handoff / Human Request Service

handoff 校验和人工请求已有独立底层模块。

当前保留的 CLI 函数主要承担协议适配和 monkeypatch 兼容，不再继续迁移。

## 9. 非目标

本轮没有进行：

- Deep Agents 接入；
- 外部 Subagent 编排；
- Model Profile；
- 虚拟文件系统；
- Context Guard 策略修改；
- LLM Rubric；
- Ultra 启用；
- Prompt 重写；
- 状态 schema 迁移；
- 无关代码格式化。

## 10. 验收结果

最终验证：

~~~text
576 passed
Ruff: All checks passed
Mypy: Success in 48 source files
~~~

最终分支提交：

~~~text
b0c5d25 docs: define Claude-native control plane refactor
7e6e23f refactor: introduce autonomous invocation context
881afa5 refactor: extract autonomous stage result helpers
e2392c6 refactor: centralize autonomous invocation setup
712af6c refactor: extract autonomous stage execution service
31b8135 refactor: extract autonomous recovery service
094a2bd refactor: extract completion audit service
a9c0700 refactor: extract development stage service
a7c0cb5 refactor: unify autonomous stage outcome processing
ac49d68 refactor: extract autonomous plan runtime
~~~

最终要求已满足：

> 代码职责更加清晰，但用户、Claude Code 和持久化状态观察到的行为与
> 重构前一致。

## 11. 下一步

结构重构完成后，不再以减少 `cli.py` 行数为目标。

下一阶段：

1. 合并重构分支；
2. 运行 Delta v3 基准任务；
3. 记录 Session、阶段、PLAN、checkpoint 和上下文数据；
4. 对比重构前 GLM-5.1 基准；
5. 根据真实数据决定是否调整 Context Guard；
6. 单独评估 Ultra、动态工作流、Skills 和 Subagents；
7. 再决定是否增强 Completion Audit 或主动收敛能力。

## 12. 后续增量：环境能力探测

完成 Claude-Native Control Plane 重构和 Delta v3 真实任务回归后，发现一个
运行时事实同步问题：早期 Session 可能因为 MCP 尚未连接而将“外部研究不可用”
写入 PLAN、HANDOFF 或阶段结论；即使后续 MCP 已经连接，新的 Claude Session
仍可能继续沿用旧结论。

为解决该问题，后续增加了调用前环境能力探测。本节属于重构完成后的功能增量，
不修改第 1 节和第 10 节记录的 2026-07-30 历史验收基线。

### 12.1 运行流程

每一次逻辑 Claude 调用执行以下流程：

~~~text
读取上一轮脱敏能力快照
→ 执行 claude mcp list
→ 读取 ~/.claude/settings.json 中的 permissions.allow
→ 生成当前脱敏能力快照
→ 持久化 previous/current 快照
→ 将当前能力和能力变化注入 Prompt
→ 调用 Claude Code
~~~

该流程统一位于 `StageExecutionService`，因此覆盖：

- 正常 development 调用；
- recovery 和 fresh-session finalizer；
- completion audit；
- `autonomous-start` 和 `autonomous-resume` 发起的上述调用。

一次 `BudgetedClaudeRunner` 逻辑调用中的瞬时 API 重试不会重复探测。探测发生
在逻辑调用进入 Runner 之前。

### 12.2 新增模块和职责

| 模块 | 职责 |
|---|---|
| `autonomous_environment_capabilities.py` | 解析 MCP 状态、匹配非交互权限、生成脱敏快照和 Prompt |
| `autonomous_runtime.py` | 执行有超时保护的 `claude mcp list`，读取允许规则，并支持测试探针注入 |
| `autonomous_stage_execution.py` | 调用前刷新能力、轮换 previous/current 快照、持久化并注入 Prompt |
| `autonomous_state.py` | 持久化当前能力、上一轮能力和最近更新时间 |

`EnvironmentCapabilitySnapshot` 只保存：

- MCP server 名称；
- `connected`、`needs_auth`、`pending`、`failed`、`disabled` 或 `unknown`；
- `allowed`、`not_allowed` 或 `unknown`；
- 探针自身的 `success`、`failed`、`timeout` 或 `unknown`。

不会保存：

- MCP URL；
- HTTP header；
- token、API key 或 secret；
- `settings.json` 原文；
- MCP 工具返回的数据。

### 12.3 状态与 Prompt 语义

`AutonomousState` 新增：

~~~text
previous_environment_capabilities
environment_capabilities
environment_capabilities_updated_at
~~~

旧状态文件缺少这些字段时，通过默认值继续兼容加载，不需要状态迁移脚本。

Prompt 中的能力块被定义为当前环境事实。当上一轮状态为 `needs_auth`，本轮变为
`connected` 且权限为 `allowed` 时，Claude 会收到明确的变化说明，并被要求重新
评估 PLAN、HANDOFF、DECISIONS、研究记录或旧 Session 中“外部研究被阻塞”的
结论。

探针失败采用 fail-open 语义：

- 不暂停任务；
- 不触发 recovery；
- 不改变阶段结果；
- 不被解释为目标网站或外部信息源不可用。

### 12.4 测试隔离

大量既有 CLI 测试使用 shell 脚本模拟 Claude Code，并通过执行次数驱动不同阶段。
额外执行 `fake-claude mcp list` 会错误增加这些计数。

测试层通过可注入探针和共享 pytest fixture 隔离该副作用，同时保留三层真实覆盖：

1. Runtime 单元测试验证实际 `subprocess.run(["claude", "mcp", "list"])` 路径；
2. StageExecutionService 测试验证刷新、轮换、持久化和 Prompt 注入；
3. CLI 集成测试验证 `autonomous-start` 首次探测，以及
   `autonomous-resume` 中 `needs_auth → connected` 的变化传播。

### 12.5 增量验收

最终验证：

~~~text
602 passed
Ruff: All checks passed
Mypy: Success in 49 source files
git diff --check: passed
~~~

真实环境冒烟测试结果：

~~~text
MCP probe status: success
tavily: connected
Non-interactive permission: allowed
~~~

序列化快照和注入 Prompt 中均不包含 MCP URL 或认证信息。
