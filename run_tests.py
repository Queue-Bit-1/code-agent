#!/usr/bin/env python3
"""
Standalone test runner — no pytest required.
Exercises all the deterministic components of Code Agent.
"""
import sys
import os
import traceback
import tempfile

# Ensure our packages are importable
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))

# Create minimal dspy mock
MOCK = '''
class _S:
    lm = None
settings = _S()
class LM:
    def __init__(self, **kw): self.model = kw.get('model','mock')
class Signature: pass
class InputField:
    def __init__(self, **kw): pass
class OutputField:
    def __init__(self, **kw): pass
class Module: pass
class ChainOfThought:
    def __init__(self, sig): pass
    def __call__(self, **kw):
        class R: pass
        r = R()
        for attr in ('decomposition','recovery_tasks'):
            setattr(r, attr, '[]')
        r.code = 'print("STATE:result=ok")'
        r.approach = r.analysis = r.new_strategy = 'mock'
        return r
def configure(**kw): pass
'''
import types
dspy_mod = types.ModuleType("dspy")
exec(MOCK, dspy_mod.__dict__)
sys.modules["dspy"] = dspy_mod

passed = 0
failed = 0
errors = []

def test(name):
    def decorator(fn):
        global passed, failed
        try:
            fn()
            passed += 1
            print(f"  ✓ {name}")
        except Exception as e:
            failed += 1
            errors.append((name, e))
            print(f"  ✗ {name}: {e}")
        return fn
    return decorator

# ══════════════════════════════════════════════════════════════
print("\n═══ Core Types ═══")
# ══════════════════════════════════════════════════════════════
from agent.core.types import (
    Subtask, Contract, Decomposition, Verdict, ReviewResult,
    WorkflowState, Phase, ExecResult, DiscoveryResult, ToolCapability,
)

@test("Subtask defaults")
def _():
    s = Subtask(id="s1", description="x")
    assert s.contract.required_inputs == []
    assert s.required_values == []

@test("Subtask with contract")
def _():
    c = Contract(required_inputs=["a"], guaranteed_outputs=["b"])
    s = Subtask(id="s2", description="x", contract=c)
    assert s.contract.guaranteed_outputs == ["b"]

@test("Decomposition order")
def _():
    d = Decomposition(subtasks=[
        Subtask(id="a", description="1"),
        Subtask(id="b", description="2"),
    ])
    assert d.order == ["a", "b"]

@test("ReviewResult pass/fail")
def _():
    assert ReviewResult(Verdict.PASS, "ok").passed
    assert not ReviewResult(Verdict.FAIL_EXIT_CODE, "bad").passed

@test("ExecResult ok/combined")
def _():
    r = ExecResult(stdout="out", stderr="err", exit_code=0, elapsed=0.1)
    assert r.ok
    assert "out" in r.combined and "err" in r.combined

@test("WorkflowState defaults")
def _():
    ws = WorkflowState(task="test")
    assert ws.phase == Phase.PLANNING
    assert ws.success is False

# ══════════════════════════════════════════════════════════════
print("\n═══ Config ═══")
# ══════════════════════════════════════════════════════════════
from agent.core.config import Config, LLMConfig, ModelConfig, WorkflowLimits

@test("Config defaults")
def _():
    c = Config()
    assert c.llm.provider == "ollama"
    assert c.limits.total_max == 10

@test("Config from_env")
def _():
    old = os.environ.get("LLM_PROVIDER")
    os.environ["LLM_PROVIDER"] = "openai"
    try:
        c = Config.from_env()
        assert c.llm.provider == "openai"
    finally:
        if old:
            os.environ["LLM_PROVIDER"] = old
        else:
            os.environ.pop("LLM_PROVIDER", None)

@test("Config from_file")
def _():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        f.write("llm:\n  provider: openai\nexecution:\n  timeout: 120\n")
        f.flush()
        c = Config.from_file(f.name)
    os.unlink(f.name)
    assert c.llm.provider == "openai"
    assert c.exec_timeout == 120

@test("LLMConfig resolve role")
def _():
    llm = LLMConfig(model_name="base")
    llm.role_models["coder"] = ModelConfig(model_name="code-model")
    r = llm.resolve("coder")
    assert r.model_name == "code-model"
    assert r.provider == "ollama"  # inherited

@test("WorkflowLimits total_max")
def _():
    assert WorkflowLimits(phase1_max=3, phase2_max=4).total_max == 7

# ══════════════════════════════════════════════════════════════
print("\n═══ Domain Registry ═══")
# ══════════════════════════════════════════════════════════════
from agent.domains.base import DomainAdapter, NullDomain
from agent.domains import registry
from agent.domains.minecraft.adapter import MinecraftAdapter

@test("MinecraftAdapter detects minecraft")
def _():
    a = MinecraftAdapter()
    assert a.detect("find the minecraft server") > 0.5
    assert a.detect("write hello world") == 0.0

@test("MinecraftAdapter planning context")
def _():
    a = MinecraftAdapter()
    ctx = a.planning_context("mc server", {})
    assert "EULA" in ctx and "java21" in ctx

@test("MinecraftAdapter inject_tools skips build tools for non-plugin subtask")
def _():
    a = MinecraftAdapter()
    st = Subtask(id="t", description="wait for server to be ready")
    # Even with a fake container_id, should not inject build tools
    updates, tools = a.inject_tools({"container_id": "fake123"}, subtask=st)
    tool_names = [t.name for t in tools]
    assert "build-plugin" not in tool_names

# ── Planning Context Tests ────────────────────────────────────

@test("MinecraftAdapter planning_context includes core domain knowledge")
def _():
    a = MinecraftAdapter()
    ctx = a.planning_context("create a paper server", {})
    assert "java21" in ctx
    assert "EULA=TRUE" in ctx
    assert "RCON_PASSWORD" in ctx

@test("MinecraftAdapter planning_context reports running container")
def _():
    a = MinecraftAdapter()
    ctx = a.planning_context("create a plugin", {
        "container_id": "abc123", "container_name": "mc_server",
        "container_running": True, "rcon_password": "pw"
    })
    assert "RUNNING" in ctx
    assert "Do NOT create" in ctx

@test("MinecraftAdapter planning_context reports stopped container")
def _():
    a = MinecraftAdapter()
    ctx = a.planning_context("create a plugin", {
        "container_id": "abc123", "container_name": "mc_server",
        "container_running": False
    })
    assert "STOPPED" in ctx
    assert "docker start" in ctx

@test("MinecraftAdapter planning_context reports no container")
def _():
    a = MinecraftAdapter()
    ctx = a.planning_context("create a server", {})
    assert "No Minecraft container" in ctx

@test("MinecraftAdapter planning_context includes plugin pipeline for mod tasks")
def _():
    a = MinecraftAdapter()
    ctx = a.planning_context("create a mod that makes blocks fall", {
        "container_id": "abc"
    })
    assert "PLUGIN DEVELOPMENT PIPELINE" in ctx
    assert "AUTOMATIC" in ctx
    assert "plugin.yml" in ctx
    # Should NOT include manual classpath/compile steps
    assert "find classpath" not in ctx.lower() or "do not plan" in ctx.lower()

