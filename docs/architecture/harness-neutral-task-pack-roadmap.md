# Harness-Neutral Task Pack 总体设计与演进路线

Status: **Track A implemented and validated; Track B onward proposed**
归档日期: 2026-08-27

## 0. 文档地位

本文归档项目下一阶段的总体方向，不改变当前运行时合同，也不代表路线图中的能力已经实现。

- 当前用户合同仍以 `README.md`、`PROTOCOL.md` 和现有实现为准。
- 既有冻结裁决与禁区仍以 `docs/tasks/recovery_architecture_master_implementation.md`
  和 `docs/tasks/architecture_followup_plan.md` 为准；本文不得覆盖它们。
- 当前已实现 HarnessBackend、ClaudeBackend 和离线 ScriptedBackend；
  A1–A4 验收记录见 §0.1。唯一真实 Backend 仍是 Claude Code。
  Task Pack SDK、第二个真实 Backend 和跨 Harness 验证尚未实现。
- 对外描述必须区分 `implemented`、`validated`、`designed` 与 `planned`。

### 0.1 Track A0 产出（2026-08-27，design/inspection only）

A0 代码级侦察与边界裁决已完成（未实施任何运行时变更）：

- 逐符号耦合清单：`docs/architecture/harness-backend-coupling-inventory.md`
- v0 Backend 边界裁决：`docs/architecture/ADR-0001-harness-backend-boundary.md`
- A1–A4 实施计划：`docs/tasks/harness_backend_a1_a4_implementation_plan.md`

A0 修正的两处本档案假设（详见清单 §5 与 ADR §3）：`HarnessBackend` v0 为
**同步**单一 `invoke` 接口（现行运行时全同步线程模型，async 形态推迟；§5.2
的 async 最小接口草案已在原处标注 superseded）；core 需要**少量规范化增量
事件**（usage/model activity/tool phase/api retry），不能是
outcome-only——`progress_monitor` 与 `context_guard` 的超时/上下文策略依赖
逐事件事实。A1–A4 已于 2026-08-27 全部实现并通过各自聚焦测试与全量门禁
（Track A 完成）：A1 中性契约、A2 ClaudeBackend 行为等价迁移、A3 持久
Backend 身份/resume 兼容门/幂等终态重放、A4 ScriptedBackend + 共享 contract
suite + 静态 import guard + README 能力状态。同日复审修正（fix-forward）：Controller 决策以规范化
`ExecutionOutcome` 字段为唯一权威（raw payload 仅数据）、重放账本为任务生命周期集合（拒绝
非相邻/重启后重复）、opaque session ref 实际驱动 resume（legacy 回退+同步清空）、显式取消返回
`cancelled`（保留 drain 证据）。跨 Harness 兼容性仍未验证
（唯一真实 Backend 仍为 Claude；见 §10 与 §13 状态口径）。

## 1. 项目重新定位

项目现有阶段可以定位为：一次对 coding harness 基本构成与 Goal-like 长程执行
控制的系统工程实践。已经探索的重点包括任务状态持久化、计划与交接、失败分类、
恢复、人工权威边界、外部验证和完成判定。

Claude Code 的 `/goal` 已把“停止后判断目标是否完成，未完成则继续”的通用循环
产品化；其公开文档说明了行为与基本机制，但 Claude Code 核心并不是一个可直接复用的
宽松许可证开源实现。因此，继续把“能持续推进”本身作为差异化并不充分。

后续工程价值转向两层：

1. 把 Claude 从架构地基降为一个执行适配器，使编排核心面向 Harness 能力而不是
   Claude 事件和会话语义；
2. 把特定任务的约束、失败语义、证据、验收、恢复与回滚封装为可发布、可测试、
   可跨 Harness 适配的 **Task Pack**。

一句话定位：

> 这是一个面向受约束长程任务的控制与验证层：底层 Harness 负责执行，Task Pack
> 固化领域任务合同，Runtime 掌握生命周期、证据与完成权威。

## 2. Task Pack 与 Claude Skill / Hook / MCP 的真实区别

不能把差异描述为“Claude 做不到”。Claude Skill、Hook、MCP 和 Plugin 完全可能组合出
相同能力；Task Pack 的价值在于工程组织形式和跨宿主合同，而不是功能独占。

