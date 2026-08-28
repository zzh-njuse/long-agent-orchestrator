"""阶段文档交接与新 Session 轮换逻辑。

负责：
- 构建新 session 的 prompt（阶段协议 + 开发文档路径，不重复完整任务描述）
- 构建异常收尾恢复 prompt
- 解析阶段结果（STAGE_COMPLETE / TASK_COMPLETE / 无标记）
- 连续运行循环
"""

from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
    plan_stage_context,
)
from long_agent_orchestrator.autonomous_state import (
    STAGE_COMPLETE_MARKER,
    TASK_COMPLETE_MARKER,
    AutonomousState,
    is_stage_complete,
    is_task_complete,
    set_durable_session_identity,
)
from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.handoff_docs import (
    _AGENT_DIR,
    REQUIRED_HANDOFF_SECTIONS,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    StageResultJsonError,
    StageResultSchemaError,
    StageResultSnapshot,
    load_stage_result,
    stage_result_was_updated,
)
from long_agent_orchestrator.terminal_producer import (
    declare_terminal_producer,
)

# ── 共享阶段护栏 ──


def handoff_heading_contract() -> str:
    """Build the exact HANDOFF heading protocol.

    The heading list comes directly from the validator contract so
    prompt instructions cannot drift from HANDOFF validation.
    """
    required_headings = "".join(
        f"   ## {section}\n"
        for section in REQUIRED_HANDOFF_SECTIONS
    )

    return (
        "8. HANDOFF.md heading contract:\n"
        "   The following level-two headings are protocol "
        "identifiers and MUST appear exactly as written:\n"
        f"{required_headings}"
        "   Do NOT rename, number, decorate, prefix, or append "
        "any text to these headings.\n"
        "   In particular, do NOT add stage IDs, parentheses, "
        "colons, suffixes, prefixes, or emojis.\n"
        "   Invalid example: ## Completed this stage (015)\n"
        "   Valid example: ## Completed this stage\n"
    )


def stage_guardrails() -> str:
    """所有阶段 Prompt 共享的硬规则文本。

    抽取为独立函数，避免初始 Prompt、new_stage_prompt、
    recovery_prompt 三处规则漂移。
    """
    return (
        "## Stage Guardrails (MUST obey)\n"
        "\n"
        "1. One Claude session executes at most ONE development stage.\n"
        "   You MUST NOT proceed to the next stage within this session.\n"
        "2. If HANDOFF.md Human decision has Question other than None:\n"
        "   - You MUST NOT answer the question yourself.\n"
        "   - You MUST NOT treat Recommendation as final authorization.\n"
        "   - You MUST NOT adopt the Fallback immediately.\n"
        "   - You MUST NOT execute work that depends on that decision.\n"
        "   - You MUST NOT write Final Decision, Resolution, Resolved, "
        "Source, or 'Status: Decided' in HANDOFF.md.\n"
        "   - You MUST NOT record a final resolution or decided status "
        "in DECISIONS.md either.\n"
        "   - You MUST NOT output <LONG_AGENT_TASK_COMPLETE>.\n"
        "   - After completing handoff documents, output ONLY this marker "
        "on its own line:\n"
        f"     {STAGE_COMPLETE_MARKER}\n"
        "3. Recommendation is a suggestion for a human, NOT auto-authorization.\n"
        "4. Fallback may ONLY be adopted by the outer orchestrator after a "
        "deadline expires.\n"
        "5. When no human decision is needed, write exactly:\n"
        "   Question: None\n"
        "   Recommendation: None\n"
        "   Fallback: None\n"
        "6. DECISIONS.md rules:\n"
        "   - Read the full existing content first.\n"
        "   - Append new entries ONLY at the end of the file.\n"
        "   - NEVER rewrite the entire file.\n"
        "   - NEVER insert before any existing text (headers, footers, "
        "or body).\n"
        "   - NEVER delete, move, reformat, or reorder existing text.\n"
        "7. Before outputting any stage marker, self-verify:\n"
        "   - The original DECISIONS.md is still an exact prefix of the "
        "current file.\n"
        "   - If a human question is pending, you have NOT resolved it "
        "yourself.\n"
        "   - You have NOT performed any next-stage work.\n"
        f"{handoff_heading_contract()}"
    )