@test("MinecraftAdapter planning_context includes gravity hints for gravity tasks")
def _():
    a = MinecraftAdapter()
    ctx = a.planning_context("create a mod that makes stone gravity affected", {
        "container_id": "abc"
    })
    assert "GRAVITY PLUGIN" in ctx
    assert "FallingBlock" in ctx
    assert "SCHEDULED REPEATING TASK" in ctx

@test("MinecraftAdapter planning_context skips plugin pipeline for non-plugin tasks")
def _():
    a = MinecraftAdapter()
    ctx = a.planning_context("create a paper server", {})
    assert "PLUGIN DEVELOPMENT PIPELINE" not in ctx

@test("MinecraftAdapter planning_context includes auto-compile guidance for plugin tasks")
def _():
    a = MinecraftAdapter()
    ctx = a.planning_context("create a plugin", {
        "container_id": "abc", "javac_available": True,
        "verified_classpath": "/data/libs/a.jar:/data/libs/b.jar"
    })
    assert "javac is available" in ctx
    assert "AUTOMATIC" in ctx

@test("MinecraftAdapter coding_guidance: create step has port forwarding and cleanup")
def _():
    a = MinecraftAdapter()
    st = Subtask(id="t", description="Create a new server with docker run")
    guidance = a.coding_guidance("create paper server", st, {})
    assert "TYPE=PAPER" in guidance
    assert "25565:25565" in guidance  # Game port
    assert "25575:25575" in guidance  # RCON port
    assert "docker rm" in guidance  # Cleanup before create
    assert "java21" in guidance

@test("MinecraftAdapter coding_guidance: LLM-generated create descriptions get server guidance")
def _():
    a = MinecraftAdapter()
    # These are real LLM-generated step descriptions that must get create guidance
    for desc in [
        "Run Minecraft server container with Paper configuration",
        "Create a new Paper Minecraft server accessible to the host",
        "Start Minecraft Paper server in Docker",
    ]:
        st = Subtask(id="t", description=desc)
        guidance = a.coding_guidance("create paper server", st, {})
        assert "itzg/minecraft-server:java21" in guidance, f"Missing image in: {desc}"
        assert "25565:25565" in guidance, f"Missing port in: {desc}"

@test("MinecraftAdapter coding_guidance: wait step says DO NOT recreate")
def _():
    a = MinecraftAdapter()
    st = Subtask(id="t", description="wait for server to be ready")
    guidance = a.coding_guidance("create paper server", st, {"container_id": "abc123"})
    assert "DO NOT" in guidance
    assert "docker stop" in guidance.lower() or "NEVER" in guidance  # warns against it
    assert "build_plugin" not in guidance

@test("MinecraftAdapter coding_guidance shows subprocess pattern for plugins")
def _():
    a = MinecraftAdapter()
    st = Subtask(id="t", description="build plugin inside container")
    guidance = a.coding_guidance("create plugin", st, {})
    assert "subprocess.run" in guidance
    assert "sh" in guidance and "-c" in guidance
    assert "WRONG" in guidance  # Shows wrong patterns too

@test("MinecraftAdapter coding_guidance: wait step uses container_id from state")
def _():
    a = MinecraftAdapter()
    st = Subtask(id="t", description="Wait for server to become operational")
    guidance = a.coding_guidance("create paper server", st, {"container_id": "abc123"})
    assert "abc123" in guidance
    assert "DO NOT" in guidance

@test("MinecraftAdapter coding_guidance: restart step gets restart code, NOT plugin build code")
def _():
    a = MinecraftAdapter()
    st = Subtask(id="5", description="Restart server to load plugin and verify activation")
    guidance = a.coding_guidance("create gravity plugin", st, {
        "container_id": "abc123", "rcon_password": "minecraft"
    })
    assert "docker', 'restart'" in guidance  # Has restart command
    assert "Do NOT write any Java code" in guidance
    # Should NOT have plugin build guidance
    assert "cat >" not in guidance  # No file writing
    assert "javac" not in guidance  # No compilation

@test("MinecraftAdapter coding_guidance: verify step gets RCON helper, NOT plugin build code")
def _():
    a = MinecraftAdapter()
    st = Subtask(id="6", description="Verify gravity effect for all target blocks via RCON tests")
    guidance = a.coding_guidance("create gravity plugin", st, {
        "container_id": "abc123", "rcon_password": "minecraft"
    })
    assert "rcon" in guidance.lower()
    assert "Do NOT write any Java code" in guidance

@test("MinecraftAdapter recovery: 'raw java' error routes to simple restart, not fix_wait_ready")
def _():
    a = MinecraftAdapter()
    st = Subtask(id="restart_and_verify", description="Restart server to load plugin and verify activation",
                 contract=Contract(guaranteed_outputs=["plugin_active"]))
    recovery = a.recovery_hints(st, ["Raw Java code written as Python file"], {"container_id": "abc"})
    assert recovery is not None
    assert recovery[0].id == "fix_restart_simple"
    assert "docker', 'restart'" in recovery[0].description

@test("MinecraftAdapter recovery: 'raw java' on compile step routes to fix_compile, not fix_classpath")
def _():
    a = MinecraftAdapter()
    st = Subtask(id="compile_plugin", description="Compile plugin with correct classpath",
                 contract=Contract(guaranteed_outputs=["compiled_successfully"]))
    recovery = a.recovery_hints(st, ["Raw Java code written as Python file"], {"container_id": "abc"})
    assert recovery is not None
    assert recovery[0].id == "fix_compile"
    assert recovery[0].id != "fix_classpath"

@test("MinecraftAdapter recovery: classpath-only step gets write_source, compile step does not need manual classpath")
def _():
    a = MinecraftAdapter()
    # Pure classpath step → fix_write_source (auto-compile handles compilation)
    st = Subtask(id="2", description="Find all JARs in /data/libraries for classpath",
                 contract=Contract(guaranteed_outputs=["classpath"]))
    recovery = a.recovery_hints(st, ["exit code 1"], {"container_id": "abc"})
    assert recovery is not None
    assert recovery[0].id == "fix_write_source"
    
    # Compile step with raw java → fix_compile (writes source, auto-compile handles rest)
    st2 = Subtask(id="compile_plugin", description="Compile plugin with correct classpath",
                  contract=Contract(guaranteed_outputs=["compiled_successfully"]))
    recovery2 = a.recovery_hints(st2, ["Raw Java code written as Python file"], {"container_id": "abc"})
    assert recovery2 is not None
    assert recovery2[0].id == "fix_compile"

