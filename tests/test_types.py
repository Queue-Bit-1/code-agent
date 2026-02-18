"""Tests for core data types."""
import pytest
from agent.core.types import (
    Subtask, Contract, Decomposition, Verdict,
    ReviewResult, WorkflowState, Phase, DiscoveryResult,
    ToolCapability, ExecResult, CodeRequest, CodeResult,
)


class TestSubtask:
    def test_defaults(self):
        s = Subtask(id="s1", description="Do something")
        assert s.id == "s1"
        assert s.contract.required_inputs == []
        assert s.contract.guaranteed_outputs == []
        assert s.required_values == []

    def test_with_contract(self):
        c = Contract(required_inputs=["a"], guaranteed_outputs=["b", "c"])
        s = Subtask(id="s2", description="x", contract=c)
        assert s.contract.required_inputs == ["a"]
        assert s.contract.guaranteed_outputs == ["b", "c"]


class TestDecomposition:
    def test_order(self):
        d = Decomposition(subtasks=[
            Subtask(id="a", description="first"),
            Subtask(id="b", description="second"),
        ])
        assert d.order == ["a", "b"]

    def test_empty(self):
        d = Decomposition(subtasks=[])
        assert d.order == []


class TestReviewResult:
    def test_pass(self):
        r = ReviewResult(verdict=Verdict.PASS, reason="ok")
        assert r.passed

    def test_fail(self):
        r = ReviewResult(verdict=Verdict.FAIL_EXIT_CODE, reason="bad")
        assert not r.passed

    def test_state_produced(self):
        r = ReviewResult(
            verdict=Verdict.PASS, reason="ok",
            state_produced={"key": "val"},
        )
        assert r.state_produced["key"] == "val"


class TestExecResult:
    def test_ok(self):
        r = ExecResult(stdout="hi", stderr="", exit_code=0, elapsed=1.0)
        assert r.ok
        assert r.combined == "hi"

    def test_fail(self):
        r = ExecResult(stdout="", stderr="oops", exit_code=1, elapsed=0.5)
        assert not r.ok

    def test_combined(self):
        r = ExecResult(stdout="out", stderr="err", exit_code=0, elapsed=0.1)
        assert "out" in r.combined
        assert "err" in r.combined


class TestWorkflowState:
    def test_defaults(self):
        ws = WorkflowState(task="do thing")
        assert ws.task == "do thing"
        assert ws.phase == Phase.PLANNING
        assert ws.success is False
        assert ws.state == {}
        assert ws.completed == []


class TestDiscoveryResult:
    def test_defaults(self):
        dr = DiscoveryResult()
        assert dr.state == {}
        assert dr.tools == []
        assert dr.warnings == []

    def test_accumulation(self):
        dr = DiscoveryResult()
        dr.state["key"] = "val"
        dr.tools.append(ToolCapability(
            name="t", category="shell", location="/",
            usage_pattern="echo hi",
        ))
        assert len(dr.tools) == 1
        assert dr.state["key"] == "val"