# ── Prompt 构建 ──


def new_stage_prompt(
    repository_path: Path,
    *,
    stage_number: int,
    plan_stage: AutonomousPlanStage | None = None,
) -> str:
    """构建新开发阶段的 prompt。

    不重复嵌入完整 task_description；
    新 session 通过读取 TASK.md 获取需求。
    """
    docs_dir = repository_path / _AGENT_DIR
    plan_context = ""
    if plan_stage is not None:
        plan_context = "\n" + plan_stage_context(plan_stage) + "\n"
    return (
        "You are continuing an autonomous long-running task in a new session.\n"
        "\n"
        "## Stage Protocol\n"
        "\n"
        "You MUST follow this protocol exactly:\n"
        "\n"
        "1. Read the three development documents:\n"
        f"   - {docs_dir / 'TASK.md'}\n"
        f"   - {docs_dir / 'HANDOFF.md'}\n"
        f"   - {docs_dir / 'DECISIONS.md'}\n"
        "2. Check the current git diff, code structure, and test status.\n"
        "3. Verify HANDOFF.md content is still consistent with the code — "
        "do NOT blindly trust the handoff document.\n"
        "4. Follow the authoritative PLAN.json assignment below when present. "
        "Do not silently broaden or replace it.\n"
        "5. Develop, test, and fix autonomously.\n"
        "6. Before ending this stage, re-read TASK.md to align with requirements.\n"
        "7. Check for: requirement gaps, direction drift, duplicate "
        "implementation, temporary patch accumulation, and test gaps.\n"
        "8. Fix any issues found before proceeding.\n"
        "9. Update HANDOFF.md and DECISIONS.md.\n"
        "10. If the overall task is NOT yet complete, and handoff docs are "
        "updated, output this marker on its own line:\n"
        f"   {STAGE_COMPLETE_MARKER}\n"
        "11. If the ENTIRE task is complete and finally verified, output this "
        "marker on its own line:\n"
        f"   {TASK_COMPLETE_MARKER}\n"
        "\n"
        f"{stage_guardrails()}"
        f"{plan_context}"
        "\n"
        "## Important Rules\n"
        "\n"
        "- Do NOT execute git commit, git reset, or git clean.\n"
        "- Keep HANDOFF.md concise — do not write full execution logs.\n"
        "- In the Human decision section of HANDOFF.md, write 'None' "
        "if no human decision is needed.\n"
        "- DECISIONS.md must only be preserved or appended, never cleared.\n"
        f"- This is stage #{stage_number}.\n"
        "\n"
        f"Expected stage_number: {stage_number}\n"
        "Before ending this call, create or update docs/agent/STAGE_RESULT.json.\n"
        "The file, not response markers, is the authoritative stage result.\n"
    )