@test("MinecraftAdapter recovery: NEVER returns None (catch-all prevents LLM garbage)")
def _():
    a = MinecraftAdapter()
    # Test various error types — ALL should get domain recovery, never None
    test_cases = [
        ("Generic step", "Do something", ["exit code 1"]),
        ("Container exited", "Find JARs", ["Container 78c90d is exited"]),
        ("Auto-build failed", "Write plugin", ["Auto-build failed: exit=1"]),
        ("Unknown error", "Deploy plugin", ["Something unexpected happened"]),
        ("Empty error", "Compile plugin", [""]),
    ]
    for name, desc, errors in test_cases:
        st = Subtask(id="test", description=desc,
                     contract=Contract(guaranteed_outputs=["result"]))
        recovery = a.recovery_hints(st, errors, {"container_id": "abc"})
        assert recovery is not None, f"recovery_hints returned None for '{name}'"
        assert len(recovery) > 0, f"recovery_hints returned empty list for '{name}'"

@test("MinecraftAdapter output_validators catches Plugins (0)")
def _():
    import re
    a = MinecraftAdapter()
    validators = a.output_validators()
    test_output = "RCON_RAW: Server Plugins (0):\n"
    matched = False
    for pattern, _ in validators:
        if re.search(pattern, test_output):
            matched = True
            break
    assert matched, "Should catch 'Server Plugins (0)' as a failure"

@test("MinecraftAdapter dynamic timeout")
def _():
    a = MinecraftAdapter()
    assert a.dynamic_timeout(Subtask(id="t", description="wait for ready"), 60) >= 300
    assert a.dynamic_timeout(Subtask(id="t", description="deop bob"), 60) == 60

@test("MinecraftAdapter extract task values")
def _():
    a = MinecraftAdapter()
    st = Subtask(id="t", description="deop bob")
    vals, state = a.extract_task_values("deop bob from server", st)
    assert "bob" in vals

@test("Registry detects minecraft")
def _():
    d = registry.detect("find the running minecraft server")
    assert d.name == "minecraft"

@test("Registry falls back to generic")
def _():
    d = registry.detect("write a hello world program in rust")
    assert d.name == "generic"

@test("Custom adapter registration")
def _():
    class XAdapter(DomainAdapter):
        @property
        def name(self): return "xyzzy"
        def detect(self, task): return 0.99 if "xyzzy" in task else 0.0
    registry.register(XAdapter())
    try:
        assert registry.detect("do xyzzy").name == "xyzzy"
    finally:
        registry._adapters.pop()

# ══════════════════════════════════════════════════════════════
print("\n═══ Reviewer ═══")
# ══════════════════════════════════════════════════════════════
from agent.reviewer.reviewer import (
    Reviewer, _check_syntax, _check_placeholders,
    _check_interactive, _check_values, _check_state_failure,
)

@test("Syntax: valid python")
def _():
    assert _check_syntax("x = 1\nprint(x)") is None

@test("Syntax: invalid python")
def _():
    assert _check_syntax("def f(\n  pass") is not None

@test("Syntax: bash skipped")
def _():
    assert _check_syntax("#!/bin/bash\necho hi") is None

@test("Placeholder: your_password")
def _():
    assert _check_placeholders('pw = "your_password"', {}) is not None

@test("Placeholder: abc123")
def _():
    assert _check_placeholders('id = "abc123"', {}) is not None

@test("Placeholder: real value from state")
def _():
    assert _check_placeholders('id = "abc123"', {"id": "abc123"}) is None

@test("Placeholder: com.example safe")
def _():
    assert _check_placeholders('pkg = "com.example.mypkg"', {}) is None

@test("Interactive: docker exec -it")
def _():
    assert _check_interactive("docker exec -it abc bash") is not None
    assert _check_interactive("docker exec abc ls") is None

@test("Required values: present")
def _():
    st = Subtask(id="t", description="deop player", required_values=["bob"])
    assert _check_values('cmd = "deop bob"', st, {}) == []

@test("Required values: missing")
def _():
    st = Subtask(id="t", description="deop player", required_values=["bob"])
    assert "bob" in _check_values('cmd = "deop alice"', st, {})

@test("State failure: false")
def _():
    assert _check_state_failure({"server_ready": "false"}) is not None

@test("State failure: true is ok")
def _():
    assert _check_state_failure({"server_ready": "true"}) is None

@test("State failure: inverted key")
def _():
    assert _check_state_failure({"plugin_errors": "false"}) is None

@test("State failure: not_found substring")
def _():
    result = _check_state_failure({"op_status": "player_not_found"})
    assert result is not None
    assert "not_found" in result

@test("State failure: connection refused substring")
def _():
    assert _check_state_failure({"rcon_status": "connection_refused"}) is not None

@test("State failure: clean values pass")
def _():
    assert _check_state_failure({"op_status": "success"}) is None
    assert _check_state_failure({"op_status": "done"}) is None
    assert _check_state_failure({"plugin_loaded": "True"}) is None

@test("Full review: pass")
def _():
    r = Reviewer(NullDomain())
    st = Subtask(id="t", description="x", contract=Contract(guaranteed_outputs=["result"]))
    v = r.review(st, "test", 'print("STATE:result=ok")', "STATE:result=ok", "", 0, {})
    assert v.passed
    assert v.state_produced.get("result") == "ok"

@test("Full review: fail exit code")
def _():
    r = Reviewer(NullDomain())
    st = Subtask(id="t", description="x", contract=Contract())
    v = r.review(st, "test", "import sys; sys.exit(1)", "", "error", 1, {})
    assert not v.passed
    assert v.verdict == Verdict.FAIL_EXIT_CODE

@test("Full review: fail contract")
def _():
    r = Reviewer(NullDomain())
    st = Subtask(id="t", description="x", contract=Contract(guaranteed_outputs=["result"]))
    v = r.review(st, "test", 'print("done")', "done", "", 0, {})
    assert not v.passed
    assert v.verdict == Verdict.FAIL_CONTRACT

@test("Review: required_output_patterns pass")
def _():
    r = Reviewer(NullDomain())
    st = Subtask(id="t", description="test",
                 contract=Contract(guaranteed_outputs=["plugin_loaded"]),
                 required_output_patterns=["MyPlugin"])
    result = r.review(st, "task", "print('hi')",
                      "RCON_OUTPUT: Plugins (1): MyPlugin\nSTATE:plugin_loaded=True",
                      "", 0, {})
    assert result.verdict == Verdict.PASS

@test("Review: required_output_patterns fail — LLM lies with just STATE line")
def _():
    r = Reviewer(NullDomain())
    st = Subtask(id="t", description="test",
                 contract=Contract(guaranteed_outputs=["plugin_loaded"]),
                 required_output_patterns=["MyPlugin"])
    # LLM just prints STATE:plugin_loaded=True without actual RCON evidence
    result = r.review(st, "task", "print('hi')",
                      "STATE:plugin_loaded=True",
                      "", 0, {})
    assert result.verdict == Verdict.FAIL_OUTPUT
    assert "Missing evidence" in result.reason

