"""结构化阶段结果数据模型的单元测试。"""

import json

import pytest

from long_agent_orchestrator.stage_result import (
    SCHEMA_VERSION,
    HumanRequest,
    StageResultDocument,
    StageResultJsonError,
    StageResultSchemaError,
    VerificationResult,
    load_stage_result,
    save_stage_result,
    stage_result_path,
    stage_result_was_updated,
    take_stage_result_snapshot,
    validate_stage_result_document,
)

# ══════════════════════════════════════════════════════════════════
# 辅助：构建合法文档
# ══════════════════════════════════════════════════════════════════


def _make_doc(
    *,
    outcome: str = "stage_complete",
    stage_number: int = 1,
    summary: str = "Completed step 1",
    passed: bool = True,
    commands: list[str] | None = None,
    human_request: HumanRequest | None = None,
) -> StageResultDocument:
    return StageResultDocument(
        schema_version=SCHEMA_VERSION,
        stage_number=stage_number,
        outcome=outcome,
        summary=summary,
        verification=VerificationResult(
            passed=passed,
            commands=commands if commands is not None else ["pytest -q"],
        ),
        human_request=human_request,
    )


def _make_data(**overrides: object) -> dict[str, object]:
    """构建合法的 JSON 字典表示，可按需覆盖字段。"""
    data: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "stage_number": 1,
        "outcome": "stage_complete",
        "summary": "Completed step 1",
        "verification": {
            "passed": True,
            "commands": ["pytest -q"],
        },
        "human_request": None,
    }
    data.update(overrides)
    return data


# ══════════════════════════════════════════════════════════════════
# 1. 合法 stage_complete
# ══════════════════════════════════════════════════════════════════


class TestValidStageComplete:
    def test_basic(self) -> None:
        _make_doc(outcome="stage_complete")
        data = _make_data(outcome="stage_complete")
        result = validate_stage_result_document(data)
        assert result.outcome == "stage_complete"
        assert result.schema_version == SCHEMA_VERSION
        assert result.stage_number == 1
        assert result.verification.passed is True
        assert result.human_request is None


# ══════════════════════════════════════════════════════════════════
# 2. 合法 task_complete
# ══════════════════════════════════════════════════════════════════


class TestValidTaskComplete:
    def test_basic(self) -> None:
        data = _make_data(outcome="task_complete", human_request=None)
        result = validate_stage_result_document(data)
        assert result.outcome == "task_complete"
        assert result.human_request is None


# ══════════════════════════════════════════════════════════════════
# 3. 合法 human_request
# ══════════════════════════════════════════════════════════════════




class TestTaskCompleteVerificationDeclaration:
    def test_preserves_failed_model_verification_claim(self) -> None:
        data = _make_data(
            outcome="task_complete",
            verification={"passed": False, "commands": ["pytest -q"]},
        )

        document = validate_stage_result_document(data)

        assert document.outcome == "task_complete"
        assert document.verification.passed is False
        assert document.verification.commands == ["pytest -q"]

    def test_stage_complete_may_record_failed_verification(self) -> None:
        data = _make_data(
            outcome="stage_complete",
            verification={"passed": False, "commands": ["pytest -q"]},
        )
        result = validate_stage_result_document(data)
        assert result.outcome == "stage_complete"
        assert result.verification.passed is False


class TestValidHumanRequest:
    def test_with_human_request(self) -> None:
        data = _make_data(
            human_request={
                "question": "Which approach?",
                "recommendation": "Option A",
                "fallback": "Option B",
            },
        )
        result = validate_stage_result_document(data)
        assert result.human_request is not None
        assert result.human_request.question == "Which approach?"
        assert result.human_request.recommendation == "Option A"
        assert result.human_request.fallback == "Option B"


# ══════════════════════════════════════════════════════════════════
# 4. 保存后加载保持一致
# ══════════════════════════════════════════════════════════════════


class TestSaveLoadRoundtrip:
    def test_roundtrip(self, tmp_path: pytest.TempPathFactory) -> None:
        doc = _make_doc()
        save_stage_result(tmp_path, doc)
        loaded = load_stage_result(tmp_path)
        assert loaded.schema_version == doc.schema_version
        assert loaded.stage_number == doc.stage_number
        assert loaded.outcome == doc.outcome
        assert loaded.summary == doc.summary
        assert loaded.verification.passed == doc.verification.passed
        assert loaded.verification.commands == doc.verification.commands
        assert loaded.human_request == doc.human_request

    def test_roundtrip_with_human_request(
        self, tmp_path: pytest.TempPathFactory,
    ) -> None:
        doc = _make_doc(
            human_request=HumanRequest(
                question="Which?",
                recommendation="A",
                fallback="B",
            ),
        )
        save_stage_result(tmp_path, doc)
        loaded = load_stage_result(tmp_path)
        assert loaded.human_request is not None
        assert loaded.human_request.question == "Which?"