def recovery_prompt(
    repository_path: Path,
    *,
    expected_stage_number: int | None = None,
    plan_stage: AutonomousPlanStage | None = None,
    interruption_context: str | None = None,
    recovery_failure: str | None = None,
    verification_result_path: Path | None = None,
) -> str:
    """构建独立 finalizer prompt。

    当开发调用达到 max_turns，或连续模式下缺少合法
    STAGE_RESULT.json 时，外层启动一个全新 Claude session。
    finalizer 只负责审查当前工作、读取外部验证结果并完成交接，
    不恢复原开发 session，也不继续扩展功能范围。
    """
    docs_dir = repository_path / _AGENT_DIR
    plan_context = ""
    if plan_stage is not None:
        plan_context = "\n" + plan_stage_context(plan_stage) + "\n"
    stage_number_line = ""
    if expected_stage_number is not None:
        stage_number_line = f"\nExpected stage_number: {expected_stage_number}"

    verification_section = ""
    if verification_result_path is not None:
        verification_section = (
            "\n"
            "## Authoritative External Verification\n"
            "\n"
            f"Read this report: {verification_result_path}\n"
            "This report is the sole authority for verification status.\n"
            "Do not execute or repeat any verification command.\n"
        )

    recovery_failure_section = ""
    if recovery_failure:
        recovery_failure_section = (
            "\n"
            "## Authoritative Recovery Failure\n"
            "\n"
            "The outer orchestrator rejected the previous "
            "handoff for the exact reason below:\n"
            "\n"
            f"{recovery_failure}\n"
            "\n"
            "You MUST fix every listed recovery error in the "
            "agent documents. Do not merely summarize or "
            "restate the error.\n"
            "After editing, re-read the affected files and "
            "confirm that each exact protocol requirement is "
            "satisfied before writing STAGE_RESULT.json.\n"
        )

    interruption_section = ""
    if interruption_context:
        interruption_section = (
            "\n"
            "## Previous Session Interruption Context\n"
            "\n"
            "This is a recovery operation, not a fresh task start.\n"
            "The previous Claude session was interrupted before a reliable "
            "handoff was recorded.\n"
            "\n"
            f"{interruption_context}\n"
            "\n"
            "Before making any changes:\n"
            "1. Inspect the current repository state.\n"
            "2. Review git diff and existing agent documents.\n"
            "3. Continue from existing work instead of restarting.\n"
        )

    return (
        "You are an independent stage finalizer in a fresh Claude session.\n"
        "The previous development session ended before a reliable stage handoff "
        "was recorded.\n"
        "Do not continue the previous session and do not begin the next stage.\n"
        "\n"
        "## Finalizer Protocol\n"
        "\n"
        "You are not a development agent. You are a recovery agent.\n"
        "Your only goal is to produce a truthful recovery handoff.\n"
        "\n"
        "Perform only this bounded sequence:\n"
        "1. Read TASK.md, PLAN.json when present, HANDOFF.md, DECISIONS.md, "
        "and inspect the current git diff.\n"
        "2. Determine exactly what the interrupted development session changed "
        "for the current stage.\n"
        "3. Read the authoritative external verification report supplied "
        "below. Do not execute verification commands yourself.\n"
        "4. Record its exact status, failed commands, exit codes, and actionable "
        "error tails truthfully in the handoff.\n"
        "5. Immediately update the recovery handoff:\n"
        f"   - {docs_dir / 'HANDOFF.md'}\n"
        "   - docs/agent/STAGE_RESULT.json\n"
        "6. Preserve DECISIONS.md. Append only when an actual durable decision "
        "must be recorded.\n"
        "7. If external verification failed, record verification.passed=false "
        "and leave repair work for a later development session.\n"
        "8. Use task_complete only when the entire original task is complete and "
        "the external verification report passed.\n"
        "\n"
        f"{stage_guardrails()}"
        f"{plan_context}"
        f"{verification_section}"
        f"{recovery_failure_section}"
        f"{interruption_section}"
        "\n"
        "## Finalizer Restrictions\n"
        "\n"
        "- Do NOT start a new development stage.\n"
        "- Do NOT resume or imitate the previous session's unfinished train "
        "of thought.\n"
        "- Do NOT modify implementation or test code, even for a seemingly "
        "small correction.\n"
        "- Do NOT run tests, builds, linters, type checks, or any other "
        "verification command.\n"
        "- Do NOT perform refactors, research, feature implementation, or "
        "exploratory debugging.\n"
        "- Do NOT create temporary debugging or reproduction scripts under "
        "/tmp or elsewhere.\n"
        "- Do NOT invent extra verification commands, ad hoc experiments, or "
        "manual reproductions.\n"
        "- Do NOT investigate a verification failure beyond recording its "
        "first actionable error.\n"
        "- Do NOT adopt a Recommendation as a final human decision.\n"
        "- Do NOT execute git commit, git reset, or git clean.\n"
        f"{stage_number_line}\n"
        "The STAGE_RESULT.json file, not response markers, is authoritative.\n"
    )