@test("Review: required_output_patterns fail — wrong plugin name")
def _():
    r = Reviewer(NullDomain())
    st = Subtask(id="t", description="test",
                 contract=Contract(guaranteed_outputs=["plugin_loaded"]),
                 required_output_patterns=["GravityBlocks"])
    result = r.review(st, "task", "print('hi')",
                      "RCON_OUTPUT: Plugins (1): SomeOtherPlugin\nSTATE:plugin_loaded=True",
                      "", 0, {})
    assert result.verdict == Verdict.FAIL_OUTPUT

@test("MinecraftAdapter detect_environment_issue skips RCON for wait steps")
def _():
    a = MinecraftAdapter()
    # For a wait_healthy step, RCON being down should NOT be fatal
    st = Subtask(id="wait_healthy", description="Wait for server to be ready")
    # Can't actually run docker, but verify the method accepts subtask param
    result = a.detect_environment_issue(
        state={"container_id": "nonexistent_test_id"},
        task="test",
        subtask=st,
    )
    # Should not crash — either None or a container-level error (not RCON)
    # The container doesn't exist so docker inspect will fail gracefully

@test("MinecraftAdapter recovery for verify_loaded is wait+reverify not build_script")
def _():
    a = MinecraftAdapter()
    st = Subtask(
        id="plugin_verify_loaded",
        description="Verify plugin is loaded",
        contract=Contract(guaranteed_outputs=["plugin_loaded"]),
        required_output_patterns=["GravityBlocks"],
    )
    recovery = a.recovery_hints(
        subtask=st,
        errors=["RCON unresponsive"],
        state={"container_id": "abc", "rcon_password": "pw"},
    )
    assert recovery is not None
    ids = [s.id for s in recovery]
    # Must NOT reference build_script.sh
    all_descs = " ".join(s.description for s in recovery)
    assert "build_plugin.sh" not in all_descs
    # Must include a wait step
    assert any("wait" in sid or "ready" in sid for sid in ids)
    # Must re-verify
    assert "plugin_verify_loaded" in ids

@test("FixPlanner: annotation warning generates correct fix")
def _():
    from agent.reviewer.fix_planner import FixPlanner
    from agent.domains.base import NullDomain
    fp = FixPlanner(NullDomain())
    result = fp.plan_fix(
        verdict=ReviewResult(verdict=Verdict.FAIL_EXIT_CODE, reason="exit code 1"),
        exec_result=ExecResult(stdout="", stderr="Note: Annotation processing is enabled", exit_code=1, elapsed=1.0),
        code="subprocess.run(['javac', ...])",
        subtask=Subtask(id="t", description="compile"),
        state={},
    )
    # Must mention annotation processing is harmless
    any_annotation = any("annotation" in f.fix.lower() or "harmless" in f.fix.lower()
                         for f in result.fix_instructions)
    assert any_annotation

# ══════════════════════════════════════════════════════════════
print("\n═══ Executor ═══")
# ══════════════════════════════════════════════════════════════
from agent.executor.local import (
    execute, _detect_language, _detect_bash_as_python,
    _detect_java_as_python, _add_missing_imports,
)

@test("Language: python from import")
def _():
    assert _detect_language("import os\nos.listdir('.')") == "python"

@test("Language: bash from shebang")
def _():
    assert _detect_language("#!/bin/bash\necho hi") == "bash"

@test("Language: bash from docker")
def _():
    assert _detect_language("docker ps") == "bash"

@test("Bash-as-python detection: clean")
def _():
    code = "# ═══ Generated code below ═══\nimport subprocess\nsubprocess.run(['ls'])"
    assert _detect_bash_as_python(code) is None

@test("Bash-as-python detection: raw docker")
def _():
    code = "# ═══ Generated code below ═══\ndocker exec abc123 ls"
    assert _detect_bash_as_python(code) is not None

@test("Java-as-python detection: raw Java imports")
def _():
    code = "import java.io.*;\nimport org.bukkit.plugin.java.JavaPlugin;\npublic class Foo extends JavaPlugin {}"
    result = _detect_java_as_python(code)
    assert result is not None
    assert "LANGUAGE ERROR" in result

@test("Java-as-python detection: clean Python with Java in strings")
def _():
    code = '''java_code = \'\'\'import org.bukkit.plugin.java.JavaPlugin;
public class Foo extends JavaPlugin {
    @Override public void onEnable() {}
}\'\'\'
subprocess.run(['docker', 'exec', '-i', 'abc', 'sh', '-c', 'cat > /tmp/f.java'], input=java_code)'''
    result = _detect_java_as_python(code)
    assert result is None  # Java inside triple-quoted string is fine

@test("Java-as-python detection: single Java line not enough")
def _():
    # Only one indicator — should not trigger (could be false positive)
    code = "// this is a comment\nprint('hello')"
    result = _detect_java_as_python(code)
    assert result is None

@test("Auto-import: adds subprocess")
def _():
    assert "import subprocess" in _add_missing_imports("subprocess.run(['ls'])")

@test("Auto-import: no duplicate")
def _():
    code = "import subprocess\nsubprocess.run(['ls'])"
    assert _add_missing_imports(code).count("import subprocess") == 1

@test("Execute: simple python")
def _():
    r = execute('print("hello")', timeout=10)
    assert r.ok and "hello" in r.stdout

@test("Execute: exit code")
def _():
    r = execute("import sys; sys.exit(42)", timeout=10)
    assert not r.ok and r.exit_code == 42

@test("Execute: timeout")
def _():
    r = execute("import time; time.sleep(100)", timeout=2)
    assert not r.ok and r.timed_out

@test("Execute: bash")
def _():
    r = execute("#!/bin/bash\necho hello", timeout=10)
    assert r.ok and "hello" in r.stdout

# ══════════════════════════════════════════════════════════════
print("\n═══ Fix Planner ═══")
# ══════════════════════════════════════════════════════════════
from agent.reviewer.fix_planner import FixPlanner, apply_state_patches
from agent.core.types import FixPlan, ExecResult

@test("FixPlanner: classpath error produces fix instructions (auto-compile aware)")
def _():
    a = MinecraftAdapter()
    fp = FixPlanner(a)
    verdict = ReviewResult(
        Verdict.FAIL_EXIT_CODE,
        "Exit code 1: cannot access Namespaced",
    )
    exec_r = ExecResult(
        stdout="", exit_code=1,
        stderr="/tmp/Plugin.java:10: error: cannot access Namespaced\n"
               "public class Plugin extends JavaPlugin",
        elapsed=1.0,
    )
    state = {"container_id": "abc", "verified_classpath": "/data/libraries/paper-api-1.21.jar"}
    st = Subtask(id="plugin_build", description="Build plugin",
                 contract=Contract(guaranteed_outputs=["plugin_compiled"]))

    plan = fp.plan_fix(verdict, exec_r, "some code", st, state)
    # Must have instructions (telling user compilation is automatic)
    assert len(plan.fix_instructions) > 0
    # Should NOT have amended_task (no more manual classpath guidance)
    # Should mention auto-compile in instructions
    all_fixes = " ".join(f.fix for f in plan.fix_instructions)
    assert "automatic" in all_fixes.lower() or "auto" in all_fixes.lower() or "do not" in all_fixes.lower()

