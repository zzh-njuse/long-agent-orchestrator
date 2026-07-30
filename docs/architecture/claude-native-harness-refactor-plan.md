# Claude-Native Harness 重构计划

## 1. 核心定位

`long-agent-orchestrator` 是 Claude Code 外层的长期任务控制器。

Claude Code 负责理解当前阶段、使用工具、修改代码、管理当前 Session
上下文，并自主决定是否使用 Skills、Subagents 或动态工作流。

Orchestrator 负责跨 Session 计划、状态持久化、阶段边界、确定性验证、
异常恢复和最终收敛。

核心原则：

> 不限制 Claude 如何完成当前阶段，但确保长期任务不会丢失、失控、
> 伪完成或无法恢复。

## 2. 已确认的设计决策

1. 保留自定义 LangGraph 控制平面。
2. 不建设通用 Model Profile 系统。
3. 只整理状态和产物读写职责，不引入虚拟 Backend。
4. 上下文治理等待 Delta v3 实际运行反馈后再决定。
5. Completion Audit 能力升级暂时待定。
6. Delta v3 结束后单独验证 Ultra 或动态工作流能力。

## 3. 本轮目标

本轮只重构结构，不增加新能力：

- 减少 CLI 中的业务逻辑；
- 拆分阶段执行、恢复和完成审计职责；
- 让 LangGraph Handler 只负责状态转换和服务调用；
- 集中管理运行时依赖；
- 保持 CLI、状态文件、Prompt 和运行行为兼容；
- 保持完整测试、Ruff 和 Mypy 通过。

## 4. 目标结构

    CLI
    ├── 参数解析
    ├── StartTaskUseCase
    ├── ResumeTaskUseCase
    ├── StatusTaskUseCase
    └── HumanAnswerUseCase
            │
            ▼
    LangGraph Control Plane
            │
            ▼
    Runtime Services
    ├── StageExecutionService
    ├── RecoveryService
    ├── CompletionAuditService
    ├── VerificationService
    └── TaskLifecycleService
            │
            ▼
    Infrastructure
    ├── ClaudeCodeRunner
    ├── AutonomousStateStore
    ├── StageSnapshotStore
    ├── ArtifactStore
    └── Activity / Context / Budget monitors

## 5. 实施顺序

### Phase 0：建立基线

- 创建独立分支和 worktree；
- 运行完整测试、Ruff 和 Mypy；
- 记录当前架构和关键调用链。

### Phase 1：提取运行时上下文

集中管理 task directory、repository、runner factory、logger、上下文监控、
预算设置和验证依赖。

只移动依赖，不改变行为。

### Phase 2：提取 StageExecutionService

集中管理单阶段 Claude 调用、Session 状态、结果解析、验证和结构化返回。

Prompt、重试、日志和状态语义保持不变。

### Phase 3：提取 RecoveryService

集中管理协议修复、fresh finalizer、中断恢复、有效结果复用和恢复计数。

### Phase 4：提取 CompletionAuditService

只移动当前完成审计逻辑，不修改判断标准。

### Phase 5：瘦身 Handler 和 CLI

CLI 只负责参数解析和 Use Case 调用；Handler 只负责图状态转换和 Service
调用。

## 6. 非目标

本轮不做：

- Deep Agents 接入；
- 外部 Subagent 编排；
- Model Profile；
- 虚拟文件系统；
- Context Guard 策略修改；
- LLM Rubric；
- Ultra 启用；
- 状态格式和 CLI 语义修改；
- 无关代码风格重写。

## 7. 验收标准

每一步必须满足：

- 相关测试通过；
- 完整测试通过；
- Ruff 通过；
- Mypy 通过；
- 旧状态可以正常读取；
- CLI 行为不变；
- LangGraph 路由不变；
- 不增加隐式模型调用；
- Diff 仅包含当前阶段内容。

最终要求：

> 代码职责更加清晰，但用户、Claude Code 和持久化状态观察到的行为与
> 重构前一致。

## 8. 后续探索

Delta v3 结束后：

1. 分析上下文压缩和 Context Guard 表现；
2. 验证 Ultra 或动态工作流；
3. 决定是否改进主动收敛；
4. 决定是否升级 Completion Audit；
5. 评估 Claude 原生 Skills 和 Subagents 的激发方式。