| 维度 | Claude Skill / Hook / MCP 组合 | Task Pack 目标 |
|---|---|---|
| 主要载体 | 指令、Hook 与工具配置 | Schema、代码、配置、测试和 fixtures |
| 约束对象 | 主要指导模型，也可由 Hook 执行检查 | 同时约束模型与宿主 Runtime |
| 生命周期 | 由 Claude 环境组合和触发 | Pack 显式声明 prepare/execute/verify/recover/rollback |
| 完成权威 | 可通过 Hook 强化，但组合方式分散 | verifier、证据要求和完成门由 Runtime 强制 |
| 可移植性 | 通常绑定 Claude 的事件和扩展模型 | 目标是绑定抽象 capability，不绑定具体 Harness |
| 可测试性 | 可以测试，但没有天然统一的包级规范 | 每个 Pack 必须带 conformance fixtures |
| 版本追踪 | 常随插件文件或宿主配置演进 | Pack 版本进入任务状态、恢复兼容和证据链 |

真正可辩护的主张是：

> Task Pack 把原本分散在 Skill、Hook、MCP、脚本与 CI 中的任务知识，统一为一个
> 与 Harness 解耦、可版本化、可发布、可离线验证的任务合同。

要使这句话成立，第一版必须满足四个硬条件：

1. Runtime 不按具体 Task 名称写分支；
2. Pack 不能自行宣布任务完成，也不能绕过统一验证门；
3. 至少有两个结构不同的参考 Pack 复用同一 Runtime；
4. Pack 有失败注入与 conformance fixtures，而不只是 prompt 模板。

将来可以由 Task Pack 生成或适配 Claude Skill/Hook、DeepSeek Harness plugin/preset、
Codex skill/config 等宿主配置；这属于扩展方向，不是第一版承诺。

## 3. 目标架构与权威边界

```text
Task Pack SDK
  ├─ manifest / schemas / constraints
  ├─ failure taxonomy / recovery / rollback
  └─ verifier / evidence / conformance fixtures
                    │
                    ▼
Minimal Orchestration Runtime
  ├─ lifecycle state machine
  ├─ budgets / persistence / idempotency
  ├─ evidence ledger / completion gate
  └─ human authority boundary
                    │
                    ▼
HarnessBackend Port
  ├─ ClaudeBackend
  ├─ ScriptedBackend (offline contract tests)
  └─ FutureBackend (second real harness)

Conformance & Fault Lab ──横向验证 Backend 和 Task Pack
```

权威关系保持不变：

- Backend 负责执行、会话与工具调用，不拥有任务完成权；
- Task Pack 定义任务合同，不拥有全局生命周期转换权；
- Controller/Runtime 独占记账、路由、预算、恢复和完成提交；
- verifier 给出验证事实，只有 Runtime 能据此提交完成；
- 人工决定仍是需求、范围、安全与例外授权的最高权威；
- 模型输出只能诊断或建议，不能更改 Requirements、Acceptance、scope 或 safety。

## 4. 非目标

- 不直接调用裸模型 API 重造完整 coding harness；
- 不承诺替代 Claude Code、Codex、OpenHands 等成熟执行产品；
- 不追求把不同 Harness 的所有事件逐字段做无损并集；
- 不把 Task Pack 降格为另一种 prompt/skill 文件格式；
- 不以“接口存在”冒充“第二个真实 Backend 已验证”。

## 5. Track A：去 Claude 硬绑定

### 5.1 难度判断

接口级解耦属于中等工程重构，不是研究突破，也不是改一个类名即可完成。当前 Claude
语义横跨启动、resume、消息历史、tool call/result、流事件、取消、错误分类、usage、
artifact 与持久化 session id；难点是统一语义和兼容历史状态，而非定义接口本身。

合理交付顺序是：先把 Claude 变成默认 Adapter，再接第二个成熟 Harness；不为了叙事
直接以 GLM API 重建 agent loop、工具协议、上下文压缩、权限和 MCP。

### 5.2 Backend v0 类型

核心类型建议包括：`BackendId`、`BackendCapabilities`、`HarnessSessionRef`、
`ExecutionRequest`、`TurnRequest`、`ExecutionOutcome`、`BackendFailure`、`Usage`
和 `Artifact`。

最小接口：