# ══════════════════════════════════════════════════════════════════
# 5. schema_version 非法
# ══════════════════════════════════════════════════════════════════


class TestSchemaVersionInvalid:
    @pytest.mark.parametrize("bad_sv", [0, 2, -1, "1", 1.0, None])
    def test_invalid(self, bad_sv: object) -> None:
        data = _make_data(schema_version=bad_sv)
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 6. stage_number 为 0、负数、字符串、bool
# ══════════════════════════════════════════════════════════════════


class TestStageNumberInvalid:
    @pytest.mark.parametrize("bad_sn", [0, -1, -100, "1", 1.5, None])
    def test_invalid(self, bad_sn: object) -> None:
        data = _make_data(stage_number=bad_sn)
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_bool_true(self) -> None:
        data = _make_data(stage_number=True)
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_bool_false(self) -> None:
        data = _make_data(stage_number=False)
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 7. 非法 outcome
# ══════════════════════════════════════════════════════════════════


class TestOutcomeInvalid:
    @pytest.mark.parametrize(
        "bad_outcome",
        ["complete", "stage_done", "task_done", "", 123, None],
    )
    def test_invalid(self, bad_outcome: object) -> None:
        data = _make_data(outcome=bad_outcome)
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 8. summary 为空或不是字符串
# ══════════════════════════════════════════════════════════════════


class TestSummaryInvalid:
    @pytest.mark.parametrize("bad_summary", ["", "   ", "\t\n", 123, None])
    def test_invalid(self, bad_summary: object) -> None:
        data = _make_data(summary=bad_summary)
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 9. verification.passed 不是 bool
# ══════════════════════════════════════════════════════════════════


