"""Tests for planner utilities (no LLM needed)."""
import pytest
from agent.core.types import Subtask, Contract
from agent.agents.planner import _parse_subtask_json, _sanitize_keys, _as_list


class TestParseSubtaskJson:
    def test_valid_json(self):
        raw = '[{"id": "s1", "description": "do thing", "guaranteed_outputs": ["x"]}]'
        result = _parse_subtask_json(raw)
        assert len(result) == 1
        assert result[0].id == "s1"
        assert result[0].contract.guaranteed_outputs == ["x"]

    def test_embedded_json(self):
        raw = 'Here is the plan: [{"id": "a", "description": "first"}] done.'
        result = _parse_subtask_json(raw)
        assert len(result) == 1

    def test_no_json(self):
        assert _parse_subtask_json("no json here") == []

    def test_string_items(self):
        raw = '["do step 1", "do step 2"]'
        result = _parse_subtask_json(raw)
        assert len(result) == 2

    def test_auto_id(self):
        raw = '[{"description": "first"}, {"description": "second"}]'
        result = _parse_subtask_json(raw)
        assert result[0].id == "step_1"
        assert result[1].id == "step_2"

    def test_prefix(self):
        raw = '[{"description": "fix it"}]'
        result = _parse_subtask_json(raw, prefix="fix")
        assert result[0].id == "fix_1"


class TestSanitizeKeys:
    def test_clean_keys(self):
        assert _sanitize_keys(["foo", "bar"]) == ["foo", "bar"]

    def test_strip_values(self):
        assert _sanitize_keys(["plugin_created=true", "jar_built"]) == [
            "plugin_created", "jar_built"
        ]

    def test_dedup(self):
        assert _sanitize_keys(["a", "a", "b"]) == ["a", "b"]

    def test_invalid_chars(self):
        result = _sanitize_keys(["valid_key", "123bad", "good_one"])
        assert "valid_key" in result
        assert "good_one" in result
        # "123bad" starts with digit — should be dropped
        assert "123bad" not in result


class TestAsList:
    def test_string(self):
        assert _as_list("hello") == ["hello"]

    def test_list(self):
        assert _as_list(["a", "b"]) == ["a", "b"]

    def test_none(self):
        assert _as_list(None) == []

    def test_empty(self):
        assert _as_list([]) == []
