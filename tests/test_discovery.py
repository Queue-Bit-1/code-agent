"""Tests for the discovery agent."""
import pytest
from agent.core.types import Subtask, Contract, DiscoveryCommand, ToolCapability
from agent.domains.base import DomainAdapter, NullDomain
from agent.agents.discovery import DiscoveryAgent


class FakeDomain(DomainAdapter):
    """Minimal domain adapter for testing."""
    @property
    def name(self):
        return "fake"

    def detect(self, task):
        return 1.0

    def discovery_commands(self, task, subtask, state):
        return [
            DiscoveryCommand(
                cmd=["echo", "hello"],
                description="test command",
                state_key="greeting",
            ),
        ]

    def extract_task_values(self, task, subtask):
        if "bob" in task.lower():
            return ["bob"], {"target_player": "bob"}
        return [], {}


class TestDiscoveryAgent:
    @pytest.fixture
    def agent(self):
        return DiscoveryAgent(FakeDomain(), timeout=10)

    def test_basic_discovery(self, agent):
        st = Subtask(id="t", description="test")
        result = agent.discover(st, {}, "test task")
        assert result.state.get("greeting") == "hello"
        assert len(result.commands_run) > 0

    def test_state_passthrough(self, agent):
        st = Subtask(id="t", description="test")
        result = agent.discover(st, {"existing": "val"}, "test")
        assert result.state["existing"] == "val"
        assert result.state["greeting"] == "hello"

    def test_task_value_extraction(self, agent):
        st = Subtask(id="t", description="deop bob")
        result = agent.discover(st, {}, "deop bob")
        assert result.state.get("target_player") == "bob"
        assert "bob" in st.required_values

    def test_cache(self, agent):
        st = Subtask(id="t", description="test")
        agent.discover(st, {}, "test")
        # Second call should use cache
        agent.discover(st, {}, "test")
        # No error means cache worked

    def test_clear_cache(self, agent):
        agent._cache["test"] = ("cached", 0)
        agent.clear_cache()
        assert len(agent._cache) == 0

    def test_null_domain(self):
        agent = DiscoveryAgent(NullDomain(), timeout=10)
        st = Subtask(id="t", description="test")
        result = agent.discover(st, {}, "test")
        # NullDomain returns no commands, so state should be empty
        assert result.state == {}