@test("FixPlanner: apply_state_patches deletes None keys")
def _():
    state = {"container_id": "abc", "verified_classpath": "/bad/path.jar", "javac": True}
    apply_state_patches(state, {"verified_classpath": None})
    assert "verified_classpath" not in state
    assert state["container_id"] == "abc"
    assert state["javac"] is True

@test("FixPlanner: apply_state_patches sets values")
def _():
    state = {"a": 1}
    apply_state_patches(state, {"b": 2, "a": 10})
    assert state == {"a": 10, "b": 2}

@test("FixPlanner: Java-as-Python amends task with Python pattern")
def _():
    fp = FixPlanner(NullDomain())
    verdict = ReviewResult(Verdict.FAIL_SYNTAX, "Line 22: invalid syntax")
    exec_r = ExecResult(
        stdout="", exit_code=1,
        stderr="import java.io.*;\npublic class Foo extends JavaPlugin {}",
        elapsed=0.5,
    )
    st = Subtask(id="build", description="Build plugin")
    plan = fp.plan_fix(verdict, exec_r, "import java.io.*;\n", st, {})
    assert plan.amended_task is not None
    assert "PYTHON" in plan.amended_task
    assert "string variable" in plan.amended_task.lower() or "string" in plan.amended_task.lower()

@test("FixPlanner: passing verdict returns empty plan")
def _():
    fp = FixPlanner(NullDomain())
    verdict = ReviewResult(Verdict.PASS, "ok")
    exec_r = ExecResult(stdout="ok", stderr="", exit_code=0, elapsed=0.1)
    plan = fp.plan_fix(verdict, exec_r, "print('ok')", Subtask(id="t", description="t"), {})
    assert not plan.has_mutations
    assert len(plan.fix_instructions) == 0

@test("FixPlanner: domain plan_fix overrides generic")
def _():
    a = MinecraftAdapter()
    fp = FixPlanner(a)
    verdict = ReviewResult(Verdict.FAIL_EXIT_CODE, "Exit code 1")
    exec_r = ExecResult(
        stdout="", exit_code=1,
        stderr="error: cannot access Namespaced in net.kyori.adventure",
        elapsed=1.0,
    )
    state = {"container_id": "abc", "verified_classpath": "/data/libraries/paper-api.jar"}
    st = Subtask(id="plugin_build", description="Compile plugin")
    plan = fp.plan_fix(verdict, exec_r, "some code", st, state)
    # Domain plan should win — check for domain-specific classpath fix
    assert plan.has_mutations
    # Should have fix instructions (auto-compile aware)
    assert len(plan.fix_instructions) > 0

@test("MinecraftAdapter plan_fix: container not found clears IDs")
def _():
    a = MinecraftAdapter()
    result = a.plan_fix(
        error_text="No such container: deadbeef",
        code="subprocess.run(['docker','exec','deadbeef','ls'])",
        subtask=Subtask(id="t", description="test"),
        state={"container_id": "deadbeef", "container_name": "mc"},
    )
    assert result is not None
    assert "container_id" in result.state_patches

@test("MinecraftAdapter plan_fix: functional verify failure diagnoses correctly")
def _():
    a = MinecraftAdapter()
    st = Subtask(
        id="plugin_verify_function",
        description="Functionally verify...",
        contract=Contract(guaranteed_outputs=["blocks_verified", "all_blocks_pass"]),
        required_output_patterns=["RCON_RAW:", "GRAVITY_OK_STONE"],
    )
    result = a.plan_fix(
        error_text="Missing evidence in output: GRAVITY_OK_STONE",
        code="print('STATE:all_blocks_pass=True')",
        subtask=st,
        state={"container_id": "abc", "rcon_password": "pw"},
    )
    assert result is not None
    assert result.amended_task is not None
    # Must tell coder to DIAGNOSE, not remove
    assert "diagnose" in result.amended_task.lower() or "server_log" in result.amended_task.lower()
    # Must NOT remove plugin during retries (that's what killed us)
    assert len(result.cleanup_commands) == 0
    # Must NOT clear plugin state during retries
    assert "plugin_compiled" not in result.state_patches
    # Must have fix instructions about diagnosing
    assert len(result.fix_instructions) > 0

@test("MinecraftAdapter recovery_hints: functional verify failure diagnoses then rebuilds")
def _():
    a = MinecraftAdapter()
    st = Subtask(
        id="plugin_verify_function",
        description="Functionally verify gravity blocks",
        contract=Contract(guaranteed_outputs=["blocks_verified", "all_blocks_pass"]),
        required_output_patterns=["RCON_RAW:", "GRAVITY_OK_STONE"],
    )
    recovery = a.recovery_hints(
        subtask=st,
        errors=["Attempt 1: Missing evidence: GRAVITY_OK_STONE"],
        state={"container_id": "abc", "rcon_password": "pw", "verified_classpath": "/cp"},
    )
    assert recovery is not None
    ids = [s.id for s in recovery]
    # Must remove then rebuild
    assert "fix_remove_plugin" in ids
    assert "fix_compile" in ids
    assert ids.index("fix_remove_plugin") < ids.index("fix_compile")
    # Rebuild step must include reference Java code
    rebuild = [s for s in recovery if s.id == "fix_compile"][0]
    assert "spawnFallingBlock" in rebuild.description
    assert "runTaskTimer" in rebuild.description
    # Must re-verify
    assert "plugin_verify_function" in ids

@test("MinecraftAdapter plan_fix: server overload removes plugin and sets damage")
def _():
    a = MinecraftAdapter()
    st = Subtask(
        id="plugin_verify_function",
        description="Functionally verify...",
        contract=Contract(guaranteed_outputs=["blocks_verified", "all_blocks_pass"]),
    )
    result = a.plan_fix(
        error_text="EXECUTION_TIMED_OUT\nconnection refused",
        code="rcon('setblock 100 100 0 stone')",
        subtask=st,
        state={"container_id": "abc", "rcon_password": "pw",
               "plugin_jar_path": "/data/plugins/GravityBlocks.jar"},
    )
    assert result is not None
    assert result.damage_level == "server_overloaded"
    # Must remove the plugin
    assert len(result.cleanup_commands) > 0
    any_rm = any("rm" in cmd for cmd in result.cleanup_commands)
    assert any_rm
    # Must restart server
    any_restart = any("restart" in cmd for cmd in result.cleanup_commands)
    assert any_restart
    # Must clear plugin state
    assert "plugin_compiled" in result.state_patches

