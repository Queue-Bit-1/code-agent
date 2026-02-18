"""Tests for the strict reviewer."""
import pytest
from agent.core.types import Subtask, Contract, Verdict
from agent.domains.base import NullDomain
from agent.reviewer.reviewer import (
    Reviewer, _check_syntax, _check_placeholders,
    _check_interactive, _check_values, _check_state_failure,
)


@pytest.fixture
def reviewer():
    return Reviewer(NullDomain())


@pytest.fixture
def simple_subtask():
    return Subtask(
        id="test", description="Do something",
        contract=Contract(guaranteed_outputs=["result"]),
    )


class TestSyntaxCheck:
    def test_valid_python(self):
        assert _check_syntax("x = 1\nprint(x)") is None

    def test_invalid_python(self):
        assert _check_syntax("def f(\n  pass") is not None

    def test_bash_skipped(self):
        assert _check_syntax("#!/bin/bash\necho hi") is None

    def test_docker_skipped(self):
        assert _check_syntax("docker ps") is None


class TestPlaceholderCheck:
    def test_clean_code(self):
        assert _check_placeholders('x = "real_value"', {}) is None

    def test_your_password(self):
        assert _check_placeholders('pw = "your_password"', {}) is not None

    def test_abc123(self):
        assert _check_placeholders('id = "abc123"', {}) is not None

    def test_real_value_from_state(self):
        # If "abc123" is a real value in state, it's not a placeholder
        assert _check_placeholders('id = "abc123"', {"id": "abc123"}) is None

    def test_path_to(self):
        assert _check_placeholders('p = "/path/to/file"', {}) is not None

    def test_com_example_safe(self):
        """com.example is standard Java, not a placeholder."""
        code = 'package = "com.example.mypkg"'
        assert _check_placeholders(code, {}) is None

    def test_changeme(self):
        assert _check_placeholders('pw = "changeme"', {}) is not None


class TestInteractiveCheck:
    def test_clean(self):
        assert _check_interactive("docker exec abc ls") is None

    def test_it_flag(self):
        assert _check_interactive("docker exec -it abc bash") is not None

    def test_ti_flag(self):
        assert _check_interactive("docker run -ti ubuntu bash") is not None


class TestRequiredValues:
    def test_values_present(self):
        subtask = Subtask(id="t", description="deop player", required_values=["bob"])
        assert _check_values('cmd = "deop bob"', subtask, {}) == []

    def test_values_missing(self):
        subtask = Subtask(id="t", description="deop player", required_values=["bob"])
        assert "bob" in _check_values('cmd = "deop alice"', subtask, {})

    def test_target_message(self):
        subtask = Subtask(id="t", description="send message")
        state = {"target_message": "hello world"}
        missing = _check_values('cmd = "say something else"', subtask, state)
        assert "hello world" in missing

    def test_target_message_present(self):
        subtask = Subtask(id="t", description="send message")
        state = {"target_message": "hello world"}
        assert _check_values('cmd = "say hello world"', subtask, state) == []


class TestStateFailure:
    def test_pass_value(self):
        assert _check_state_failure({"server_ready": "true"}) is None

    def test_fail_value(self):
        assert _check_state_failure({"server_ready": "false"}) is not None

    def test_inverted_key(self):
        """plugin_errors=false means no errors — that's good."""
        assert _check_state_failure({"plugin_errors": "false"}) is None


class TestFullReview:
    def test_pass(self, reviewer, simple_subtask):
        result = reviewer.review(
            subtask=simple_subtask, original_task="test",
            code='print("STATE:result=ok")',
            stdout="STATE:result=ok", stderr="",
            exit_code=0, state={},
        )
        assert result.passed
        assert result.state_produced.get("result") == "ok"

    def test_fail_exit_code(self, reviewer, simple_subtask):
        result = reviewer.review(
            subtask=simple_subtask, original_task="test",
            code='import sys; sys.exit(1)',
            stdout="", stderr="error", exit_code=1, state={},
        )
        assert not result.passed
        assert result.verdict == Verdict.FAIL_EXIT_CODE

    def test_fail_contract(self, reviewer, simple_subtask):
        result = reviewer.review(
            subtask=simple_subtask, original_task="test",
            code='print("done")',
            stdout="done", stderr="", exit_code=0, state={},
        )
        assert not result.passed
        assert result.verdict == Verdict.FAIL_CONTRACT

    def test_fail_output_not_found(self, reviewer):
        subtask = Subtask(id="t", description="do action", contract=Contract())
        result = reviewer.review(
            subtask=subtask, original_task="test",
            code='print("container not found")',
            stdout="container not found", stderr="",
            exit_code=0, state={},
        )
        assert not result.passed
        assert result.verdict == Verdict.FAIL_OUTPUT