def completion_audit_prompt(
    repository_path: Path,
    *,
    expected_stage_number: int,
) -> str:
    """Build a fresh-session audit prompt after PLAN.json is exhausted."""

    docs_dir = repository_path / _AGENT_DIR
    return (
        "You are the independent final completion auditor for an autonomous "
        "long-running task. All persistent PLAN.json stages are marked "
        "completed, but the previous development session did not close the "
        "overall task.\n\n"
        "## Completion Audit Protocol\n\n"
        "1. Read TASK.md, PLAN.json, HANDOFF.md, and DECISIONS.md.\n"
        "2. Inspect the full current git diff and repository state.\n"
        "3. Check every original requirement against the actual implementation.\n"
        "4. Run the broad final verification appropriate for the repository.\n"
        "5. Do not begin another planned feature stage or broaden scope.\n"
        "6. You may make only small corrections directly required for truthful "
        "final verification.\n"
        "7. Update HANDOFF.md and append DECISIONS.md only when necessary.\n"
        "8. Write STAGE_RESULT.json with task_complete only when the entire "
        "original task is complete and verification.passed is true.\n"
        "9. If completion cannot be verified, use stage_complete, describe the "
        "remaining issue truthfully, and do not claim task completion.\n\n"
        f"Task: {docs_dir / 'TASK.md'}\n"
        f"Plan: {docs_dir / 'PLAN.json'}\n"
        f"Handoff: {docs_dir / 'HANDOFF.md'}\n"
        f"Decisions: {docs_dir / 'DECISIONS.md'}\n\n"
        f"{stage_guardrails()}"
        "\n## Completion Audit Restrictions\n\n"
        "- Do NOT create new PLAN.json stages.\n"
        "- Do NOT change PLAN.json runtime status or completed stages.\n"
        "- Do NOT execute git commit, git reset, or git clean.\n"
        f"- Expected stage_number: {expected_stage_number}.\n"
        "The outer orchestrator appends the authoritative structured result "
        "contract.\n"
    )


# ── 阶段结果解析 ──


class StageResult:
    """阶段执行结果分类。

    kind 取值：
    - "task_complete": 整体任务完成
    - "stage_complete": 当前阶段完成
    - "stage_result_invalid": 结构化结果无效（缺失、未更新、JSON 错误、
      Schema 错误、stage_number 不匹配等）
    - "no_marker": 旧语义，已废弃，仅用于向后兼容的单元测试
    """

    __slots__ = ("kind",)

    def __init__(self, kind: str) -> None:
        self.kind = kind

    @property
    def is_task_complete(self) -> bool:
        return self.kind == "task_complete"

    @property
    def is_stage_complete(self) -> bool:
        return self.kind == "stage_complete"

    @property
    def is_no_marker(self) -> bool:
        """已废弃：仅用于向后兼容的旧单元测试。

        主运行路径不再使用 no_marker 语义。
        结构化结果无效时使用 is_stage_result_invalid。
        """
        return self.kind == "no_marker"

    @property
    def is_stage_result_invalid(self) -> bool:
        """结构化阶段结果无效。"""
        return self.kind == "stage_result_invalid"

    @property
    def is_valid_completion(self) -> bool:
        """是否为有效完成（stage_complete 或 task_complete）。"""
        return self.kind in ("stage_complete", "task_complete")