@test("WorkflowState approach history tracking")
def _():
    from agent.core.types import WorkflowState, ApproachRecord
    ws = WorkflowState(task="test")
    ws.approach_history.append(ApproachRecord(
        subtask_id="plugin_build", attempt=1,
        approach_summary="Used BlockPlaceEvent listener",
        outcome="fail_output", error_snippet="blocks did not fall",
        damage="none",
    ))
    ws.approach_history.append(ApproachRecord(
        subtask_id="plugin_build", attempt=2,
        approach_summary="Scanned ALL chunks every tick",
        outcome="fail_output", error_snippet="server crashed",
        damage="server_overloaded",
    ))
    # Filter by subtask
    h = ws.history_for("plugin_build")
    assert len(h) == 2
    # Format includes both attempts
    text = ws.format_history("plugin_build")
    assert "BlockPlaceEvent" in text
    assert "ALL chunks" in text
    assert "DAMAGE: server_overloaded" in text
    # Format says don't repeat
    assert "NOT repeat" in text

@test("MinecraftAdapter smoke test recovery diagnoses before rebuilding")
def _():
    a = MinecraftAdapter()
    st = Subtask(
        id="plugin_smoke_test",
        description="SMOKE TEST — verify plugin...",
        contract=Contract(guaranteed_outputs=["smoke_test"]),
        required_output_patterns=["SMOKE_PLACED:", "SMOKE_TEST:"],
    )
    recovery = a.recovery_hints(
        subtask=st,
        errors=["smoke_test=fail"],
        state={"container_id": "abc", "rcon_password": "pw", "verified_classpath": "/cp"},
    )
    assert recovery is not None
    ids = [s.id for s in recovery]
    # Must diagnose FIRST
    assert "fix_diagnose_plugin" in ids
    diagnose = [s for s in recovery if s.id == "fix_diagnose_plugin"][0]
    assert "JAVA_SOURCE:" in diagnose.required_output_patterns
    # Must rebuild after diagnose + remove
    assert "fix_rebuild_plugin" in ids
    assert ids.index("fix_diagnose_plugin") < ids.index("fix_remove_plugin")
    assert ids.index("fix_remove_plugin") < ids.index("fix_rebuild_plugin")
    # Must re-run smoke test at the end
    assert "plugin_smoke_test" in ids

@test("MinecraftAdapter recovery: plugin_build failure re-finds classpath and rebuilds")
def _():
    a = MinecraftAdapter()
    st = Subtask(
        id="plugin_build",
        description="Write and compile a Paper plugin",
        contract=Contract(guaranteed_outputs=["plugin_jar_path", "plugin_compiled"]),
        required_output_patterns=["COMPILE_OUTPUT:"],
    )
    recovery = a.recovery_hints(
        subtask=st,
        errors=["STATE:plugin_compiled=False indicates failure"],
        state={"container_id": "abc", "rcon_password": "pw"},
    )
    assert recovery is not None
    ids = [s.id for s in recovery]
    # Must have a compile step that uses the build tool (no separate classpath step)
    assert "fix_compile" in ids
    # Compile step should reference the build tool
    build_step = [s for s in recovery if s.id == "fix_compile"][0]
    assert "build_plugin" in build_step.description or "BUILD_COMPLETE" in build_step.description

@test("MinecraftAdapter plan_fix: plugin_compiled=False keeps classpath")
def _():
    a = MinecraftAdapter()
    st = Subtask(
        id="plugin_build",
        description="Write and compile a Paper plugin",
        contract=Contract(guaranteed_outputs=["plugin_jar_path", "plugin_compiled"]),
    )
    result = a.plan_fix(
        error_text="STATE:plugin_compiled=False indicates failure",
        code="print('STATE:plugin_compiled=False')",
        subtask=st,
        state={"container_id": "abc", "verified_classpath": "/data/old.jar"},
    )
    assert result is not None
    # Must NOT clear the classpath — it was verified
    assert "verified_classpath" not in result.state_patches
    # With auto-compile: no amended_task (no manual classpath guidance)
    # Must have useful instructions
    assert len(result.fix_instructions) > 0

@test("Planner recover: domain recovery runs before contract retry")
def _():
    from agent.agents.planner import PlannerAgent
    # The planner should try domain recovery first
    a = MinecraftAdapter()
    planner = PlannerAgent(a)
    st = Subtask(
        id="plugin_build",
        description="Write and compile a Paper plugin",
        contract=Contract(guaranteed_outputs=["plugin_jar_path", "plugin_compiled"]),
    )
    recovery = planner.recover(
        st,
        ["Attempt 1: contract violation: missing outputs ['plugin_jar_path']"],
        {"container_id": "abc", "rcon_password": "pw"},
    )
    assert recovery is not None
    ids = [s.id for s in recovery]
    # Should NOT be fix_state (the old broken behavior)
    assert "fix_state" not in ids
    # Should be fix_compile from domain recovery (build tool handles classpath)
    assert "fix_compile" in ids

@test("MinecraftAdapter rebuild step provides reference Java code")
def _():
    a = MinecraftAdapter()
    st = Subtask(
        id="plugin_verify_function",
        description="Functionally verify gravity blocks",
        contract=Contract(guaranteed_outputs=["blocks_verified", "all_blocks_pass"]),
        required_output_patterns=["RCON_RAW:", "GRAVITY_OK_STONE", "LOG_CHECK:"],
    )
    recovery = a.recovery_hints(
        subtask=st,
        errors=["STONE failed", "COBBLESTONE failed"],
        state={"container_id": "abc", "rcon_password": "pw", "verified_classpath": "/cp"},
    )
    rebuild = [s for s in recovery if s.id == "fix_compile"][0]
    # Must include reference Java implementation
    assert "spawnFallingBlock" in rebuild.description
    assert "runTaskTimer" in rebuild.description
    assert "Material.AIR" in rebuild.description

@test("MinecraftAdapter post_execute: skips non-plugin subtasks")
def _():
    a = MinecraftAdapter()
    er = ExecResult(stdout="some output", stderr="", exit_code=0, elapsed=1.0)
    st = Subtask(id="verify", description="Verify RCON connectivity")
    result = a.post_execute(er, st, {"container_id": "abc"}, "code")
    # Non-plugin subtask → pass through unchanged
    assert result is er

@test("MinecraftAdapter post_execute: skips if BUILD_COMPLETE already present")
def _():
    a = MinecraftAdapter()
    er = ExecResult(stdout="BUILD_COMPLETE", stderr="", exit_code=0, elapsed=1.0)
    st = Subtask(id="build", description="Write and compile the gravity plugin")
    result = a.post_execute(er, st, {"container_id": "abc"}, "code")
    # Already built → pass through unchanged
    assert result is er

@test("MinecraftAdapter post_execute: skips if no container_id")
def _():
    a = MinecraftAdapter()
    er = ExecResult(stdout="some output", stderr="", exit_code=1, elapsed=1.0)
    st = Subtask(id="build", description="Write and compile the gravity plugin")
    result = a.post_execute(er, st, {}, "code")
    # No container → pass through unchanged
    assert result is er