> **⚠️ SUPERSEDED by ADR-0001（2026-08-27）**：下方 async
> `start`/`execute`/`resume`/`cancel` 最小接口草案已被
> `docs/architecture/ADR-0001-harness-backend-boundary.md` 取代。裁决后的 v0 形态：
> **同步**单一 `invoke(request) -> outcome`（可选携带前置 `HarnessSessionRef`，
> 会话创建与执行合一），加面向活动调用的 `cancel(invocation_id)`（幂等、所有
> Backend 必备）；`call_kind` 在请求侧，session ref 纯 opaque。本代码块按归档
> 原文保留，仅作历史参考，不再代表设计方向。

```python
class HarnessBackend(Protocol):
    @property
    def backend_id(self) -> str: ...

    def capabilities(self) -> BackendCapabilities: ...

    async def start(self, request: ExecutionRequest) -> HarnessSessionRef: ...

    async def execute(
        self,
        session: HarnessSessionRef,
        request: TurnRequest,
    ) -> ExecutionOutcome: ...

    async def resume(self, session: HarnessSessionRef) -> ExecutionOutcome: ...

    async def cancel(self, session: HarnessSessionRef) -> None: ...
```

协议规则：

- `HarnessSessionRef` 对 core 不透明，provider session id 只能由 Adapter 解释；
- core 不解析 Claude 专属 event、result 或错误文本；
- 请求使用 Backend 未声明的能力时，必须在调用前抛出
  `UnsupportedCapability`，不得启动进程或静默模拟成功；
- 原始 provider payload 只作诊断证据，不得成为控制流事实；
- 归一化失败仍保留 provider、原始 code、retry-after 和断流位置等 provenance；
- capability 由 Backend 声明，Task Pack 只能提出要求，不能伪造能力。

### 5.3 ClaudeBackend 边界

以下内容全部收敛进 `backends/claude/`：

- Claude CLI/SDK 启动参数和环境发现；
- session create/resume 与 Claude session id 映射；
- stream event、tool call/result 和最终结果解析；
- Claude/ModelArts 特有错误到 `BackendFailure` 的归一化；
- cancel、usage、artifact 与原始诊断信息采集；
- Claude capability 声明及不支持能力的明确降级。

Controller、状态机、验证器、证据账本和恢复策略不得 import Claude 类型。

### 5.4 状态兼容

- 新状态写入 `{backend_id, opaque_session_ref, backend_contract_version}`；
- 旧档案中的 Claude session 字段由 ClaudeBackend 兼容读取，不做破坏性迁移；
- resume 前校验 Backend id、合同版本与 Pack 版本；
- 重放必须有稳定 invocation/turn id，重复结果只记一次；
- Backend 或 Pack 不兼容时 fail closed 到显式人工处理，而不是猜测恢复。

### 5.5 可验证的解耦门槛

Track A 只有同时满足以下条件才算完成：

1. `HarnessBackend` 和归一化类型已实现；
2. 现有 Claude 路径全部经 `ClaudeBackend`；
3. `ScriptedBackend` 可离线重放成功、限流、上下文超限、断流、取消和重复结果；
4. Backend contract tests 对 ClaudeBackend 与 ScriptedBackend 使用同一套断言；
5. 静态 import guard 禁止 core 引用 Claude 模块；
6. 旧 Claude 状态恢复测试通过；
7. README 明确“真实 Backend 目前有几个”，不把接口可替换性写成跨产品兼容性。

完成 Track A 后可准确表述：

> 编排核心已从 Claude 类型与事件语义中解耦；Claude 是默认执行适配器，离线
> ScriptedBackend 用于验证后端合同。若尚未接入第二个真实 Harness，则跨产品兼容性
> 仍未验证。

## 6. Track B：Task Pack SDK v0

### 6.1 包结构

```text
task-packs/example-task/
├── task.yaml
├── instructions.md
├── input.schema.json
├── evidence.schema.json
├── pack.py
├── constraints.py
├── failures.py
├── verifier.py
├── recovery.py
├── rollback.py
└── tests/
```

最小 manifest：

```yaml
api_version: taskpack/v0
name: example-task
version: 0.1.0
entrypoint: pack.py
capabilities:
  required:
    - workspace.read
    - workspace.edit
    - shell.execute
completion:
  verifier_required: true
  evidence_required: true
```

### 6.2 Pack 协议