TASK_COMPLETE_RESULT = StageResult("task_complete")
STAGE_COMPLETE_RESULT = StageResult("stage_complete")
NO_MARKER_RESULT = StageResult("no_marker")
STAGE_RESULT_INVALID = StageResult("stage_result_invalid")


def parse_stage_result(result_text: str) -> StageResult:
    """解析 Claude 输出中的阶段标记。

    .. deprecated::
        主运行路径不再调用此函数。
        阶段完成状态由 STAGE_RESULT.json 决定，而非回复 Marker。
        保留此函数仅供旧纯单元测试或日志兼容使用。
        不得作为 STAGE_RESULT 缺失时的 fallback。

    TASK_COMPLETE 优先级高于 STAGE_COMPLETE。
    """
    if is_task_complete(result_text):
        return TASK_COMPLETE_RESULT
    if is_stage_complete(result_text):
        return STAGE_COMPLETE_RESULT
    return NO_MARKER_RESULT


# ── 结构化阶段结果解析 ──


def resolve_stage_result_from_json(
    repository_path: Path,
    *,
    expected_stage_number: int,
    snapshot: StageResultSnapshot,
    require_update: bool = True,
) -> tuple[StageResult, str | None, StageResultDocument | None]:
    """从 STAGE_RESULT.json 解析阶段结果。

    这是主运行路径中唯一的事实来源。
    Claude 回复中的 Marker 不参与状态转换。

    Args:
        repository_path: 目标仓库路径。
        expected_stage_number: 期望的 stage_number（state.stage_count + 1）。
        snapshot: 本次 Claude 调用前的 STAGE_RESULT.json 快照。
        require_update: 是否要求本次调用必须改写 STAGE_RESULT.json。
            仅 handoff_invalid 的独立 finalizer 可设为 False；此时仍会
            严格验证 JSON schema 和 stage_number。

    Returns:
        (stage_result, last_error, document)
        - stage_result: STAGE_COMPLETE_RESULT / TASK_COMPLETE_RESULT /
          STAGE_RESULT_INVALID
        - last_error: 无效时的具体原因，有效时为 None
        - document: 有效时返回 StageResultDocument，无效时为 None
    """
    # 1. 普通调用必须相对快照更新文件。handoff-only finalizer 可复用
    # development 已写入的结果，但后续仍需通过 schema、stage_number、
    # HANDOFF 和外部 verification 校验。
    if require_update and not stage_result_was_updated(
        repository_path,
        snapshot,
    ):
        if not snapshot.existed:
            reason = "STAGE_RESULT.json was not created by this stage"
        else:
            reason = "STAGE_RESULT.json was not updated by this stage"
        return STAGE_RESULT_INVALID, reason, None

    # 2. 文件已更新，尝试加载并验证
    try:
        doc = load_stage_result(
            repository_path,
            expected_stage_number=expected_stage_number,
        )
    except FileNotFoundError:
        return (
            STAGE_RESULT_INVALID,
            "STAGE_RESULT.json was deleted during this stage",
            None,
        )
    except StageResultJsonError as exc:
        return (
            STAGE_RESULT_INVALID,
            f"STAGE_RESULT.json has invalid JSON: {exc}",
            None,
        )
    except StageResultSchemaError as exc:
        return (
            STAGE_RESULT_INVALID,
            f"STAGE_RESULT.json schema error: {exc}",
            None,
        )

    # 3. 文件合法且 stage_number 匹配，映射 outcome
    if doc.outcome == "task_complete":
        return TASK_COMPLETE_RESULT, None, doc
    if doc.outcome == "stage_complete":
        return STAGE_COMPLETE_RESULT, None, doc

    # 不应到达此处（validate 已约束 outcome 取值）
    return (
        STAGE_RESULT_INVALID,
        f"STAGE_RESULT.json has unexpected outcome: {doc.outcome!r}",
        None,
    )


# ── 状态更新 ──