@test("MinecraftAdapter post_execute: skips language errors (exit 99)")
def _():
    a = MinecraftAdapter()
    er = ExecResult(stdout="", stderr="LANGUAGE ERROR: raw Java", exit_code=99, elapsed=1.0)
    st = Subtask(id="build", description="Write and compile the gravity plugin")
    result = a.post_execute(er, st, {"container_id": "abc"}, "code")
    # Language error → pass through (no point auto-compiling)
    assert result is er

# ══════════════════════════════════════════════════════════════
print("\n═══ Planner Helpers ═══")
# ══════════════════════════════════════════════════════════════
from agent.agents.planner import _parse_subtask_json, _sanitize_keys

@test("Parse subtask JSON")
def _():
    raw = '[{"id":"s1","description":"do thing","guaranteed_outputs":["x"]}]'
    r = _parse_subtask_json(raw)
    assert len(r) == 1 and r[0].contract.guaranteed_outputs == ["x"]

@test("Parse embedded JSON")
def _():
    raw = 'Plan: [{"id":"a","description":"first"}] done.'
    assert len(_parse_subtask_json(raw)) == 1

@test("Parse no JSON")
def _():
    assert _parse_subtask_json("no json here") == []

@test("Sanitize keys: strip values")
def _():
    assert _sanitize_keys(["plugin=true", "jar"]) == ["plugin", "jar"]

@test("Sanitize keys: dedup")
def _():
    assert _sanitize_keys(["a", "a", "b"]) == ["a", "b"]

# ══════════════════════════════════════════════════════════════
print("\n═══ Reasoning LM ═══")
# ══════════════════════════════════════════════════════════════
from agent.core.llm import _strip_thinking, _is_reasoning_model

@test("strip_thinking: removes think tags")
def _():
    text = '<think>\nLet me analyze this...\nThe answer is 42.\n</think>\nThe answer is 42.'
    result = _strip_thinking(text)
    assert result == "The answer is 42."
    assert "<think>" not in result

@test("strip_thinking: handles nested content")
def _():
    text = '<think>step 1\nstep 2\n```python\nprint("hi")\n```\n</think>\nFinal answer here.'
    result = _strip_thinking(text)
    assert result == "Final answer here."

@test("strip_thinking: no-op on clean text")
def _():
    text = "Just a normal response with no thinking."
    assert _strip_thinking(text) == text

@test("strip_thinking: handles multiple think blocks")
def _():
    text = '<think>first</think>\npart1\n<think>second</think>\npart2'
    result = _strip_thinking(text)
    assert "<think>" not in result
    assert "part1" in result
    assert "part2" in result

@test("is_reasoning_model: detects known models")
def _():
    assert _is_reasoning_model("qwq-32b")
    assert _is_reasoning_model("QwQ-32B-Q4_K_M")
    assert _is_reasoning_model("qwq-8k:latest")
    assert _is_reasoning_model("deepseek-r1-distill-qwen-14b")
    assert _is_reasoning_model("qwen3-32b")
    assert _is_reasoning_model("qwen3:14b")
    assert _is_reasoning_model("qwq-planner-16k")

@test("is_reasoning_model: ignores non-reasoning models")
def _():
    assert not _is_reasoning_model("qwen2.5-coder:32b")
    assert not _is_reasoning_model("llama3.1:8b")
    assert not _is_reasoning_model("codestral:latest")
    assert not _is_reasoning_model("qwen3coder-16k:latest")
    assert not _is_reasoning_model("qwen3-coder:14b")
    assert not _is_reasoning_model("Qwen3Coder-32B")

@test("Config reasoning flag resolves correctly")
def _():
    from agent.core.config import LLMConfig, ModelConfig
    cfg = LLMConfig(model_name="qwen3coder:latest")
    cfg.role_models["coder"] = ModelConfig(model_name="qwen3coder:latest", reasoning=1)
    cfg.role_models["planner"] = ModelConfig(model_name="qwq:latest", reasoning=0)
    coder = cfg.resolve("coder")
    planner = cfg.resolve("planner")
    assert coder.reasoning == 1   # forced on despite non-reasoning name
    assert planner.reasoning == 0  # forced off despite reasoning name
    default = cfg.resolve("default")
    assert default.reasoning == -1  # auto

# ══════════════════════════════════════════════════════════════
print("\n═══ Discovery Agent ═══")
# ══════════════════════════════════════════════════════════════
from agent.agents.discovery import DiscoveryAgent

class FakeDomain(DomainAdapter):
    @property
    def name(self): return "fake"
    def detect(self, task): return 1.0
    def discovery_commands(self, task, subtask, state):
        from agent.core.types import DiscoveryCommand
        return [DiscoveryCommand(cmd=["echo","hello"], description="test", state_key="greeting")]
    def extract_task_values(self, task, subtask):
        if "bob" in task.lower():
            return ["bob"], {"target": "bob"}
        return [], {}

@test("Discovery: basic")
def _():
    a = DiscoveryAgent(FakeDomain(), timeout=10)
    st = Subtask(id="t", description="test")
    r = a.discover(st, {}, "test")
    assert r.state.get("greeting") == "hello"

@test("Discovery: state passthrough")
def _():
    a = DiscoveryAgent(FakeDomain(), timeout=10)
    st = Subtask(id="t", description="test")
    r = a.discover(st, {"old": "val"}, "test")
    assert r.state["old"] == "val" and r.state["greeting"] == "hello"

@test("Discovery: task value extraction")
def _():
    a = DiscoveryAgent(FakeDomain(), timeout=10)
    st = Subtask(id="t", description="deop bob")
    r = a.discover(st, {}, "deop bob")
    assert r.state.get("target") == "bob"
    assert "bob" in st.required_values

@test("Discovery: null domain")
def _():
    a = DiscoveryAgent(NullDomain(), timeout=10)
    st = Subtask(id="t", description="test")
    r = a.discover(st, {}, "test")
    assert r.state == {}

from agent.agents.coder import _extract_code

@test("Extract code: strips embedded ```java fences")
def _():
    code = 'x = 1\n```java\nclass Foo {}\n```\ny = 2'
    result = _extract_code(code)
    assert "```" not in result
    assert "x = 1" in result
    assert "y = 2" in result

@test("Extract code: handles wrapped ```python block")
def _():
    code = '```python\nprint("hello")\n```'
    result = _extract_code(code)
    assert result == 'print("hello")'
    assert "```" not in result

@test("Extract code: sanitizes bare STEP labels to comments")
def _():
    code = 'import subprocess\nSTEP 1: Create dirs\nr = subprocess.run(["ls"])\nSTEP 2a: Source self-test\nprint("done")'
    result = _extract_code(code)
    assert "# STEP 1:" in result
    assert "# STEP 2a:" in result
    assert 'import subprocess' in result
    assert 'print("done")' in result
    compile(result, "<test>", "exec")