```python
class TaskPack(Protocol):
    def prepare(self, task_input, runtime_context): ...
    def phases(self): ...
    def instructions(self, phase, state): ...
    def constraints(self, phase, state): ...
    def classify_failure(self, observation): ...
    def recover(self, failure, state): ...
    def verify(self, candidate, evidence): ...
    def rollback(self, failed_attempt, state): ...
```

### 6.3 Pack 不得越过的边界

Pack 不得：

- 直接提交 completed；
- 绕过 verification preflight 或证据门；
- 创造 Controller 未批准的新 recovery route；
- 修改 Requirements、Acceptance、scope 或 safety；
- 让自由文本成为生命周期权威；
- 绕过 human-required 状态或超时替人作决定；
- 私自增加开发尝试预算；
- 把 unknown/ambiguous failure 解释为成功。

第一步迁移现有行为为 `LegacyTaskPack`，要求行为逐字节/逐事件兼容；只有该适配层稳定后，
才允许增加第一个原生 Pack。

## 7. Track C：Conformance & Fault Lab

该层是 Task Pack 不只是“插件脚手架”的主要证据。至少覆盖：

- Backend：start/resume/cancel、流事件顺序、tool call/result 配对、断流、幂等重放、
  usage 与 artifact；
- Failure：限流、provider error、上下文超限、进程崩溃、超时、输出损坏、验证设施故障；
- Runtime：预算耗尽、checkpoint 恢复、重复提交、证据缺失、Pack/Backend 版本不兼容；
- Pack：输入 schema、capability 缺失、约束违反、verifier 失败、recovery 与 rollback；
- Authority：模型 prose、Pack、Backend 均不能越权改变产品事实或完成状态。

测试采用确定性脚本事件与 golden fixtures，默认不消耗真实模型 token。真实 Harness
矩阵只做低频兼容验证，不承担日常回归。

## 8. 两个参考 Task Pack

为了证明抽象不是只服务一个任务，至少实现两个结构不同的 Pack：

1. **依赖升级 Pack**：版本发现、兼容约束、变更、测试、漏洞/弃用证据、失败回滚；
2. **结构化迁移 Pack**：schema 或 API 迁移、影响面枚举、分阶段修改、双读/兼容验证、
   数据或代码回滚。

二者必须共享同一 Runtime 和 Backend 接口；新增第二个 Pack 不得要求修改 Controller
状态机。若它们只是替换 prompt，则 Task Pack 抽象尚未成立。

## 9. 第二个真实 Harness

第二个真实 Backend 放在接口和离线合同稳定之后。候选应优先选择已经具备 agent loop、
工具、session 与流事件的成熟 Harness，而不是直接接裸 GLM API。

接入验收重点不是“能回复一句话”，而是：

- session create/resume 的真实语义；
- tool call/result 和流事件归一化；
- cancel 是否可观察且幂等；
- 限流、上下文超限、断流和 provider error 分类；
- usage、artifact 与原始 provenance；
- capability 缺失时的明确拒绝或安全降级；
- 同一参考 Pack 在两个真实 Backend 上通过核心 conformance 子集。

只有达到最后一项，才可宣称“跨 Harness 验证”。

## 10. 分阶段路线图

| 阶段 | 交付物 | 当前状态 |
|---|---|---|
| 0 | 本总体设计、术语和状态口径归档 | **design archived** |
| A0 | Claude coupling inventory 与 ADR | **done（2026-08-27）：inventory + ADR-0001 + A1–A4 计划交付；见 §0.1，运行时未变** |
| A1 | Backend Port + 归一化模型 | **implemented + validated（2026-08-27）：中性 contract/types、FailureKind 机械迁移；无 active-path 行为变更，尚无真实 Backend adapter** |
| A2 | ClaudeBackend | **implemented + validated（2026-08-27）：行为等价迁移至 `backends/claude/` + registry 组合根 + Controller 侧 invoker（预算/瞬时重试归 Controller）** |
| A3 | 状态兼容与幂等恢复 | **implemented + validated（2026-08-27）：追加式 backend 身份三元组 + 调用前 `BackendCompatibilityError`（状态字节不变）+ `(invocation_id, attempt_ordinal)` 首达终态账本** |
| A4 | ScriptedBackend + contract tests + import guard | **implemented + validated（2026-08-27）：离线确定性 ScriptedBackend、Claude/Scripted 共享 contract suite、AST import guard（allowlist 恰为 `backends/registry.py`）、README 能力行** |
| B1 | LegacyTaskPack 行为兼容迁移 | planned |
| B2 | Task Pack SDK v0 + loader + version pin | planned |
| C1 | Conformance & Fault Lab | planned |
| D1 | 依赖升级参考 Pack | planned |
| D2 | 结构化迁移参考 Pack | planned |
| E1 | 第二个真实 Harness Backend | planned |