class TestVerificationPassedInvalid:
    @pytest.mark.parametrize("bad_passed", [1, 0, "true", None, "yes"])
    def test_invalid(self, bad_passed: object) -> None:
        data = _make_data(
            verification={"passed": bad_passed, "commands": ["pytest -q"]},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 10. commands 不是 list
# ══════════════════════════════════════════════════════════════════


class TestCommandsNotList:
    @pytest.mark.parametrize("bad_commands", ["pytest", 123, None, {"0": "pytest"}])
    def test_invalid(self, bad_commands: object) -> None:
        data = _make_data(
            verification={"passed": True, "commands": bad_commands},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 11. commands 包含非字符串或空字符串
# ══════════════════════════════════════════════════════════════════


class TestCommandsInvalidItems:
    def test_non_string_item(self) -> None:
        data = _make_data(
            verification={"passed": True, "commands": [123]},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_empty_string_item(self) -> None:
        data = _make_data(
            verification={"passed": True, "commands": [""]},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_mixed_valid_and_empty(self) -> None:
        data = _make_data(
            verification={"passed": True, "commands": ["pytest -q", ""]},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 12. human_request 缺字段
# ══════════════════════════════════════════════════════════════════


class TestHumanRequestMissingFields:
    def test_missing_question(self) -> None:
        data = _make_data(
            human_request={"recommendation": "A", "fallback": "B"},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_missing_recommendation(self) -> None:
        data = _make_data(
            human_request={"question": "Q?", "fallback": "B"},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_missing_fallback(self) -> None:
        data = _make_data(
            human_request={"question": "Q?", "recommendation": "A"},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_empty_object(self) -> None:
        data = _make_data(human_request={})
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 13. human_request 字段为空
# ══════════════════════════════════════════════════════════════════


class TestHumanRequestEmptyFields:
    def test_empty_question(self) -> None:
        data = _make_data(
            human_request={"question": "", "recommendation": "A", "fallback": "B"},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_whitespace_only_question(self) -> None:
        data = _make_data(
            human_request={"question": "   ", "recommendation": "A", "fallback": "B"},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_empty_recommendation(self) -> None:
        data = _make_data(
            human_request={"question": "Q?", "recommendation": "", "fallback": "B"},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_empty_fallback(self) -> None:
        data = _make_data(
            human_request={"question": "Q?", "recommendation": "A", "fallback": ""},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 14. task_complete 带 human_request
# ══════════════════════════════════════════════════════════════════


class TestTaskCompleteWithHumanRequest:
    def test_rejected(self) -> None:
        data = _make_data(
            outcome="task_complete",
            human_request={
                "question": "Q?",
                "recommendation": "A",
                "fallback": "B",
            },
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 15. human_request 配非法 outcome
# ══════════════════════════════════════════════════════════════════


class TestHumanRequestWithInvalidOutcome:
    def test_task_complete_rejects_human_request(self) -> None:
        data = _make_data(
            outcome="task_complete",
            human_request={
                "question": "Q?",
                "recommendation": "A",
                "fallback": "B",
            },
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 16. 未知顶层字段
# ══════════════════════════════════════════════════════════════════


class TestUnknownTopLevelField:
    def test_single_unknown(self) -> None:
        data = _make_data(extra_field="oops")
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_multiple_unknown(self) -> None:
        data = _make_data(foo=1, bar=2)
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 17. verification 未知字段
# ══════════════════════════════════════════════════════════════════


class TestVerificationUnknownField:
    def test_unknown_field(self) -> None:
        data = _make_data(
            verification={
                "passed": True,
                "commands": ["pytest -q"],
                "extra": "oops",
            },
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 18. human_request 未知字段
# ══════════════════════════════════════════════════════════════════


class TestHumanRequestUnknownField:
    def test_unknown_field(self) -> None:
        data = _make_data(
            human_request={
                "question": "Q?",
                "recommendation": "A",
                "fallback": "B",
                "extra": "oops",
            },
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)


# ══════════════════════════════════════════════════════════════════
# 19. 无效 JSON
# ══════════════════════════════════════════════════════════════════


class TestInvalidJson:
    def test_invalid_json(self, tmp_path: pytest.TempPathFactory) -> None:
        path = stage_result_path(tmp_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("not valid json{{{", encoding="utf-8")
        with pytest.raises(StageResultJsonError):
            load_stage_result(tmp_path)

    def test_json_array_not_object(
        self, tmp_path: pytest.TempPathFactory,
    ) -> None:
        path = stage_result_path(tmp_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[1, 2, 3]", encoding="utf-8")
        with pytest.raises(StageResultJsonError):
            load_stage_result(tmp_path)


# ══════════════════════════════════════════════════════════════════
# 20. 文件不存在
# ══════════════════════════════════════════════════════════════════


class TestFileNotFound:
    def test_not_found(self, tmp_path: pytest.TempPathFactory) -> None:
        with pytest.raises(FileNotFoundError):
            load_stage_result(tmp_path)


# ══════════════════════════════════════════════════════════════════
# 21. expected_stage_number 匹配
# ══════════════════════════════════════════════════════════════════


class TestExpectedStageNumberMatch:
    def test_match(self, tmp_path: pytest.TempPathFactory) -> None:
        doc = _make_doc(stage_number=3)
        save_stage_result(tmp_path, doc)
        loaded = load_stage_result(tmp_path, expected_stage_number=3)
        assert loaded.stage_number == 3


# ══════════════════════════════════════════════════════════════════
# 22. expected_stage_number 不匹配
# ══════════════════════════════════════════════════════════════════


class TestExpectedStageNumberMismatch:
    def test_mismatch(self, tmp_path: pytest.TempPathFactory) -> None:
        doc = _make_doc(stage_number=3)
        save_stage_result(tmp_path, doc)
        with pytest.raises(StageResultSchemaError):
            load_stage_result(tmp_path, expected_stage_number=5)


# ══════════════════════════════════════════════════════════════════
# 23. 原子保存后文件末尾换行
# ══════════════════════════════════════════════════════════════════


class TestAtomicSaveTrailingNewline:
    def test_trailing_newline(self, tmp_path: pytest.TempPathFactory) -> None:
        doc = _make_doc()
        save_stage_result(tmp_path, doc)
        path = stage_result_path(tmp_path)
        content = path.read_text(encoding="utf-8")
        assert content.endswith("\n")

    def test_json_parseable(self, tmp_path: pytest.TempPathFactory) -> None:
        doc = _make_doc()
        save_stage_result(tmp_path, doc)
        path = stage_result_path(tmp_path)
        content = path.read_text(encoding="utf-8")
        # 应该可以正常解析
        data = json.loads(content)
        assert data["schema_version"] == SCHEMA_VERSION


# ══════════════════════════════════════════════════════════════════
# 24. 初始不存在、后来创建，判定已更新
# ══════════════════════════════════════════════════════════════════


class TestSnapshotCreatedFromNothing:
    def test_created(self, tmp_path: pytest.TempPathFactory) -> None:
        snapshot = take_stage_result_snapshot(tmp_path)
        assert snapshot.existed is False

        doc = _make_doc()
        save_stage_result(tmp_path, doc)

        assert stage_result_was_updated(tmp_path, snapshot) is True


# ══════════════════════════════════════════════════════════════════
# 25. 文件内容改变，判定已更新
# ══════════════════════════════════════════════════════════════════


class TestSnapshotContentChanged:
    def test_content_changed(self, tmp_path: pytest.TempPathFactory) -> None:
        doc1 = _make_doc(stage_number=1, summary="Stage 1")
        save_stage_result(tmp_path, doc1)

        snapshot = take_stage_result_snapshot(tmp_path)
        assert snapshot.existed is True

        doc2 = _make_doc(stage_number=2, summary="Stage 2")
        save_stage_result(tmp_path, doc2)

        assert stage_result_was_updated(tmp_path, snapshot) is True


# ══════════════════════════════════════════════════════════════════
# 26. 文件内容相同，判定未更新
# ══════════════════════════════════════════════════════════════════


class TestSnapshotContentUnchanged:
    def test_content_same(self, tmp_path: pytest.TempPathFactory) -> None:
        doc = _make_doc()
        save_stage_result(tmp_path, doc)

        snapshot = take_stage_result_snapshot(tmp_path)
        assert snapshot.existed is True

        # 不做任何修改
        assert stage_result_was_updated(tmp_path, snapshot) is False


# ══════════════════════════════════════════════════════════════════
# 27. 文件被删除的行为
# ══════════════════════════════════════════════════════════════════


class TestSnapshotDeleted:
    def test_file_deleted_returns_false(
        self, tmp_path: pytest.TempPathFactory,
    ) -> None:
        """开始前存在、结束后被删除 → 未更新（返回 False）。"""
        doc = _make_doc()
        save_stage_result(tmp_path, doc)

        snapshot = take_stage_result_snapshot(tmp_path)
        assert snapshot.existed is True

        # 删除文件
        stage_result_path(tmp_path).unlink()

        assert stage_result_was_updated(tmp_path, snapshot) is False


# ══════════════════════════════════════════════════════════════════
# 额外边界测试
# ══════════════════════════════════════════════════════════════════


class TestAdditionalEdgeCases:
    def test_stage_number_large_positive(self) -> None:
        data = _make_data(stage_number=999)
        result = validate_stage_result_document(data)
        assert result.stage_number == 999

    def test_verification_empty_commands(self) -> None:
        """空 commands 列表是合法的。"""
        data = _make_data(
            verification={"passed": True, "commands": []},
        )
        result = validate_stage_result_document(data)
        assert result.verification.commands == []

    def test_verification_passed_false(self) -> None:
        data = _make_data(
            verification={"passed": False, "commands": ["pytest -q"]},
        )
        result = validate_stage_result_document(data)
        assert result.verification.passed is False

    def test_summary_with_leading_trailing_whitespace(self) -> None:
        """summary 去除首尾空白后仍非空，应合法。"""
        data = _make_data(summary="  valid content  ")
        result = validate_stage_result_document(data)
        assert result.summary == "  valid content  "

    def test_human_request_non_string_question(self) -> None:
        data = _make_data(
            human_request={"question": 123, "recommendation": "A", "fallback": "B"},
        )
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_human_request_not_dict(self) -> None:
        data = _make_data(human_request="not a dict")
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_verification_not_dict(self) -> None:
        data = _make_data(verification="not a dict")
        with pytest.raises(StageResultSchemaError):
            validate_stage_result_document(data)

    def test_save_creates_parent_dirs(
        self, tmp_path: pytest.TempPathFactory,
    ) -> None:
        """docs/agent/ 不存在时 save 应自动创建。"""
        doc = _make_doc()
        result_path = save_stage_result(tmp_path, doc)
        assert result_path.is_file()

    def test_json_indent_2(self, tmp_path: pytest.TempPathFactory) -> None:
        """保存的 JSON 应使用 indent=2。"""
        doc = _make_doc()
        save_stage_result(tmp_path, doc)
        path = stage_result_path(tmp_path)
        content = path.read_text(encoding="utf-8")
        # indent=2 的 JSON 应包含两个空格的缩进
        assert '  "schema_version"' in content

    def test_load_rejects_silent_fix(
        self, tmp_path: pytest.TempPathFactory,
    ) -> None:
        """load 不会静默修复缺失字段。"""
        path = stage_result_path(tmp_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 写一个缺少 summary 的 JSON
        partial = {
            "schema_version": SCHEMA_VERSION,
            "stage_number": 1,
            "outcome": "stage_complete",
            "verification": {"passed": True, "commands": ["pytest -q"]},
            "human_request": None,
        }
        path.write_text(json.dumps(partial, indent=2) + "\n", encoding="utf-8")
        with pytest.raises(StageResultSchemaError):
            load_stage_result(tmp_path)

    def test_path_function(self, tmp_path: pytest.TempPathFactory) -> None:
        """stage_result_path 返回正确路径。"""
        result = stage_result_path(tmp_path)
        assert result == tmp_path / "docs" / "agent" / "STAGE_RESULT.json"