@test("Extract code: sanitizes bare --- labels to comments")
def _():
    code = 'import subprocess\n--- Creating directory...\nr = subprocess.run(["ls"])\n--- Compiling plugin\nprint("done")'
    result = _extract_code(code)
    assert "# ---" in result
    assert 'import subprocess' in result
    assert 'print("done")' in result
    compile(result, "<test>", "exec")

@test("Extract code: wraps bare STATE: lines in print()")
def _():
    code = 'import subprocess\nprint("hello")\nSTATE:plugin_compiled=True\nSTATE:plugin_jar_path=/data/plugins/Test.jar'
    result = _extract_code(code)
    assert "print('STATE:plugin_compiled=True')" in result
    assert "print('STATE:plugin_jar_path=/data/plugins/Test.jar')" in result
    compile(result, "<test>", "exec")

@test("Extract code: compile-and-fix catches novel bare labels")
def _():
    # A label pattern we haven't seen before — should be caught by compile-and-fix
    code = 'import subprocess\nPhase 1: Setup environment\nr = subprocess.run(["ls"])\nprint("done")'
    result = _extract_code(code)
    # Should be compilable now
    compile(result, "<test>", "exec")
    assert 'import subprocess' in result
    assert 'print("done")' in result

@test("Extract code: preserves STEP inside print/strings")
def _():
    code = 'print("STEP 1: doing thing")\nx = "STEP 2: hello"'
    result = _extract_code(code)
    assert 'print("STEP 1: doing thing")' in result
    assert 'x = "STEP 2: hello"' in result

@test("MinecraftAdapter extract_state captures plugin source dir from output")
def _():
    a = MinecraftAdapter()
    output = "cat > /tmp/MyPlugin/src/com/mypkg/MyPlugin.java\nJAVA_SOURCE: package com.mypkg;"
    st = Subtask(id="1", description="Write plugin source")
    result = a.extract_state(output, st, {})
    assert result.get("plugin_source_dir") == "/tmp/MyPlugin/src"

@test("MinecraftAdapter extract_state captures deployed jar path")
def _():
    a = MinecraftAdapter()
    output = "DEPLOYED: /data/plugins/GravityBlocks.jar\nSTATE:plugin_deployed=true"
    st = Subtask(id="5", description="Deploy plugin")
    result = a.extract_state(output, st, {})
    assert result.get("plugin_jar_path") == "/data/plugins/GravityBlocks.jar"

@test("FixPlanner: 'cannot access' file-not-found does NOT trigger classpath fix")
def _():
    from agent.reviewer.fix_planner import FixPlanner
    fp = FixPlanner(MinecraftAdapter())
    verdict = ReviewResult(verdict=Verdict.FAIL_OUTPUT, reason="cannot access '/path/to/source/*.java': No such file or directory")
    exec_result = ExecResult(exit_code=1, stdout="ERROR: No Java source files found in /path/to/source", stderr="", elapsed=1.0)
    plan = fp.plan_fix(verdict, exec_result, "code", Subtask(id="3", description="Compile plugin"), {})
    # Should NOT diagnose as classpath issue
    assert "classpath" not in (plan.diagnosis or "").lower() or "Incomplete" not in (plan.diagnosis or "")

@test("MinecraftAdapter coding_guidance includes execution environment header")
def _():
    a = MinecraftAdapter()
    g = a.coding_guidance("create a gravity plugin",
                          Subtask(id="1", description="Write plugin source"),
                          {"container_id": "abc", "rcon_password": "pw"})
    assert "EXECUTION ENVIRONMENT" in g
    assert "NEVER use open()" in g

@test("FixPlanner caps amended_task at 2000 chars")
def _():
    from agent.reviewer.fix_planner import FixPlanner
    fp = FixPlanner(MinecraftAdapter())
    # Simulate a verdict with a very long error containing classpath
    fake_cp = ":".join([f"/data/libraries/fake/jar{i}.jar" for i in range(200)])
    verdict = ReviewResult(verdict=Verdict.FAIL_EXIT_CODE, reason=f"error: cannot access JavaPlugin\n{fake_cp}")
    exec_result = ExecResult(exit_code=2, stdout=f"CLASSPATH: {fake_cp}", stderr="error: cannot access JavaPlugin", elapsed=1.0)
    plan = fp.plan_fix(verdict, exec_result, "code", Subtask(id="1", description="Compile plugin"), {"verified_classpath": fake_cp})
    # amended_task should be capped
    if plan.amended_task:
        assert len(plan.amended_task) <= 2020  # 2000 + "[truncated]"
    # diagnosis should be capped
    if plan.diagnosis:
        assert len(plan.diagnosis) <= 210  # 200 + "..."

@test("Coder prompt puts guidance BEFORE task description")
def _():
    from agent.agents.coder import CoderAgent
    import inspect
    source = inspect.getsource(CoderAgent._gen_standard)
    guidance_pos = source.find("guidance}\n")
    task_pos = source.find("SUBTASK")
    assert guidance_pos < task_pos, "Guidance should come before task in prompt"

# ══════════════════════════════════════════════════════════════
print("\n═══ Domain Hooks ═══")
# ══════════════════════════════════════════════════════════════

@test("MinecraftAdapter validate_goal: gravity key false fails")
def _():
    a = MinecraftAdapter()
    result = a.validate_goal("make stone gravity", {"stone_gravity": "false"})
    assert result is not None
    assert "Gravity" in result

@test("MinecraftAdapter validate_goal: missing gravity key fails")
def _():
    a = MinecraftAdapter()
    result = a.validate_goal("make stone gravity affected", {"plugin_compiled": "True"})
    assert result is not None
    assert "missing" in result.lower()

@test("MinecraftAdapter validate_goal: passes when gravity verified")
def _():
    a = MinecraftAdapter()
    result = a.validate_goal("make stone gravity affected", {"stone_gravity": "True"})
    assert result is None

@test("NullDomain validate_goal: always passes")
def _():
    result = NullDomain().validate_goal("anything", {"any": "state"})
    assert result is None

@test("MinecraftAdapter recovery_wait: server_overloaded returns >0")
def _():
    a = MinecraftAdapter()
    assert a.recovery_wait("server_overloaded") > 0
    assert a.recovery_wait("world_damage") > 0
    assert a.recovery_wait("none") == 0

@test("NullDomain recovery_wait: always 0")
def _():
    assert NullDomain().recovery_wait("server_overloaded") == 0

# ══════════════════════════════════════════════════════════════
# Summary
# ══════════════════════════════════════════════════════════════
total = passed + failed
print(f"\n{'═' * 50}")
print(f"Results: {passed}/{total} passed, {failed} failed")
if errors:
    print("\nFailures:")
    for name, e in errors:
        print(f"  ✗ {name}")
        traceback.print_exception(type(e), e, e.__traceback__)
print(f"{'═' * 50}")
sys.exit(1 if failed else 0)