## 11. 最小可信切片与工作量

资源有限时，最值得先做的切片是：

1. 定义 Backend 接口与 normalized failure/event；
2. 把现有 Claude 调用搬进 ClaudeBackend；
3. 增加 ScriptedBackend；
4. 建立同一套 contract tests；
5. 增加 core 禁止 import Claude 的静态门；
6. 写一份语义取舍 ADR；
7. 在 README 加能力状态表。

粗略估计（以熟悉代码库、集中开发计）：

| 工作 | 估计 |
|---|---|
| 设计与 coupling inventory | 0.5–1 天 |
| 薄 ClaudeBackend | 2–4 天 |
| ScriptedBackend + contract tests | 1–3 天 |
| 清理所有 core 依赖并保证历史恢复 | 1–2 周 |
| Task Pack SDK v0 + LegacyTaskPack | 2–4 周 |
| Fault Lab | 1–2 周 |
| 第二个成熟 Harness | 1–3 周 |

这是工程估算，不是承诺日期；具体取决于 Claude 事件语义在现有模块中的扩散程度。

## 12. 成功门与失败信号

以下任一情况出现，都说明路线正在退化：

- Pack 只剩 prompt + hooks，没有 schema、verifier 和 fixtures；
- Runtime 出现按 Pack 名称分支；
- 增加第二个 Pack 必须修改核心状态机；
- 切换 Backend 必须重写 verifier 或 failure taxonomy；
- 日常测试依赖真实模型和高额 token；
- 只有 ClaudeBackend，却宣称已经跨 Harness 验证；
- 只做一个示例和插件模板，就宣称形成平台；
- Pack、Backend 与 Runtime 各自维护一套冲突的产品事实；
- 为了自动化削弱 fail-closed 或 human authority。

## 13. 对外状态口径

统一使用以下词语：

| 状态 | 含义 |
|---|---|
| implemented | 代码已落地，聚焦测试通过 |
| validated | 通过声明范围内的完整/跨实现验证 |
| in progress | 已开工但验收门未过 |
| designed | 接口、边界和验收已归档，尚未实现 |
| planned | 只有排期或方向 |

推荐的项目历史叙事：

> 我最初用这个项目学习 coding harness 的基本构成，并独立探索 Goal-like 的长程
> 执行控制，重点处理持久状态、失败恢复、人工权威与外部验收。随着对 Claude Code
> `/goal` 和插件生态理解加深，我不再把持续循环本身当成差异化，转而设计
> Harness-neutral Backend 与 Task Pack：让成熟 Harness 负责执行，让可测试的任务合同
> 固化特定领域的约束、证据、失败语义和恢复策略。当前仓库中的现有能力与未来设计按
> 状态表明确区分。

这段叙事可以突出判断力与架构演进，但不能把 `designed` 说成 `implemented`。

## 14. 外部事实参考

- Claude Code `/goal`：<https://code.claude.com/docs/en/goal>
- Claude Code LICENSE：<https://github.com/anthropics/claude-code/blob/main/LICENSE.md>

外部产品行为和许可证可能变化；正式面试材料发布前应再次核对官方来源。

## 15. 开工前仍需冻结的决定

2026-09-08 clarification: Backend decisions 1–4 below were resolved in ADR-0001
and A1–A4 (synchronous invoke, normalized incremental events, capability refusal,
legacy resume compatibility). Only the later Task Pack/Harness decisions remain open.

1. Backend v0 是 outcome-only，还是对 core 暴露少量规范化增量事件；
2. `resume` 返回一次恢复结果，还是恢复后继续由 `execute` 驱动；
3. capability 词表与 unsupported 的 fail-closed 表达；
4. 旧 Claude session 字段的兼容期限；
5. Task Pack 的进程内信任模型、签名与依赖隔离；
6. Pack verifier 允许的工具权限；
7. 第一个原生 Pack 的选择与可量化验收；
8. 第二个真实 Harness 的选择与可获得的稳定 API。