def update_state_after_stage(
    state: AutonomousState,
    *,
    stage_result: StageResult,
    session_id: str | None,
    is_new_session: bool,
    budget_usage: BudgetUsage,
    log_path: str | None,
    result_text: str,
    failure_kind: str | None,
    last_error: str | None,
    is_recovery_handoff: bool = False,
    invocation_already_accounted: bool = False,
) -> None:
    """根据阶段结果更新 AutonomousState。

    计数语义：
    - segment_count：默认每次 Claude 调用加 1；若调用级记账已由
      AutonomousInvocationService 完成，则本函数不重复增加。
    - stage_count：仅收到有效 STAGE_COMPLETE 或 TASK_COMPLETE 时加 1。
      max_turns、no_marker、API 错误、权限错误、异常收尾失败均不加。
      异常收尾成功输出阶段标记时，为刚才未完成的同一个阶段加一次。

    Mutates state in place.
    """
    result_snippet = (result_text or "")[:2000]

    # 判断是否为有效阶段完成标记
    is_valid_stage_marker = False

    if stage_result.is_task_complete:
        state.status = "completed"
        state.handoff_ready = True
        state.last_stage_result = "task_complete"
        is_valid_stage_marker = True
    elif stage_result.is_stage_complete:
        state.status = "paused"
        state.handoff_ready = True
        state.last_stage_result = "stage_complete"
        is_valid_stage_marker = True
    elif stage_result.is_stage_result_invalid:
        # 结构化结果无效：暂停但不视为错误
        state.status = "paused"
        state.handoff_ready = False
        state.last_stage_result = "stage_result_invalid"
        # last_error 应由调用方在检测到具体原因时设置
    elif failure_kind == "max_turns":
        state.status = "paused"
        state.handoff_ready = False
        state.last_stage_result = "max_turns"
        # max_turns 不是阻塞错误，清空 failure_kind
        failure_kind = None
    elif failure_kind == "context_limit":
        state.status = "paused"
        state.handoff_ready = False
        state.last_stage_result = "context_limit"
        # 上下文保护是主动 session 轮换，不是永久阻塞错误。
        failure_kind = None
    elif failure_kind is not None:
        declare_terminal_producer(
            "stage_runner.apply_stage_failure"
            "#generic_failure_kind"
        )
        state.status = "blocked"
        state.handoff_ready = False
        state.last_stage_result = f"error:{failure_kind}"
    else:
        # 正常完成但无有效结构化结果 → 交接不完整
        state.status = "paused"
        state.handoff_ready = False
        state.last_stage_result = "no_marker"

    # 更新 session 信息
    if session_id is not None:
        # session_generation 仅统计新 Claude session，不统计恢复同一 session。
        # 递增条件：
        # 1. 显式标记为新 session (is_new_session=True)
        # 2. 返回的 session_id 与当前存储的不同（如残留 running 恢复）
        if is_new_session or session_id != state.claude_session_id:
            state.session_generation += 1
        # A3 追加式 Backend 身份（ADR-0001 §2.6）：中性 opaque ref 为
        # 规范身份，legacy Claude session 字段为兼容镜像，二者经
        # 窄辅助函数一致写入（当前唯一后端即 claude）。
        set_durable_session_identity(state, session_id)
        state.current_stage_session_id = session_id

    # Invocation-level accounting may already have been performed by the
    # stage-neutral AutonomousInvocationService. Direct/legacy callers keep
    # the historical behavior by default.
    if not invocation_already_accounted:
        state.segment_count += 1
        state.budget_usage = budget_usage
        state.latest_log_path = log_path
        state.last_result = result_snippet

    # stage_count remains Stage-owned and is never invocation-accounted.
    # 异常收尾成功（is_recovery_handoff=True 且输出标记）为刚才未完成的
    # 同一个阶段增加一次 stage_count，不是新阶段。
    if is_valid_stage_marker:
        state.stage_count += 1

    state.failure_kind = failure_kind
    state.last_error = last_error
