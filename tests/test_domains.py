"""Tests for domain registry and adapters."""
import pytest
from agent.core.types import Subtask, Contract
from agent.domains.base import DomainAdapter, NullDomain
from agent.domains import registry
from agent.domains.minecraft.adapter import MinecraftAdapter


class TestNullDomain:
    def test_name(self):
        assert NullDomain().name == "generic"

    def test_detect_low(self):
        assert NullDomain().detect("anything") < 0.1

    def test_no_discovery(self):
        st = Subtask(id="t", description="test")
        assert NullDomain().discovery_commands("test", st, {}) == []

    def test_no_planning_context(self):
        assert NullDomain().planning_context("test", {}) == ""

    def test_no_rule_plan(self):
        assert NullDomain().rule_based_plan("test", {}) is None


class TestMinecraftAdapter:
    @pytest.fixture
    def adapter(self):
        return MinecraftAdapter()

    def test_detect_minecraft(self, adapter):
        assert adapter.detect("find the minecraft server") > 0.5

    def test_detect_rcon(self, adapter):
        assert adapter.detect("use rcon to deop player") > 0.3

    def test_detect_unrelated(self, adapter):
        assert adapter.detect("write a python hello world") == 0.0

    def test_planning_context(self, adapter):
        ctx = adapter.planning_context("find minecraft server", {})
        assert "itzg" in ctx
        assert "EULA" in ctx
        assert "java21" in ctx

    def test_rule_plan_upgrade(self, adapter):
        plan = adapter.rule_based_plan(
            "upgrade minecraft server to 1.21.5",
            {"container_name": "mc", "container_image": "itzg/minecraft-server:java21"},
        )
        assert plan is not None
        assert len(plan) == 2
        assert "1.21.5" in plan[0].description

    def test_rule_plan_plugin(self, adapter):
        plan = adapter.rule_based_plan(
            "create a minecraft plugin called GravityBlock",
            {"container_id": "abc123", "rcon_password": "pw"},
        )
        assert plan is not None
        assert any("GravityBlock" in s.description for s in plan)

    def test_rule_plan_generic(self, adapter):
        """Non-Minecraft task returns None."""
        assert adapter.rule_based_plan("deploy nginx", {}) is None

    def test_dynamic_timeout_wait(self, adapter):
        st = Subtask(id="t", description="wait for server to be ready")
        assert adapter.dynamic_timeout(st, 60) >= 300

    def test_dynamic_timeout_normal(self, adapter):
        st = Subtask(id="t", description="deop player bob")
        assert adapter.dynamic_timeout(st, 60) == 60

    def test_extract_task_values_deop(self, adapter):
        st = Subtask(id="t", description="deop bob from server")
        vals, state = adapter.extract_task_values("deop bob from server", st)
        assert "bob" in vals

    def test_extract_task_values_message(self, adapter):
        st = Subtask(id="t", description="send message hello")
        vals, state = adapter.extract_task_values(
            'send the message "all your base"', st,
        )
        assert state.get("target_message") == "all your base"

    def test_output_validators(self, adapter):
        validators = adapter.output_validators()
        assert any("daemon" in v[1].lower() for v in validators)

    def test_safe_patterns_verify(self, adapter):
        st = Subtask(id="t", description="verify plugin loaded")
        patterns = adapter.safe_output_patterns(st)
        assert len(patterns) > 0

    def test_safe_patterns_action(self, adapter):
        st = Subtask(id="t", description="deop bob")
        patterns = adapter.safe_output_patterns(st)
        assert len(patterns) == 0


class TestRegistry:
    def test_detect_minecraft(self):
        domain = registry.detect("find the running minecraft server")
        assert domain.name == "minecraft"

    def test_detect_generic(self):
        domain = registry.detect("write a hello world program")
        assert domain.name == "generic"

    def test_custom_adapter(self):
        class TestAdapter(DomainAdapter):
            @property
            def name(self):
                return "test_domain"
            def detect(self, task):
                return 0.99 if "xyzzy" in task else 0.0

        registry.register(TestAdapter())
        try:
            domain = registry.detect("please do xyzzy")
            assert domain.name == "test_domain"
        finally:
            # Clean up
            registry._adapters.pop()
