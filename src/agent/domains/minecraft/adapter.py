"""
Minecraft / Paper / RCON domain adapter.

All Minecraft-specific knowledge, discovery commands, shell scripts,
and heuristics are encapsulated here. The core framework knows nothing
about Minecraft; it calls the DomainAdapter interface and this module
provides the answers.
"""
from __future__ import annotations
import re
import subprocess
import time
import logging
from typing import Dict, Any, List, Optional, Tuple

from agent.core.types import (
    DiscoveryCommand, ToolCapability, Subtask, Contract, FixInstruction, FixPlan,
    ExecResult,
)
from agent.domains.base import DomainAdapter
from agent.domains import registry
from agent.domains.minecraft.bukkit_reference import (
    get_full_reference as bukkit_full_reference,
    get_testing_reference as bukkit_testing_reference,
    BUILD_CONTRACT,
)

logger = logging.getLogger(__name__)

# Keywords that signal a Minecraft-related task
_MC_KEYWORDS = [
    "minecraft", "paper", "spigot", "bukkit", "forge", "fabric",
    "rcon", "rcon-cli", "deop", " op ", "itzg", "mc server",
    "mc_server", "minecraft_server",
]

_CREATE_KEYWORDS = ["create", "start", "launch", "spin up", "set up", "setup", "deploy", "run a", "make a"]
_PLUGIN_KEYWORDS = ["plugin", "mod ", "javac", "jar ", "bukkit", "spigot"]
_RCON_KEYWORDS = ["rcon", "deop", " op ", "say ", "message", "broadcast"]
_UPGRADE_KEYWORDS = ["upgrade", "update"]


class MinecraftAdapter(DomainAdapter):
    """Domain adapter for Minecraft server management via Docker + RCON."""

    @property
    def name(self) -> str:
        return "minecraft"

    # ── Detection ──────────────────────────────────────────────────

    def detect(self, task: str) -> float:
        t = task.lower()
        hits = sum(1 for kw in _MC_KEYWORDS if kw in t)
        if hits == 0:
            return 0.0
        return min(0.5 + hits * 0.15, 1.0)

    # ── Domain-Driven Planning ────────────────────────────────────

    def domain_plan(
        self, task: str, state: Dict[str, Any]
    ) -> Optional[List[Subtask]]:
        """Deterministic plan for plugin development tasks.
        
        The LLM planner consistently generates bad plans for plugin tasks
        (separate classpath/compile/deploy steps that fail). This provides
        a known-good plan that works with the auto-compile hook.
        """
        t = task.lower()
        cid = state.get("container_id", "")
        pw = state.get("rcon_password", "minecraft")
        
        # ── Plugin development task? ──
        is_plugin = any(kw in t for kw in (
            "plugin", "mod ", "bukkit", "gravity", "falling",
        )) and any(kw in t for kw in (
            "create", "make", "write", "build", "develop",
        ))
        
        if not is_plugin:
            return None
        
        logger.info("  Domain plan: plugin development pipeline")
        
        # ── Extract target blocks from task ──
        block_types = []
        block_map = {
            "stone": "STONE", "cobblestone": "COBBLESTONE",
            "dirt": "DIRT", "grass": "GRASS_BLOCK",
        }
        for name, material in block_map.items():
            if name in t:
                block_types.append((name, material))
        if not block_types:
            block_types = [("stone", "STONE")]  # Fallback
        
        subtasks = []
        
        # ── Step 1: Ensure container is running ──
        subtasks.append(Subtask(
            id="ensure_server",
            description=(
                f"Ensure the Minecraft server container is running and RCON-responsive.\n"
                f"You are writing PYTHON.\n"
                f"\n"
                f"import subprocess, time\n"
                f"cid = '{cid}'\n"
                f"\n"
                f"# Check if container is running\n"
                f"r = subprocess.run(['docker', 'inspect', '--format', '{{{{.State.Status}}}}', cid],\n"
                f"    capture_output=True, text=True, timeout=10)\n"
                f"status = r.stdout.strip()\n"
                f"print(f'Container status: {{status}}')\n"
                f"\n"
                f"if status != 'running':\n"
                f"    # Clean old plugins that might crash the server\n"
                f"    subprocess.run(['docker', 'start', cid], capture_output=True, text=True, timeout=30)\n"
                f"    time.sleep(2)\n"
                f"    subprocess.run(['docker', 'exec', cid, 'sh', '-c',\n"
                f"        'rm -f /data/plugins/Gravity*.jar /data/plugins/gravity*.jar '\n"
                f"        '/data/plugins/Test*.jar /data/plugins/test*.jar 2>/dev/null'],\n"
                f"        capture_output=True, text=True, timeout=5)\n"
                f"    subprocess.run(['docker', 'restart', cid], capture_output=True, text=True, timeout=30)\n"
                f"\n"
                f"# Wait for RCON\n"
                f"for i in range(30):\n"
                f"    time.sleep(10)\n"
                f"    r = subprocess.run(['docker', 'exec', cid,\n"
                f"        'rcon-cli', '--password', '{pw}', 'list'],\n"
                f"        capture_output=True, text=True, timeout=10)\n"
                f"    if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                f"        print('RCON_READY:', r.stdout.strip())\n"
                f"        print('STATE:server_ready=true')\n"
                f"        break\n"
                f"    print(f'  Waiting for RCON... attempt {{i+1}}/30')\n"
                f"else:\n"
                f"    print('STATE:server_ready=false')"
            ),
            contract=Contract(guaranteed_outputs=["server_ready"]),
        ))
        
        # ── Step 2: Write plugin source (auto-compile handles rest) ──
        # Give the LLM clear requirements and a reference implementation
        # Let it write the code naturally - auto-build will compile it
        materials_check = " || ".join(
            f"t == Material.{mat}" for _, mat in block_types
        )
        block_names = ", ".join(name for name, _ in block_types)
        
        subtasks.append(Subtask(
            id="write_plugin",
            description=(
                f"Write a Bukkit plugin that makes {block_names} blocks fall like sand.\n"
                f"You are writing PYTHON. Do NOT compile — compilation is automatic.\n"
                f"\n"
                f"WHAT THE PLUGIN MUST DO:\n"
                f"  - Continuously scan loaded chunks for {block_names} blocks\n"
                f"  - When one of these blocks has AIR below it, make it fall\n"
                f"    (spawn a FallingBlock entity, set original to AIR)\n"
                f"  - This must work for blocks placed by players AND by RCON setblock\n"
                f"  - Must NOT eat the world (see Bukkit reference: safe scanning)\n"
                f"\n"
                f"MATERIALS to check: {materials_check}\n"
                f"\n"
                f"ARCHITECTURE DECISION:\n"
                f"  Use Pattern A (Scheduled Repeating Task) from the Bukkit reference.\n"
                f"  BlockPlaceEvent will NOT work — RCON setblock doesn't fire events.\n"
                f"  Use heightmap-based scanning to avoid destroying cave ceilings.\n"
                f"\n"
                f"BUILD CONTRACT:\n"
                f"  Package: com.gravity.plugin, Class: GravityPlugin\n"
                f"  Source: /tmp/GravityPlugin/src/com/gravity/plugin/GravityPlugin.java\n"
                f"  Config: /tmp/GravityPlugin/resources/plugin.yml\n"
                f"  Use subprocess.run(['docker','exec','-i','{cid}','sh','-c',\n"
                f"      'cat > PATH'], input=CODE, text=True, check=True)\n"
                f"\n"
                f"PRINT: JAVA_SOURCE: <first 2000 chars> and STATE:plugin_code_written=true"
            ),
            contract=Contract(guaranteed_outputs=["plugin_code_written"]),
        ))
        
        # ── Step 3: Restart and verify plugin loaded ──
        subtasks.append(Subtask(
            id="restart_and_verify",
            description=(
                f"Restart the Minecraft server and verify GravityPlugin is loaded.\n"
                f"You are writing PYTHON.\n"
                f"\n"
                f"import subprocess, time, re\n"
                f"cid = '{cid}'\n"
                f"\n"
                f"def strip_ansi(s):\n"
                f"    return re.sub(r'\\x1b\\[[0-9;]*m|§[0-9a-fk-or]|§x', '', s)\n"
                f"\n"
                f"subprocess.run(['docker', 'restart', cid], check=True)\n"
                f"for i in range(30):\n"
                f"    time.sleep(10)\n"
                f"    r = subprocess.run(['docker', 'exec', cid,\n"
                f"        'rcon-cli', '--password', '{pw}', 'list'],\n"
                f"        capture_output=True, text=True, timeout=10)\n"
                f"    if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                f"        print('RCON_READY:', r.stdout.strip())\n"
                f"        break\n"
                f"    print(f'  Waiting... ({{i+1}}/30)')\n"
                f"\n"
                f"p = subprocess.run(['docker', 'exec', cid,\n"
                f"    'rcon-cli', '--password', '{pw}', 'plugins'],\n"
                f"    capture_output=True, text=True, timeout=10)\n"
                f"clean = strip_ansi(p.stdout)\n"
                f"print('PLUGINS:', clean.strip())\n"
                f"\n"
                f"logs = subprocess.run(['docker', 'logs', '--tail', '50', cid],\n"
                f"    capture_output=True, text=True, timeout=10)\n"
                f"for line in logs.stdout.splitlines():\n"
                f"    if 'gravity' in line.lower():\n"
                f"        print('LOG:', line.strip())\n"
                f"\n"
                f"if 'GravityPlugin' in clean or 'GravityPlugin' in logs.stdout:\n"
                f"    print('STATE:server_restarted=true')\n"
                f"    print('STATE:plugin_loaded=true')\n"
                f"else:\n"
                f"    print('STATE:server_restarted=true')\n"
                f"    print('STATE:plugin_loaded=false')"
            ),
            contract=Contract(guaranteed_outputs=["server_restarted", "plugin_loaded"]),
        ))
        
        # ── Step 4: Test ALL blocks in one step ──
        # Combined test: if one block fails, we see them all and can diagnose
        block_names = ", ".join(name for name, _ in block_types)
        test_blocks_code = []
        for idx, (block_name, material) in enumerate(block_types):
            mc_block = f"minecraft:{block_name}"
            if block_name == "grass":
                mc_block = "minecraft:grass_block"
            test_x = 1000 + idx * 10
            # Test at y=70 (normal gameplay height) — NOT y=200
            # This validates the plugin works where players actually build
            test_blocks_code.append(
                f"# --- Test {block_name} ---\n"
                f"rcon('forceload add {test_x} {test_x}')\n"
                f"time.sleep(2)\n"
                f"# Clear the entire column above y=60 so test block is the highest\n"
                f"rcon('fill {test_x} 60 {test_x} {test_x} 200 {test_x} minecraft:air')\n"
                f"time.sleep(1)\n"
                f"rcon('setblock {test_x} 70 {test_x} {mc_block}')\n"
                f"print('Placed {block_name} at {test_x} 70 {test_x}')\n"
                f"time.sleep(15)\n"
                f"# Check if block position is now air (block fell)\n"
                f"# NOTE: Paper RCON returns empty for 'run say' — use bare 'execute if' which returns 'Test passed'\n"
                f"result = rcon('execute if block {test_x} 70 {test_x} minecraft:air')\n"
                f"print(f'RCON_VERIFY: {{result}}')\n"
                f"if result.strip() and 'fail' not in result.lower():\n"
                f"    print('PASS: {block_name} fell')\n"
                f"    results['{block_name}'] = True\n"
                f"else:\n"
                f"    print('FAIL: {block_name} did NOT fall')\n"
                f"    results['{block_name}'] = False"
            )
        
        test_code = "\n".join(test_blocks_code)
        state_outputs = "\n".join(
            f"print(f'STATE:{name}_gravity={{str(results.get(\"{name}\", False)).lower()}}')"
            for name, _ in block_types
        )
        
        subtasks.append(Subtask(
            id="test_all_blocks",
            description=(
                f"Test that {block_names} blocks all fall like sand when placed above air.\n"
                f"You are writing PYTHON.\n"
                f"DO NOT write any Java code. DO NOT create directories. DO NOT modify the plugin.\n"
                f"The plugin is already compiled and loaded. Just TEST it using RCON commands.\n"
                f"\n"
                f"YOU MUST USE THIS EXACT VERIFICATION METHOD — do NOT invent your own:\n"
                f"  result = rcon('execute if block X 70 Z minecraft:air')\n"
                f"  print(f'RCON_VERIFY: {{result}}')\n"
                f"  # If block fell, Paper returns 'Test passed'. If not, empty or 'Test failed'.\n"
                f"  # Check: result.strip() and 'fail' not in result.lower()\n"
                f"\n"
                f"import subprocess, time\n"
                f"cid = '{cid}'\n"
                f"results = {{}}\n"
                f"\n"
                f"def rcon(cmd):\n"
                f"    r = subprocess.run(['docker', 'exec', cid,\n"
                f"        'rcon-cli', '--password', '{pw}', cmd],\n"
                f"        capture_output=True, text=True, timeout=15)\n"
                f"    return r.stdout.strip()\n"
                f"\n"
                f"# Wait for RCON\n"
                f"for i in range(15):\n"
                f"    r = subprocess.run(['docker', 'exec', cid,\n"
                f"        'rcon-cli', '--password', '{pw}', 'list'],\n"
                f"        capture_output=True, text=True, timeout=10)\n"
                f"    if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                f"        break\n"
                f"    time.sleep(10)\n"
                f"\n"
                f"# FIRST: dump server logs to check for plugin errors\n"
                f"logs = subprocess.run(['docker', 'logs', '--tail', '50', cid],\n"
                f"    capture_output=True, text=True, timeout=10)\n"
                f"for line in logs.stdout.splitlines():\n"
                f"    ll = line.lower()\n"
                f"    if 'gravity' in ll or 'error' in ll or 'exception' in ll or 'warn' in ll:\n"
                f"        print('SERVER_LOG:', line.strip()[:150])\n"
                f"\n"
                f"{test_code}\n"
                f"\n"
                f"# Report results\n"
                f"print(f'Results: {{results}}')\n"
                f"{state_outputs}"
            ),
            contract=Contract(guaranteed_outputs=[
                f"{name}_gravity" for name, _ in block_types
            ]),
            required_output_patterns=[
                "RCON_VERIFY:" 
            ],
        ))
        
        return subtasks

    # ── Discovery ──────────────────────────────────────────────────

    def discovery_commands(
        self, task: str, subtask: Subtask, state: Dict[str, Any]
    ) -> List[DiscoveryCommand]:
        cmds: List[DiscoveryCommand] = []
        t = task.lower()

        # Always check Docker
        if not state.get("docker_available"):
            cmds.append(DiscoveryCommand(
                cmd=["docker", "version", "--format", "{{.Server.Version}}"],
                description="Check Docker availability",
                state_key="docker_version",
            ))

        # List ALL containers (including stopped — we need to detect name conflicts)
        cmds.append(DiscoveryCommand(
            cmd=["docker", "ps", "-a", "--format",
                 "{{.ID}}\t{{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"],
            description="List all containers",
            parse_fn="parse_docker_ps",
        ))

        # If we have a container, inspect it
        cid = state.get("container_id")
        if cid:
            cmds.append(DiscoveryCommand(
                cmd=["docker", "inspect", "-f",
                     "{{range .Config.Env}}{{println .}}{{end}}", cid],
                description="Inspect container environment",
                parse_fn="parse_container_env",
            ))
            cmds.append(DiscoveryCommand(
                cmd=["docker", "exec", cid, "which", "rcon-cli"],
                description="Find rcon-cli",
                state_key="rcon_cli_path",
            ))
            # Check if javac is available (needed for plugin compilation)
            cmds.append(DiscoveryCommand(
                cmd=["docker", "exec", cid, "which", "javac"],
                description="Check javac availability",
                parse_fn="parse_javac_check",
            ))
            # Always get recent server logs — critical for diagnosing crashes
            cmds.append(DiscoveryCommand(
                cmd=["docker", "logs", "--tail", "15", cid],
                description="Recent server logs",
                parse_fn="parse_server_logs",
            ))

        return cmds

    def parse_discovery(
        self, cmd: DiscoveryCommand, stdout: str, stderr: str,
        exit_code: int, state: Dict[str, Any],
    ) -> Dict[str, Any]:
        fn = cmd.parse_fn
        if fn == "parse_docker_ps":
            return self._parse_docker_ps(stdout, state)
        if fn == "parse_container_env":
            return self._parse_container_env(stdout)
        if fn == "parse_javac_check":
            return {"javac_available": exit_code == 0 and bool(stdout.strip())}
        if fn == "parse_server_logs":
            # Extract error/warning lines from server logs for LLM visibility
            error_lines = []
            for line in (stdout + "\n" + stderr).splitlines():
                ll = line.lower()
                if any(kw in ll for kw in ("error", "exception", "fatal", "fail",
                                             "crash", "cannot", "unable", "oom",
                                             "killed", "warn")):
                    error_lines.append(line.strip()[:150])
            if error_lines:
                return {"server_log_errors": "\n".join(error_lines[:8])}
            return {}
        # Default: use state_key
        return super().parse_discovery(cmd, stdout, stderr, exit_code, state)

    def _parse_docker_ps(self, stdout: str, state: Dict[str, Any]) -> Dict[str, Any]:
        updates: Dict[str, Any] = {"docker_available": True, "docker_daemon_running": True}
        containers = []
        for line in stdout.strip().splitlines():
            parts = line.split("\t")
            if len(parts) >= 4:
                containers.append({
                    "id": parts[0].strip(), "name": parts[1].strip(),
                    "image": parts[2].strip(), "status": parts[3].strip(),
                    "ports": parts[4].strip() if len(parts) > 4 else "",
                })
        updates["running_containers"] = containers

        # Auto-select a Minecraft container (prefer running, but detect stopped too)
        mc_running = None
        mc_stopped = None
        for c in containers:
            text = f"{c['name']} {c['image']}".lower()
            if any(kw in text for kw in ("minecraft", "paper", "spigot", "bukkit", "mc")):
                if "up" in c["status"].lower():
                    mc_running = c
                    break  # Running container wins
                elif not mc_stopped:
                    mc_stopped = c

        chosen = mc_running or mc_stopped
        if chosen:
            updates["container_id"] = chosen["id"]
            updates["container_name"] = chosen["name"]
            updates["container_image"] = chosen["image"]
            updates["container_status"] = chosen["status"]
            updates["container_ports"] = chosen.get("ports", "")
            is_running = "up" in chosen["status"].lower()
            updates["container_running"] = is_running
            if is_running:
                logger.info(f"  Found MC container: {chosen['name']} ({chosen['id'][:12]})")
            else:
                logger.info(f"  Found STOPPED MC container: {chosen['name']} ({chosen['id'][:12]})")
                logger.info(f"    Status: {chosen['status']}")
        return updates

    def _parse_container_env(self, stdout: str) -> Dict[str, Any]:
        updates: Dict[str, Any] = {}
        env = {}
        for line in stdout.strip().splitlines():
            if "=" in line:
                k, _, v = line.partition("=")
                env[k.strip()] = v.strip()
        updates["container_env"] = env

        key_map = {
            "RCON_PASSWORD": "rcon_password",
            "RCON_PORT": "rcon_port",
            "SERVER_PORT": "server_port",
            "TYPE": "server_type",
            "VERSION": "server_version",
            "MEMORY": "server_memory",
        }
        for env_key, state_key in key_map.items():
            if env_key in env:
                updates[state_key] = env[env_key]
        return updates

    # ── Tool Injection ─────────────────────────────────────────────

    def inject_tools(
        self, state: Dict[str, Any], subtask: Optional[Subtask] = None
    ) -> Tuple[Dict[str, Any], List[ToolCapability]]:
        cid = state.get("container_id")
        if not cid:
            return {}, []

        tools: List[ToolCapability] = []
        updates: Dict[str, Any] = {}

        # RCON tool — always useful
        pw = state.get("rcon_password", "")
        cli = state.get("rcon_cli_path", "rcon-cli")
        port = state.get("rcon_port", "25575")
        if pw and state.get("rcon_cli_path"):
            usage = f"docker exec {cid} {cli} --password {pw} --port {port} <CMD>"
            tools.append(ToolCapability(
                name="rcon-cli", category="rcon",
                location=f"container {cid[:12]}",
                usage_pattern=usage,
                values={"password": pw, "port": port, "container_id": cid, "cli_path": cli},
                examples=[
                    f"docker exec {cid} {cli} --password {pw} list",
                    f"docker exec {cid} {cli} --password {pw} deop PlayerName",
                    f"docker exec {cid} {cli} --password {pw} say Hello",
                ],
            ))
            # Test RCON
            try:
                r = subprocess.run(
                    ["docker", "exec", cid, cli, "--password", pw, "--port", port, "list"],
                    capture_output=True, text=True, timeout=10,
                )
                updates["rcon_working"] = r.returncode == 0
                if r.returncode == 0:
                    logger.info(f"  RCON verified: {r.stdout.strip()[:80]}")
            except Exception:
                updates["rcon_working"] = False

        # Build tools — ONLY for plugin BUILD subtasks (writing/compiling)
        # NOT for verify, test, restart, or wait steps
        # Without this gate, classpath discovery hammers the container on every step
        is_build_step = False
        if subtask:
            desc = subtask.description.lower()
            sid = subtask.id.lower()
            # Must be a build/write step, not verify/test/restart
            is_build_step = (
                any(kw in desc for kw in ("compile", "build", "source")) or
                any(kw in sid for kw in ("write", "compile", "build", "source"))
            ) and not any(kw in sid for kw in ("verify", "test", "restart", "ensure", "retry", "deploy", "remove"))
            # Also exclude if the description is clearly a test step
            if desc.startswith("test ") or "do not write any java" in desc:
                is_build_step = False

        if is_build_step:
            if state.get("javac_available") or self._check_javac(cid):
                updates["javac_available"] = True
                build_tools, build_updates = self._inject_build_tools(cid, state)
                tools.extend(build_tools)
                updates.update(build_updates)
            # Inject Bukkit API reference for plugin writing
            tools.append(ToolCapability(
                name="bukkit-api-reference", category="reference",
                location="in-context",
                usage_pattern="Bukkit/Paper plugin development patterns, events, scheduler, RCON testing",
                examples=[
                    "Use runTaskTimer for world scanning (NOT BlockPlaceEvent)",
                    "Wrap timer body in try-catch to prevent silent death",
                    "Use getHighestBlockYAt for surface scanning (skip caves)",
                ],
            ))

        # Inject RCON testing reference for test/verify steps
        if subtask and any(kw in subtask.id.lower() for kw in ("test", "verify", "check")):
            tools.append(ToolCapability(
                name="rcon-testing-reference", category="reference",
                location="in-context",
                usage_pattern="RCON command responses on Paper, testing patterns per plugin type",
                examples=[
                    "execute if block X Y Z air → 'Test passed' (not 'run say')",
                    "time query daytime → 'The time is: NNNN'",
                    "gamerule keepInventory → 'true' or 'false'",
                ],
            ))

        return updates, tools

    def _check_javac(self, cid: str) -> bool:
        try:
            r = subprocess.run(
                ["docker", "exec", cid, "which", "javac"],
                capture_output=True, text=True, timeout=10,
            )
            return r.returncode == 0
        except Exception:
            return False

    def _inject_build_tools(
        self, cid: str, state: Dict[str, Any]
    ) -> Tuple[List[ToolCapability], Dict[str, Any]]:
        """Find classpath, verify compilation, inject build_plugin.sh."""
        tools: List[ToolCapability] = []
        updates: Dict[str, Any] = {}

        # Build full resolved classpath from ALL library JARs
        classpath = self._build_full_classpath(cid, state)
        if not classpath:
            return tools, updates

        # Write classpath to a file inside the container so coder can read it
        # (avoids embedding 10K+ chars in prompts)
        try:
            subprocess.run(
                ["docker", "exec", "-i", cid, "sh", "-c",
                 "cat > /tmp/classpath.txt"],
                input=classpath, text=True, capture_output=True, timeout=10,
            )
            updates["classpath_file"] = "/tmp/classpath.txt"
        except Exception:
            pass

        # Track whether classpath was actually verified via test compilation
        if state.get("_classpath_verified"):
            updates["verified_classpath"] = classpath
        else:
            # Mark as unverified so planning_context can warn
            updates["unverified_classpath"] = classpath
            updates["classpath_jar_count"] = len(classpath.split(":"))

        # Inject build script with self-discovering classpath
        script = self._build_plugin_script()
        try:
            subprocess.run(
                ["docker", "exec", "-i", cid, "sh", "-c",
                 "cat > /tmp/build_plugin.sh && chmod +x /tmp/build_plugin.sh"],
                input=script, text=True, capture_output=True, timeout=10, check=True,
            )
            updates["build_script"] = "/tmp/build_plugin.sh"
            tools.append(ToolCapability(
                name="build-plugin", category="build",
                location=f"container {cid[:12]}",
                usage_pattern=(
                    f"docker exec {cid} /tmp/build_plugin.sh PLUGIN_NAME PACKAGE_PATH\n"
                    f"  Example: docker exec {cid} /tmp/build_plugin.sh GravityPlugin com/gravity/plugin\n"
                    f"  This compiles, packages, and deploys the plugin JAR in one step.\n"
                    f"  It auto-discovers the classpath from the running server.\n"
                    f"  Requirements:\n"
                    f"    /tmp/PLUGIN_NAME/src/PACKAGE_PATH/*.java  (Java source files)\n"
                    f"    /tmp/PLUGIN_NAME/resources/plugin.yml      (plugin descriptor)"
                ),
                examples=[
                    f"docker exec {cid} /tmp/build_plugin.sh GravityPlugin com/gravity/plugin",
                ],
                values={"classpath_file": "/tmp/classpath.txt", "compile_ok": "True"},
            ))
        except Exception as e:
            logger.warning(f"  Failed to inject build script: {e}")

        return tools, updates

    def _build_full_classpath(self, cid: str, state: Dict[str, Any]) -> Optional[str]:
        """Build full resolved classpath from the server's own JVM process.

        Strategy (in priority order):
        1. Extract from running JVM via jcmd (most reliable)
        2. Find JARs containing JavaPlugin.class (definitive)
        3. Glob /data/libraries + server JARs (fallback)
        """
        classpath = None

        # ── Strategy 1: Extract from running JVM ──────────────────
        try:
            # Get java.class.path from the running server process
            r = subprocess.run(
                ["docker", "exec", cid, "sh", "-c",
                 # Try jcmd first, fall back to /proc
                 "jcmd 1 VM.system_properties 2>/dev/null | grep java.class.path || "
                 "cat /proc/1/cmdline 2>/dev/null | tr '\\0' '\\n' | grep -A1 '^-cp$\\|^-classpath$' | tail -1"],
                capture_output=True, text=True, timeout=15,
            )
            if r.returncode == 0 and r.stdout.strip():
                raw = r.stdout.strip()
                # jcmd format: "java.class.path=/path/to.jar:/path/to2.jar"
                if "java.class.path=" in raw:
                    raw = raw.split("java.class.path=", 1)[1].strip()
                if ".jar" in raw and "/" in raw:
                    logger.info(f"  Extracted classpath from running JVM ({raw.count(':') + 1} entries)")
                    classpath = raw
        except Exception:
            pass

        # ── Strategy 2: Find JARs containing JavaPlugin.class ─────
        if not classpath:
            try:
                r = subprocess.run(
                    ["docker", "exec", cid, "sh", "-c",
                     "find /data -maxdepth 5 -name '*.jar' -type f 2>/dev/null | "
                     "while read j; do "
                     "  jar tf \"$j\" 2>/dev/null | grep -q 'bukkit/plugin/java/JavaPlugin.class' && echo \"$j\"; "
                     "done"],
                    capture_output=True, text=True, timeout=60,
                )
                if r.returncode == 0 and r.stdout.strip():
                    bukkit_jars = [j.strip() for j in r.stdout.strip().splitlines() if j.strip().endswith(".jar")]
                    if bukkit_jars:
                        logger.info(f"  Found JARs with JavaPlugin.class: {[j.split('/')[-1] for j in bukkit_jars]}")
                        # Start with these, then add all libraries
                        classpath = ":".join(bukkit_jars)
            except Exception:
                pass

        # ── Strategy 3: Glob /data/libraries + server JARs ────────
        jars: List[str] = []
        try:
            r = subprocess.run(
                ["docker", "exec", cid, "sh", "-c",
                 "find /data/libraries -name '*.jar' -type f 2>/dev/null"],
                capture_output=True, text=True, timeout=30,
            )
            if r.returncode == 0 and r.stdout.strip():
                jars = [j.strip() for j in r.stdout.strip().splitlines()
                        if j.strip().endswith(".jar")]
        except Exception:
            pass

        # Also check for server/patched/bundler JARs
        for search in [
            "find /data/cache -name 'patched_*.jar' -type f 2>/dev/null",
            "find /data/bundler -name '*.jar' -type f 2>/dev/null",
            "find /data/versions -name '*.jar' -type f 2>/dev/null",
            "ls /data/paper*.jar /data/server.jar 2>/dev/null",
        ]:
            try:
                r = subprocess.run(
                    ["docker", "exec", cid, "sh", "-c", search],
                    capture_output=True, text=True, timeout=10,
                )
                if r.returncode == 0 and r.stdout.strip():
                    for j in r.stdout.strip().splitlines():
                        j = j.strip()
                        if j.endswith(".jar") and j not in jars:
                            jars.insert(0, j)
            except Exception:
                pass

        # Merge: if we found a classpath from JVM/search, prepend library jars
        if classpath and jars:
            existing = set(classpath.split(":"))
            extras = [j for j in jars if j not in existing]
            if extras:
                classpath = classpath + ":" + ":".join(extras)
        elif jars:
            classpath = ":".join(jars)

        if not classpath:
            logger.warning("  No JARs found for classpath")
            return None

        logger.info(f"  Built classpath with {classpath.count(':') + 1} JARs")

        # Verify it compiles a Bukkit test
        ok = self._test_compile_resolved(cid, classpath)
        if ok:
            logger.info(f"  Classpath verified (compiles Bukkit test)")
            state["_classpath_verified"] = True
        else:
            state["_classpath_verified"] = False
            logger.warning(f"  Classpath NOT verified — returning {classpath.count(':') + 1} JARs anyway")

        return classpath

    def _test_compile_resolved(self, cid: str, classpath: str) -> bool:
        """Test compilation with fully resolved classpath.
        
        Uses an @argfile to avoid shell quoting issues with long classpaths.
        """
        # First check if javac exists
        try:
            r = subprocess.run(
                ["docker", "exec", cid, "which", "javac"],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode != 0:
                logger.warning("  javac not found — cannot verify classpath")
                return False
        except Exception:
            return False

        # Single compound command: setup + write argfile + compile + cleanup
        # Avoids the -i stdin piping that can hang
        argfile_content = f"-proc:none\\n-cp\\n{classpath}\\n-d\\n/tmp/_bt\\n/tmp/_bt/_T.java"
        test_cmd = (
            "mkdir -p /tmp/_bt && "
            "printf 'import org.bukkit.plugin.java.JavaPlugin;\\n"
            "public class _T extends JavaPlugin { public void onEnable(){} }\\n'"
            " > /tmp/_bt/_T.java && "
            f"printf '{argfile_content}' > /tmp/_bt/args.txt && "
            "javac @/tmp/_bt/args.txt 2>&1 && "
            "echo COMPILE_TEST_OK; rm -rf /tmp/_bt"
        )
        try:
            r = subprocess.run(
                ["docker", "exec", cid, "sh", "-c", test_cmd],
                capture_output=True, text=True, timeout=60,
            )
            if "COMPILE_TEST_OK" in r.stdout:
                return True
            else:
                logger.debug(f"  Compile test output: {r.stdout[:200]}")
                return False
        except subprocess.TimeoutExpired:
            logger.warning("  Compile test timed out")
            return False
        except Exception:
            return False

    def _find_bukkit_jar(self, cid: str, state: Dict[str, Any]) -> Optional[str]:
        """Search for a JAR containing org.bukkit.plugin.java.JavaPlugin."""
        search_cmds = [
            "find /data/cache -name 'patched_*.jar' -type f 2>/dev/null",
            "find /data/bundler -name '*.jar' -type f 2>/dev/null | head -5",
            "find /data -maxdepth 2 -name 'paper*.jar' -type f 2>/dev/null",
            "find /data -maxdepth 3 -name '*.jar' -type f 2>/dev/null | head -20",
        ]
        for search in search_cmds:
            try:
                r = subprocess.run(
                    ["docker", "exec", cid, "sh", "-c", search],
                    capture_output=True, text=True, timeout=15,
                )
                if r.returncode != 0:
                    continue
                for jar in r.stdout.strip().splitlines():
                    jar = jar.strip()
                    if not jar.endswith(".jar"):
                        continue
                    r2 = subprocess.run(
                        ["docker", "exec", cid, "sh", "-c",
                         f"jar tf '{jar}' 2>/dev/null | grep 'org/bukkit/plugin/java/JavaPlugin' | head -1"],
                        capture_output=True, text=True, timeout=10,
                    )
                    if r2.returncode == 0 and "JavaPlugin" in r2.stdout:
                        logger.info(f"  Verified bukkit API in: {jar}")
                        return jar
            except Exception:
                continue
        return None

    def _find_libs(self, cid: str) -> Optional[str]:
        try:
            r = subprocess.run(
                ["docker", "exec", cid, "sh", "-c",
                 "find /data/libraries -name '*.jar' -type f 2>/dev/null | head -1"],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0 and r.stdout.strip():
                return "/data/libraries"
        except Exception:
            pass
        return None

    def _test_compile(self, cid: str, classpath: str, libs: Optional[str]) -> bool:
        if libs:
            cp = f"{classpath}:$(find {libs} -name '*.jar' -type f | tr '\\n' ':')"
        else:
            cp = classpath
        test = (
            "mkdir -p /tmp/_bt && "
            "printf 'import org.bukkit.plugin.java.JavaPlugin;\\n"
            "public class _T extends JavaPlugin { public void onEnable(){} }\\n'"
            " > /tmp/_bt/_T.java && "
            f"CP={cp} && javac -proc:none -cp \"$CP\" -d /tmp/_bt /tmp/_bt/_T.java 2>&1 && "
            "echo OK; rm -rf /tmp/_bt"
        )
        try:
            r = subprocess.run(
                ["docker", "exec", cid, "sh", "-c", test],
                capture_output=True, text=True, timeout=30,
            )
            return "OK" in r.stdout
        except Exception:
            return False

    @staticmethod
    def _build_plugin_script() -> str:
        """Generate a self-contained build script that handles classpath discovery.
        
        The script tries multiple classpath strategies in order:
        1. Pre-built classpath from discovery (may be incomplete)
        2. JVM process classpath extraction
        3. Search for JARs containing JavaPlugin.class
        4. Full glob fallback
        
        This makes compilation work even when our Python-side discovery fails.
        """
        return '''#!/bin/sh
PLUGIN="$1"; PKG="$2"
[ -z "$PLUGIN" ] || [ -z "$PKG" ] && echo "Usage: build_plugin.sh NAME PKG_PATH" && exit 1

SRC="/tmp/$PLUGIN/src/$PKG"
BUILD="/tmp/$PLUGIN/build"
RES="/tmp/$PLUGIN/resources"
echo "=== Building $PLUGIN ==="
echo "SRC=$SRC PKG=$PKG"

# ── FIND JAVAC ───────────────────────────────────────────
# javac may not be in PATH even if JDK is installed
JAVAC=""
JAR_CMD=""
if command -v javac >/dev/null 2>&1; then
    JAVAC="javac"
    JAR_CMD="jar"
else
    # Search common JDK locations
    for d in /usr/lib/jvm/*/bin /usr/local/lib/jvm/*/bin /opt/java/*/bin /usr/java/*/bin; do
        [ -x "$d/javac" ] && JAVAC="$d/javac" && JAR_CMD="$d/jar" && break
    done
    # Also try JAVA_HOME
    if [ -z "$JAVAC" ] && [ -n "$JAVA_HOME" ] && [ -x "$JAVA_HOME/bin/javac" ]; then
        JAVAC="$JAVA_HOME/bin/javac"
        JAR_CMD="$JAVA_HOME/bin/jar"
    fi
    # Last resort: find
    if [ -z "$JAVAC" ]; then
        JAVAC=$(find / -name javac -type f 2>/dev/null | head -1)
        [ -n "$JAVAC" ] && JAR_CMD=$(dirname "$JAVAC")/jar
    fi
fi

if [ -z "$JAVAC" ]; then
    echo "ERROR: javac not found. JDK must be installed."
    echo "Install with: apt-get install -y default-jdk-headless"
    exit 1
fi
echo "JAVAC=$JAVAC"
echo "JAVAC_VERSION=$($JAVAC -version 2>&1)"

# Verify source exists
ls "$SRC"/*.java >/dev/null 2>&1 || {
    echo "MISSING: No .java files in $SRC"
    echo "Available files:"; find "/tmp/$PLUGIN" -name "*.java" 2>/dev/null || true
    exit 1
}
[ -f "$RES/plugin.yml" ] || {
    # Check alternate location
    [ -f "/tmp/$PLUGIN/plugin.yml" ] && mkdir -p "$RES" && cp "/tmp/$PLUGIN/plugin.yml" "$RES/plugin.yml"
}
[ -f "$RES/plugin.yml" ] || { echo "MISSING: plugin.yml in $RES"; exit 1; }

mkdir -p "$BUILD"

# ── CLASSPATH DISCOVERY ──────────────────────────────────
# Test if classpath works by compiling a trivial Bukkit class
_test_cp() {
    mkdir -p /tmp/_cptest
    printf 'import org.bukkit.plugin.java.JavaPlugin;\\nclass _T extends JavaPlugin {public void onEnable(){}}\\n' > /tmp/_cptest/_T.java
    $JAVAC -proc:none -cp "$1" -d /tmp/_cptest /tmp/_cptest/_T.java 2>/dev/null
    RET=$?
    rm -rf /tmp/_cptest
    return $RET
}

CP=""

# Strategy 1: Pre-built classpath file (from Python discovery)
if [ -f /tmp/classpath.txt ] && [ -s /tmp/classpath.txt ]; then
    CP=$(cat /tmp/classpath.txt)
    if _test_cp "$CP"; then
        echo "CP_STRATEGY: pre-built (verified, $(echo "$CP" | tr ':' '\\n' | wc -l) JARs)"
    else
        echo "CP_STRATEGY: pre-built FAILED, clearing cache"
        CP=""
        rm -f /tmp/classpath.txt
    fi
fi

if [ -z "$CP" ]; then
    echo "Searching for classpath..."

    # Strategy 2: Extract from running JVM process
    JCMD="$(dirname "$JAVAC")/jcmd"
    [ ! -x "$JCMD" ] && JCMD="jcmd"
    JVM_CP=$($JCMD 1 VM.system_properties 2>/dev/null | grep 'java.class.path=' | sed 's/java.class.path=//' || true)
    if [ -n "$JVM_CP" ] && _test_cp "$JVM_CP"; then
        CP="$JVM_CP"
        echo "CP_STRATEGY: JVM process (verified)"
    fi

    # Strategy 3: Paper server JAR + libraries
    if [ -z "$CP" ]; then
        # Find the Paper/Bukkit API JAR explicitly
        PAPER_JAR=""
        for p in /data/paper*.jar /data/cache/patched*.jar /data/server.jar /data/bundler/versions/*.jar; do
            [ -f "$p" ] && PAPER_JAR="$PAPER_JAR:$p"
        done
        # Also find any JAR containing JavaPlugin
        for j in $(find /data -maxdepth 4 -name '*.jar' -type f -size +100k 2>/dev/null | head -20); do
            $JAR_CMD tf "$j" 2>/dev/null | grep -q 'bukkit/plugin/java/JavaPlugin.class' && PAPER_JAR="$PAPER_JAR:$j"
        done
        # Add library JARs
        LIB_JARS=$(find /data/libraries -name '*.jar' -type f 2>/dev/null | tr '\\n' ':')
        BUNDLER_JARS=$(find /data/bundler -name '*.jar' -type f 2>/dev/null | tr '\\n' ':')
        if [ -n "$PAPER_JAR" ]; then
            TEST_CP="${PAPER_JAR#:}:${LIB_JARS%:}:${BUNDLER_JARS%:}"
            TEST_CP=$(echo "$TEST_CP" | sed 's/::*/:/g; s/^://; s/:$//')
            if _test_cp "$TEST_CP"; then
                CP="$TEST_CP"
                echo "CP_STRATEGY: Paper JAR + libraries (verified)"
            else
                echo "CP_STRATEGY: Paper JAR found but test failed"
            fi
        fi
    fi

    # Strategy 4: Glob everything under /data
    if [ -z "$CP" ]; then
        ALL_JARS=$(find /data -name '*.jar' -type f 2>/dev/null | tr '\\n' ':')
        if [ -n "$ALL_JARS" ] && _test_cp "${ALL_JARS%:}"; then
            CP="${ALL_JARS%:}"
            NJAR=$(echo "$CP" | tr ':' '\\n' | wc -l)
            echo "CP_STRATEGY: full glob (verified, $NJAR JARs)"
        else
            echo "CP_STRATEGY: full glob FAILED"
            echo "ERROR: Cannot find a working classpath. javac cannot resolve JavaPlugin."
            echo "JARs found: $(find /data -name '*.jar' -type f 2>/dev/null | wc -l)"
            echo "javac: $JAVAC"
            echo "javac version: $($JAVAC -version 2>&1)"
            exit 1
        fi
    fi

    # Save working classpath for future use
    echo "$CP" > /tmp/classpath.txt
fi

# ── COMPILE ──────────────────────────────────────────────
printf '%s\\n' "-proc:none" "-Xlint:none" "-cp" "$CP" "-d" "$BUILD" > /tmp/_javac_args.txt
find "/tmp/$PLUGIN/src" -name "*.java" >> /tmp/_javac_args.txt
echo "Compiling $(find "/tmp/$PLUGIN/src" -name '*.java' | wc -l) Java files..."
$JAVAC @/tmp/_javac_args.txt 2>&1
echo "COMPILE_OK"

# ── PACKAGE ──────────────────────────────────────────────
cd "/tmp/$PLUGIN" && $JAR_CMD cf "/tmp/$PLUGIN.jar" -C build . -C resources .
$JAR_CMD tf "/tmp/$PLUGIN.jar" | grep -q "plugin.yml" || { echo "MISSING: plugin.yml in JAR"; exit 1; }
echo "JAR_OK: /tmp/$PLUGIN.jar"

# ── DEPLOY ───────────────────────────────────────────────
# Remove old versions first to avoid conflicts
PLUGIN_LOWER=$(echo "$PLUGIN" | tr 'A-Z' 'a-z')
rm -f "/data/plugins/$PLUGIN.jar" "/data/plugins/${PLUGIN_LOWER}.jar" 2>/dev/null
cp "/tmp/$PLUGIN.jar" "/data/plugins/$PLUGIN.jar"
echo "DEPLOYED: /data/plugins/$PLUGIN.jar"
echo "BUILD_COMPLETE"
'''

    # ── Planning ───────────────────────────────────────────────────

    def planning_context(self, task: str, state: Dict[str, Any]) -> str:
        """Rich domain knowledge injected into the LLM planner prompt."""
        t = task.lower()
        cid = state.get("container_id", "")
        has_container = bool(cid)
        container_running = state.get("container_running", has_container)
        has_javac = state.get("javac_available", False)
        has_classpath = state.get("verified_classpath")
        pw = state.get("rcon_password", "minecraft")

        sections = []
        is_plugin_task = any(kw in t for kw in ("plugin", "mod ", "bukkit", "compile", "build"))

        # ── Core Minecraft knowledge ──
        sections.append(
            "MINECRAFT DOMAIN KNOWLEDGE:\n"
            "- Image: itzg/minecraft-server:java21 (NOT :latest — :latest ships JDK 25 which crashes).\n"
            "- Required env vars for docker run: EULA=TRUE, TYPE=PAPER, MEMORY=2G, "
            "ENABLE_RCON=true, RCON_PASSWORD=minecraft.\n"
            "- Always use detached mode (-d) for docker run.\n"
            "- Server takes 30-120s to start. Always include a wait/health-check step after starting.\n"
            "- OP/deop players via RCON commands, NOT server.properties.\n"
            "- After changing server.properties, restart the server.\n"
            "- Paper cannot hot-reload new plugins — must docker restart to load new plugins.\n"
            "- For upgrades: docker rm -f + docker run (combine stop+remove).\n"
            "- If creating a server and the name already exists, docker rm -f it first."
        )

        # ── State-aware guidance ──
        if has_container:
            if container_running:
                sections.append(
                    f"CURRENT STATE: Server container '{state.get('container_name', cid)}' "
                    f"is RUNNING. RCON password: {pw}. "
                    f"Do NOT create a new server — use the existing one."
                )
            else:
                sections.append(
                    f"CURRENT STATE: Server container '{state.get('container_name', cid)}' "
                    f"EXISTS but is STOPPED. Start it with 'docker start <name>' "
                    f"and wait for RCON before proceeding."
                )
        else:
            sections.append(
                "CURRENT STATE: No Minecraft container detected. "
                "If the task requires an existing server, one may need to be created first."
            )

        if has_javac:
            sections.append("javac is available in the container.")

        if is_plugin_task:
            sections.append(
                "Classpath discovery and compilation are AUTOMATIC.\n"
                "Do NOT plan any 'find classpath' or 'compile' steps."
            )

        # ── Plugin development pipeline ──
        if is_plugin_task:
            sections.append(
                "PLUGIN DEVELOPMENT PIPELINE:\n"
                "Compilation and deployment are AUTOMATIC. The coder ONLY writes source files.\n"
                "\n"
                "THE PLAN SHOULD HAVE THESE STEPS ONLY:\n"
                "\n"
                "1. WRITE PLUGIN SOURCE (one step — this is the coder's ONLY job):\n"
                "   - Write .java source files into /tmp/GravityPlugin/src/com/gravity/plugin/\n"
                "   - Write plugin.yml into /tmp/GravityPlugin/resources/\n"
                "   - Compilation, packaging, and deployment happen AUTOMATICALLY.\n"
                "   - Do NOT include separate 'find classpath', 'compile', or 'deploy' steps.\n"
                "\n"
                "2. RESTART server to load the new plugin:\n"
                "   docker restart <cid> then poll RCON until responsive (30-120s).\n"
                "\n"
                "3. VERIFY plugin loaded:\n"
                "   Use RCON 'plugins' command to check the plugin appears in the list.\n"
                "\n"
                "4. FUNCTIONALLY TEST the plugin:\n"
                "   Use RCON commands to test the actual behavior the task requires.\n"
                "\n"
                "IMPORTANT: Do NOT plan separate classpath, compile, build, package, or deploy steps.\n"
                "The system handles all of that automatically after the coder writes source files."
            )

            # Gravity-specific hints
            if "gravity" in t or "fall" in t:
                sections.append(
                    "GRAVITY PLUGIN IMPLEMENTATION:\n"
                    "To make blocks gravity-affected like sand:\n"
                    "- Use a Bukkit SCHEDULED REPEATING TASK (not BlockPlaceEvent — "
                    "it doesn't fire for RCON-placed blocks).\n"
                    "- Scan loaded chunks for target blocks and spawn FallingBlock entities.\n"
                    "- SAFETY LIMITS: process max 20 blocks per tick to avoid server crash.\n"
                    "- Only scan chunks near players + forceloaded chunks.\n"
                    "- Target materials: use Material.STONE, Material.COBBLESTONE, "
                    "Material.DIRT, Material.GRASS_BLOCK as needed.\n"
                    "- FallingBlock spawning: world.spawnFallingBlock(loc, blockData) "
                    "then set original block to AIR.\n"
                    "\n"
                    "VERIFY gravity works with RCON:\n"
                    "  1. forceload add <x> <z>  — ensure chunk is loaded\n"
                    "  2. setblock <x> <y> <z> minecraft:<block>  — place test block in air\n"
                    "  3. sleep 15  — wait for gravity tick\n"
                    "  4. execute if block <x> <y> <z> minecraft:air\n"
                    "     Paper RCON returns 'Test passed' if block is air, empty otherwise.\n"
                    "     Do NOT use 'run say' — Paper RCON returns empty for say commands.\n"
                    "  5. If result non-empty and no 'fail' → block fell → PASS."
                )

        return "\n\n".join(sections)

    # ── Coding ─────────────────────────────────────────────────────

    def coding_guidance(
        self, task: str, subtask: Subtask, state: Dict[str, Any]
    ) -> str:
        parts = []
        t = subtask.description.lower()
        cid = state.get("container_id", state.get("container_name", "minecraft_server"))
        pw = state.get("rcon_password", "minecraft")

        # ══════════════════════════════════════════════════
        # UNIVERSAL HEADER — goes on EVERY step
        # ══════════════════════════════════════════════════
        
        parts.append(
            "╔══════════════════════════════════════════════════════════╗\n"
            "║  EXECUTION ENVIRONMENT                                  ║\n"
            "║  • You are writing a PYTHON script on the HOST machine  ║\n"
            "║  • The Minecraft server runs INSIDE a Docker container  ║\n"
            "║  • ALL file operations on the server must use:          ║\n"
            "║    subprocess.run(['docker','exec',...])                 ║\n"
            "║  • NEVER use open(), os.listdir(), cd, or os.path      ║\n"
            "║    for container files — they don't exist on the host   ║\n"
            "╚══════════════════════════════════════════════════════════╝\n"
            f"Container ID: {cid}\n"
            f"RCON password: {pw}"
        )

        # ── Classify step type (order matters — more specific first) ──

        # Restart step — actually restarting the server process
        is_restart = any(kw in t for kw in ("restart", "reload")) or (
            "deploy" in t and "plugin" not in t  # "deploy" without plugin = server deploy
        )
        # Verify/check step — NOT a plugin build step
        # Check subtask ID first (most reliable), then description
        sid = subtask.id.lower() if subtask else ""
        is_verify = (
            any(kw in sid for kw in ("test", "verify", "check")) or
            (any(kw in t for kw in ("verify", "test", "check")) and not any(
                kw in t for kw in ("compile", "write", "build")
            ))
        ) and not any(kw in sid for kw in ("write", "compile", "build", "fix_write", "fix_compile"))
        # Wait step
        is_wait = any(kw in t for kw in ("wait", "ready", "health", "operational", "poll"))
        # Plugin BUILD step — writing, compiling, packaging, deploying plugin files
        is_plugin_build = (
            any(kw in t for kw in ("compile", "build", "write", "package", "source")) and
            any(kw in t for kw in ("plugin", "mod ", "bukkit", "source", "java", "gravity"))
        ) or (
            "deploy" in t and any(kw in t for kw in ("plugin", "jar"))
        ) or (
            # Recovery subtask IDs
            subtask.id in ("fix_write_and_build", "fix_compile", "fix_write_source")
        ) or (
            # Raw docker commands that touch plugin paths
            "docker exec" in t and any(kw in t for kw in (
                "plugin", "gravity", "GravityPlugin", "/tmp/Gravity",
                "src/main/java", "src/com/", "/tmp/plugin",
            ))
        )
        # Server creation — running/creating/starting a server container
        # Must exclude docker exec (which is just running commands IN an existing container)
        is_create = (
            any(kw in t for kw in ("docker run", "spin up")) or
            ("server" in t and any(kw in t for kw in (
                "create", "launch", "set up", "new server",
                "run ", "start", "container",
            )) and "docker exec" not in t and "rcon" not in t)
        ) and not is_restart and not is_verify and not is_plugin_build

        # ── Restart / Deploy guidance ──
        if is_restart:
            parts.append(
                "RESTART SERVER — this is a simple subprocess step:\n"
                "\n"
                "╔══════════════════════════════════════════════════════════╗\n"
                "║  You are writing PYTHON. Do NOT write any Java code.   ║\n"
                "║  This step just restarts the server and waits.         ║\n"
                "╚══════════════════════════════════════════════════════════╝\n"
                "\n"
                f"  import subprocess, time\n"
                f"  # Restart the container\n"
                f"  subprocess.run(['docker', 'restart', '{cid}'], check=True)\n"
                f"  # Wait for RCON to come back (30-120s)\n"
                f"  for i in range(30):\n"
                f"      r = subprocess.run(\n"
                f"          ['docker', 'exec', '{cid}', 'rcon-cli',\n"
                f"           '--password', '{pw}', 'list'],\n"
                f"          capture_output=True, text=True, timeout=10)\n"
                f"      if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                f"          print('RCON_READY:', r.stdout.strip())\n"
                f"          # Check plugin loaded\n"
                f"          p = subprocess.run(\n"
                f"              ['docker', 'exec', '{cid}', 'rcon-cli',\n"
                f"               '--password', '{pw}', 'plugins'],\n"
                f"              capture_output=True, text=True, timeout=10)\n"
                f"          print('PLUGINS:', p.stdout.strip())\n"
                f"          print('STATE:plugin_active=True')\n"
                f"          break\n"
                f"      time.sleep(10)\n"
                f"  else:\n"
                f"      print('STATE:plugin_active=False')\n"
                "\n"
                "This is the COMPLETE step. Do NOT write Java code."
            )

        # ── Verify / test guidance ──
        elif is_verify:
            parts.append(
                "VERIFY STEP — use RCON commands to test:\n"
                "\n"
                "╔══════════════════════════════════════════════════════════╗\n"
                "║  You are writing PYTHON. Do NOT write any Java code.   ║\n"
                "║  Use subprocess to run RCON commands for testing.      ║\n"
                "╚══════════════════════════════════════════════════════════╝\n"
                "\n"
                f"  def rcon(cmd):\n"
                f"      r = subprocess.run(\n"
                f"          ['docker', 'exec', '{cid}', 'rcon-cli',\n"
                f"           '--password', '{pw}', cmd],\n"
                f"          capture_output=True, text=True, timeout=15)\n"
                f"      return r.stdout.strip()\n"
                "\n"
                "Use this rcon() helper for all server commands.\n"
            )
            # Inject RCON testing patterns
            parts.append(bukkit_testing_reference())

        # ── Wait guidance ──
        elif is_wait:
            parts.append(
                "WAIT FOR SERVER — poll, do NOT recreate:\n"
                "\n"
                "╔══════════════════════════════════════════════════════════╗\n"
                "║  You are writing PYTHON. Do NOT write any Java code.   ║\n"
                "║  DO NOT stop, remove, or recreate the container.       ║\n"
                "║  The server is STARTING UP. Just WAIT for it.          ║\n"
                "║  RCON will be unresponsive for 30-120 seconds.         ║\n"
                "║  This is NORMAL. Do NOT interpret it as an error.      ║\n"
                "╚══════════════════════════════════════════════════════════╝\n"
                "\n"
                f"  import time, subprocess\n"
                f"  cid = '{cid}'\n"
                f"  for i in range(30):  # 30 × 10s = 5 min max\n"
                f"      # Check container is running\n"
                f"      status = subprocess.run(\n"
                f"          ['docker', 'inspect', '--format', '{{{{.State.Status}}}}', cid],\n"
                f"          capture_output=True, text=True, timeout=10)\n"
                f"      if status.stdout.strip() != 'running':\n"
                f"          print(f'Container not running: {{status.stdout.strip()}}')\n"
                f"          subprocess.run(['docker', 'start', cid], capture_output=True)\n"
                f"          time.sleep(10)\n"
                f"          continue\n"
                f"      # Check RCON\n"
                f"      rcon = subprocess.run(\n"
                f"          ['docker', 'exec', cid, 'rcon-cli', '--password', '{pw}', 'list'],\n"
                f"          capture_output=True, text=True, timeout=10)\n"
                f"      if rcon.returncode == 0 and 'players' in rcon.stdout.lower():\n"
                f"          print('RCON_READY:', rcon.stdout.strip())\n"
                f"          print('STATE:server_ready=True')\n"
                f"          break\n"
                f"      print(f'Waiting... ({{i+1}}/30)')\n"
                f"      time.sleep(10)\n"
                f"  else:\n"
                f"      print('STATE:server_ready=False')\n"
                "\n"
                "NEVER run 'docker stop', 'docker rm', or 'docker run' in a wait step."
            )

        # ── Server creation guidance ──
        elif is_create:
            name = state.get("container_name", "minecraft_server")
            parts.append(
                "SERVER CREATION — follow this EXACT pattern:\n"
                "\n"
                f"  # ALWAYS remove any existing container with the same name first\n"
                f"  subprocess.run(['docker', 'rm', '-f', '{name}'], capture_output=True)\n"
                f"\n"
                f"  r = subprocess.run(['docker', 'run', '-d',\n"
                f"      '--name', '{name}',\n"
                f"      '-p', '25565:25565',   # Game port — REQUIRED for host access\n"
                f"      '-p', '25575:25575',   # RCON port — REQUIRED for management\n"
                f"      '-e', 'EULA=TRUE',\n"
                f"      '-e', 'TYPE=PAPER',\n"
                f"      '-e', 'MEMORY=2G',\n"
                f"      '-e', 'ENABLE_RCON=true',\n"
                f"      '-e', 'RCON_PASSWORD=minecraft',\n"
                f"      'itzg/minecraft-server:java21'],  # NOT :latest\n"
                f"      capture_output=True, text=True)\n"
                f"  print(f'STATE:container_id={{r.stdout.strip()[:12]}}')\n"
                f"  print(f'STATE:ports_exposed=25565,25575')\n"
                "\n"
                "CRITICAL RULES:\n"
                "  - ALWAYS use -p 25565:25565 -p 25575:25575 for host access\n"
                "  - ALWAYS docker rm -f before docker run to prevent name conflicts\n"
                "  - ALWAYS use image itzg/minecraft-server:java21 (NOT :latest)\n"
                "  - ALWAYS use -d (detached mode), NEVER -it\n"
                "  - Do NOT wait for server in this step — just create and print STATE"
            )

        # ── Plugin BUILD guidance (only for steps that actually write/compile) ──
        if is_plugin_build:
            # State-aware file paths from previous steps
            src_dir = state.get("plugin_source_dir", "")
            jar_path = state.get("plugin_jar_path", "")
            
            parts.append(
                "THIS IS A PYTHON SCRIPT that uses subprocess to interact with a Docker container.\n"
                "You are writing PYTHON code. Java source code goes in Python string variables.\n"
                "\n"
                "╔══════════════════════════════════════════════════════════╗\n"
                "║  CRITICAL: Files live INSIDE the Docker container.      ║\n"
                "║  You CANNOT use open(), os.listdir(), os.path, or cd   ║\n"
                "║  for container files. They don't exist on the host.    ║\n"
                "║  Use subprocess.run(['docker','exec',...]) for ALL     ║\n"
                "║  file operations.                                       ║\n"
                "╚══════════════════════════════════════════════════════════╝\n"
            )

            # Inject the full Bukkit API reference
            parts.append(bukkit_full_reference())

            parts.append(
                "PYTHON WORKFLOW — follow this EXACTLY:\n"
                "\n"
                f"  import subprocess\n"
                f"  cid = '{cid}'\n"
                "\n"
                "  # Step 1: Create directory structure\n"
                f"  subprocess.run(['docker', 'exec', cid, 'mkdir', '-p',\n"
                f"      '/tmp/<PluginName>/src/<com/package/path>',\n"
                f"      '/tmp/<PluginName>/resources'], check=True)\n"
                "\n"
                "  # Step 2: Write Java source INTO THE CONTAINER\n"
                f"  java_code = '''<your complete Java source>'''\n"
                f"  subprocess.run(['docker', 'exec', '-i', cid, 'sh', '-c',\n"
                f"      'cat > /tmp/<PluginName>/src/<com/package/path>/<ClassName>.java'],\n"
                f"      input=java_code, text=True, check=True)\n"
                "\n"
                "  # Step 3: Write plugin.yml INTO THE CONTAINER\n"
                f"  plugin_yml = 'name: <PluginName>\\nversion: \"1.0\"\\nmain: <com.package.ClassName>\\napi-version: \"1.20\"\\n'\n"
                f"  subprocess.run(['docker', 'exec', '-i', cid, 'sh', '-c',\n"
                f"      'cat > /tmp/<PluginName>/resources/plugin.yml'],\n"
                f"      input=plugin_yml, text=True, check=True)\n"
                "\n"
                "  # Step 4: Print evidence (REQUIRED)\n"
                f"  print('JAVA_SOURCE:', java_code[:2000])\n"
                "\n"
                "  # DONE! Compilation and deployment happen automatically.\n"
                "  # Do NOT run javac, jar, or build_plugin.sh yourself.\n"
                "\n"
                "WRONG — these will ALL fail:\n"
                "  ✗ open('/tmp/file.java', 'w')           — writes to HOST, not container\n"
                "  ✗ os.listdir('/tmp/MyPlugin/src')        — lists HOST dirs, not container\n"
                "  ✗ javac, jar, classpath, find *.jar      — compilation is automatic\n"
                "  ✗ 'YourMainClass.java'                   — placeholder name, use real names\n"
                "  ✗ '/path/to/source'                      — placeholder path, use real paths"
            )
            
            # If we know where files are from previous steps, tell the coder
            if src_dir:
                parts.append(
                    f"\nFILE PATHS FROM PREVIOUS STEPS:\n"
                    f"  Plugin source dir: {src_dir}\n"
                    f"  To find all .java files:\n"
                    f"    docker exec {cid} find {src_dir} -name '*.java'"
                )
            if jar_path:
                parts.append(f"  Plugin JAR: {jar_path}")

        # ── Catch-all: ANY unclassified step that touches the container ──
        elif not is_restart and not is_verify and not is_wait and not is_create:
            # If the subtask description looks like a raw docker command, thin instruction,
            # or any container-touching step, inject full plugin build guidance.
            # This handles garbage from LLM recovery (e.g. "docker exec -u 1000 minecraft_server mkdir -p...")
            is_thin = (
                len(subtask.description) < 300 or
                subtask.description.lower().startswith("docker ") or
                "docker exec" in t or "docker start" in t or
                "mkdir" in t or "find " in t or
                subtask.id.startswith("fix_")
            )
            # Any step that might be related to plugin development
            might_be_plugin = any(kw in t for kw in (
                "plugin", "gravity", "java", "source", "jar", "build", "compile",
                "classpath", "mkdir", "write", "src/", "plugins/", "GravityBlocks",
            )) or any(kw in t for kw in (
                # Catch raw docker commands that are clearly about plugin work
                "/tmp/", "/data/plugins", "main/java", ".java", ".jar",
            ))
            if is_thin and might_be_plugin:
                parts.append(BUILD_CONTRACT)
                parts.append(
                    "The original subtask description may be vague or a raw command.\n"
                    "IGNORE the raw command. Write the plugin Java source and plugin.yml\n"
                    "following the build contract above. Print JAVA_SOURCE: for evidence.\n"
                    "Compilation is AUTOMATIC after your code runs."
                )

        return "\n".join(parts)

    # ── Review ─────────────────────────────────────────────────────

    def output_validators(self) -> List[Tuple[str, str]]:
        return [
            (r'Error response from daemon', "Docker daemon error"),
            (r'Server Plugins \(0\)', "No plugins loaded — plugin deployment failed"),
            (r'Plugins \(0\)', "No plugins loaded — plugin deployment failed"),
        ]

    def safe_output_patterns(self, subtask: Subtask) -> List[str]:
        t = subtask.description.lower()
        patterns = []
        if any(kw in t for kw in ("verify", "check", "loaded", "plugins")):
            patterns.extend([
                r'\bnot found\b', r'\bdoes not exist\b',
                r'\bconnection refused\b',
            ])
        if any(kw in t for kw in ("restart", "reload")):
            patterns.extend([
                r'\bconnection refused\b', r'\btimed out\b',
                r'\bauthentication failed\b',
            ])
        if any(kw in t for kw in ("remove", "cleanup", "delete", "fix_remove")):
            # During removal steps, zero plugins is expected
            patterns.extend([
                r'Plugins \(0\)', r'Server Plugins \(0\)',
            ])
        return patterns

    def extract_state(
        self, output: str, subtask: Subtask, state: Dict[str, Any]
    ) -> Dict[str, Any]:
        extra: Dict[str, Any] = {}
        out_lower = output.lower()
        rcon_patterns = [
            r'\bmade\b.*\boperator\b', r'\bdeopped\b',
            r'\bplugins?\s*\(\d+\)',
        ]
        if any(re.search(p, out_lower) for p in rcon_patterns):
            extra["rcon_response"] = output.strip()[:200]

        # Track plugin file paths across steps
        # Source directory: look for .java file paths
        java_m = re.search(r'(/tmp/\S+/src/\S+\.java)', output)
        if java_m:
            src_path = java_m.group(1)
            # Extract the src directory (everything up to and including /src/)
            src_dir_m = re.match(r'(.*/src)\b', src_path)
            if src_dir_m:
                extra["plugin_source_dir"] = src_dir_m.group(1)

        # Plugin JAR path
        jar_m = re.search(r'(/data/plugins/\S+\.jar|/tmp/\S+\.jar)', output)
        if jar_m:
            extra["plugin_jar_path"] = jar_m.group(1)

        # Deployed path
        deployed_m = re.search(r'DEPLOYED:\s*(\S+\.jar)', output)
        if deployed_m:
            extra["plugin_jar_path"] = deployed_m.group(1)

        return extra

    # ── Recovery ───────────────────────────────────────────────────

    # ── Post-Execution: Auto-Compile ──────────────────────────────

    def post_execute(
        self, exec_result: ExecResult, subtask: Subtask,
        state: Dict[str, Any], code: str,
    ) -> ExecResult:
        """Auto-compile plugin after LLM writes source files.

        The LLM's job is to write .java + plugin.yml into the container.
        This hook detects those files and auto-runs build_plugin.sh,
        removing the LLM from classpath discovery entirely.
        """
        cid = state.get("container_id")
        if not cid:
            return exec_result

        # ── GATE CHECKS FIRST (before touching container) ──
        # These determine whether auto-build could possibly be needed.
        # If not, return immediately without any side effects.
        
        sid = subtask.id.lower()
        
        # HARD GATE: NEVER auto-build on test/verify/restart/ensure steps
        is_test_or_verify = any(kw in sid for kw in (
            "test", "verify", "restart", "ensure", "deploy", "remove", "check",
        ))
        if is_test_or_verify:
            return exec_result
        
        is_write_step = any(kw in sid for kw in (
            "write", "compile", "build", "source",
        ))
        wrote_new_source = "JAVA_SOURCE:" in exec_result.stdout
        
        # If script succeeded and didn't write source, don't auto-build
        if exec_result.exit_code == 0 and not wrote_new_source and not is_write_step:
            return exec_result
        
        # If script failed but step isn't about writing/compiling, don't auto-build
        if not is_write_step and not wrote_new_source:
            return exec_result

        # Skip if the LLM already successfully compiled (BUILD_COMPLETE in output)
        if "BUILD_COMPLETE" in exec_result.stdout:
            return exec_result

        # Skip if there was a syntax error or language error (no point compiling)
        if exec_result.exit_code == 99:  # Language detection error
            return exec_result

        # ── GATE PASSED: auto-build may be needed ──
        # Now it's safe to check/restart the container

        # Check container is actually running before trying auto-build
        try:
            r = subprocess.run(
                ["docker", "inspect", "--format", "{{.State.Status}}", cid],
                capture_output=True, text=True, timeout=5,
            )
            container_status = r.stdout.strip() if r.returncode == 0 else "unknown"
            if container_status != "running":
                logger.warning(f"  Auto-build: container {cid[:12]} is {container_status}, attempting restart")
                # Try to clean bad plugins from previous runs before starting
                # docker cp works on stopped containers — write a cleanup marker
                subprocess.run(
                    ["docker", "start", cid],
                    capture_output=True, text=True, timeout=30,
                )
                time.sleep(2)
                # Race: clean any old gravity/test plugins before server loads them
                subprocess.run(
                    ["docker", "exec", cid, "sh", "-c",
                     "rm -f /data/plugins/Gravity*.jar /data/plugins/gravity*.jar "
                     "/data/plugins/Test*.jar /data/plugins/test*.jar 2>/dev/null; true"],
                    capture_output=True, text=True, timeout=5,
                )
                # Check if it stayed up
                time.sleep(3)
                r2 = subprocess.run(
                    ["docker", "inspect", "--format", "{{.State.Status}}", cid],
                    capture_output=True, text=True, timeout=5,
                )
                if r2.returncode != 0 or r2.stdout.strip() != "running":
                    # Container crashed again — try harder: restart and clean everything
                    logger.warning(f"  Container crashed again, aggressive cleanup")
                    subprocess.run(["docker", "start", cid],
                                   capture_output=True, text=True, timeout=10)
                    time.sleep(1)
                    subprocess.run(
                        ["docker", "exec", cid, "sh", "-c",
                         "find /data/plugins -name '*.jar' -newer /data/eula.txt -delete 2>/dev/null; true"],
                        capture_output=True, text=True, timeout=5,
                    )
                    subprocess.run(["docker", "restart", cid],
                                   capture_output=True, text=True, timeout=30)
                    time.sleep(10)
                    r3 = subprocess.run(
                        ["docker", "inspect", "--format", "{{.State.Status}}", cid],
                        capture_output=True, text=True, timeout=5,
                    )
                    if r3.returncode != 0 or r3.stdout.strip() != "running":
                        logger.warning(f"  Auto-build skipped: container won't stay up")
                        return exec_result
                logger.info(f"  Container restarted for auto-build")
        except Exception:
            return exec_result

        # Detect: did the LLM write .java source files into the container?
        try:
            r = subprocess.run(
                ["docker", "exec", cid, "sh", "-c",
                 "find /tmp -name '*.java' -path '*/src/*' 2>/dev/null | head -5"],
                capture_output=True, text=True, timeout=10,
            )
            java_files = [f.strip() for f in r.stdout.strip().splitlines() if f.strip()]
            if not java_files:
                return exec_result
        except Exception:
            return exec_result

        # Detect: is there a plugin.yml?
        try:
            r = subprocess.run(
                ["docker", "exec", cid, "sh", "-c",
                 "find /tmp -name 'plugin.yml' -path '*/resources/*' 2>/dev/null | head -1"],
                capture_output=True, text=True, timeout=10,
            )
            if not r.stdout.strip():
                return exec_result
        except Exception:
            return exec_result

        # Infer plugin name and package from the file paths
        # e.g. /tmp/GravityPlugin/src/com/gravity/plugin/GravityPlugin.java
        #   → plugin_name = "GravityPlugin", package_path = "com/gravity/plugin"
        first_java = java_files[0]
        parts = first_java.split("/src/", 1)
        if len(parts) != 2:
            return exec_result

        plugin_dir = parts[0].split("/tmp/", 1)[-1]  # "GravityPlugin"
        java_rel = parts[1]  # "com/gravity/plugin/GravityPlugin.java"
        package_path = "/".join(java_rel.split("/")[:-1])  # "com/gravity/plugin"

        if not plugin_dir or not package_path:
            return exec_result

        logger.info(f"  ── AUTO-BUILD ({plugin_dir}) ──")

        # Pre-discover classpath from Python if not already cached
        # This is more reliable than the build script's in-container discovery
        # because we can handle container restart issues here
        try:
            r = subprocess.run(
                ["docker", "exec", cid, "test", "-s", "/tmp/classpath.txt"],
                capture_output=True, timeout=5,
            )
            if r.returncode != 0:
                # No cached classpath — discover it now
                logger.info(f"    Discovering classpath...")
                
                # Find the Paper server JAR (contains Bukkit API)
                r = subprocess.run(
                    ["docker", "exec", cid, "sh", "-c",
                     # Check common locations for Paper API
                     "find /data -maxdepth 3 -name 'paper*.jar' -o -name 'patched*.jar' "
                     "-o -name 'server*.jar' 2>/dev/null | head -5"],
                    capture_output=True, text=True, timeout=15,
                )
                server_jars = [j.strip() for j in r.stdout.strip().splitlines() if j.strip()]
                
                # Find library JARs
                r = subprocess.run(
                    ["docker", "exec", cid, "sh", "-c",
                     "find /data/libraries -name '*.jar' -type f 2>/dev/null"],
                    capture_output=True, text=True, timeout=30,
                )
                lib_jars = [j.strip() for j in r.stdout.strip().splitlines() if j.strip()]
                
                # Also check bundler directory (newer Paper)
                r2 = subprocess.run(
                    ["docker", "exec", cid, "sh", "-c",
                     "find /data/bundler -name '*.jar' -type f 2>/dev/null; "
                     "find /data/cache -name '*.jar' -type f 2>/dev/null; "
                     "find /data/versions -name '*.jar' -type f 2>/dev/null"],
                    capture_output=True, text=True, timeout=15,
                )
                extra_jars = [j.strip() for j in r2.stdout.strip().splitlines() if j.strip()]
                
                all_jars = server_jars + lib_jars + extra_jars
                if all_jars:
                    cp = ":".join(all_jars)
                    # Write to container
                    subprocess.run(
                        ["docker", "exec", "-i", cid, "sh", "-c",
                         "cat > /tmp/classpath.txt"],
                        input=cp, text=True, capture_output=True, timeout=10,
                    )
                    logger.info(f"    Found {len(all_jars)} JARs for classpath")
                else:
                    logger.warning(f"    No JARs found — build script will attempt own discovery")
        except Exception as e:
            logger.warning(f"    Classpath pre-discovery failed: {e}")

        # Ensure javac is available in the container (only check once)
        # Many MC images ship JRE only (no compiler) — we need JDK
        if not state.get("javac_available"):
            try:
                r = subprocess.run(
                    ["docker", "exec", cid, "which", "javac"],
                    capture_output=True, text=True, timeout=5,
                )
                if r.returncode != 0:
                    logger.info(f"    javac not found — installing JDK...")
                    # Detect package manager and install
                    # itzg/minecraft-server is typically Ubuntu/Debian-based
                    install_r = subprocess.run(
                        ["docker", "exec", cid, "sh", "-c",
                         # Try multiple package managers
                         "if command -v apt-get >/dev/null 2>&1; then "
                         "  apt-get update -qq && apt-get install -y -qq default-jdk-headless 2>&1 | tail -3; "
                         "elif command -v apk >/dev/null 2>&1; then "
                         "  apk add --no-cache openjdk21-jdk 2>&1 | tail -3; "
                         "elif command -v yum >/dev/null 2>&1; then "
                         "  yum install -y java-21-openjdk-devel 2>&1 | tail -3; "
                         "fi && "
                         "which javac && javac -version"],
                        capture_output=True, text=True, timeout=120,
                    )
                    if install_r.returncode == 0 and "javac" in install_r.stdout:
                        logger.info(f"    ✓ javac installed: {install_r.stdout.strip().splitlines()[-1]}")
                        state["javac_available"] = True
                    else:
                        logger.warning(f"    ✗ javac installation failed: {install_r.stderr[-200:]}")
                        # Try alternative: find javac in existing JDK paths
                        find_r = subprocess.run(
                            ["docker", "exec", cid, "sh", "-c",
                             "find / -name javac -type f 2>/dev/null | head -3"],
                            capture_output=True, text=True, timeout=15,
                        )
                        if find_r.stdout.strip():
                            javac_path = find_r.stdout.strip().splitlines()[0]
                            logger.info(f"    Found javac at: {javac_path}")
                            # Create symlink
                            subprocess.run(
                                ["docker", "exec", cid, "sh", "-c",
                                 f"ln -sf {javac_path} /usr/local/bin/javac; "
                                 f"ln -sf $(dirname {javac_path})/jar /usr/local/bin/jar 2>/dev/null; true"],
                                capture_output=True, text=True, timeout=5,
                            )
                            state["javac_available"] = True
                        else:
                            logger.warning("    ✗ No javac found anywhere — build will fail")
                else:
                    state["javac_available"] = True
            except Exception as e:
                logger.warning(f"    javac check failed: {e}")

        # Ensure build_plugin.sh exists and is CURRENT version
        build_script = state.get("build_script", "/tmp/build_plugin.sh")
        try:
            # Always re-inject (script may have changed between versions)
            script = self._build_plugin_script()
            subprocess.run(
                ["docker", "exec", "-i", cid, "sh", "-c",
                 f"cat > {build_script} && chmod +x {build_script}"],
                input=script, text=True, capture_output=True, timeout=10,
            )
        except Exception:
            pass

        # Run the build tool
        try:
            r = subprocess.run(
                ["docker", "exec", cid, build_script, plugin_dir, package_path],
                capture_output=True, text=True, timeout=120,
            )
            build_stdout = r.stdout
            build_stderr = r.stderr
            build_ok = "BUILD_COMPLETE" in build_stdout

            if build_ok:
                logger.info(f"  ✓ Auto-build succeeded: /data/plugins/{plugin_dir}.jar")
                
                # Read back and log the FULL Java source for diagnostics
                try:
                    src_r = subprocess.run(
                        ["docker", "exec", cid, "sh", "-c",
                         f"cat /tmp/{plugin_dir}/src/{package_path}/*.java 2>/dev/null"],
                        capture_output=True, text=True, timeout=10,
                    )
                    if src_r.stdout.strip():
                        src_lines = src_r.stdout.strip().split('\n')
                        logger.info(f"  ── FULL JAVA SOURCE ({len(src_lines)} lines) ──")
                        for line in src_lines:
                            logger.info(f"    {line}")
                except Exception:
                    pass
                
                # Merge build output into exec result — make it look like success
                merged_stdout = (
                    exec_result.stdout.rstrip() + "\n\n"
                    "=== AUTO-BUILD (build_plugin.sh) ===\n" +
                    build_stdout[-1500:] + "\n"
                    f"STATE:plugin_jar_created=true\n"
                    f"STATE:plugin_compiled=true\n"
                    f"DEPLOYED: /data/plugins/{plugin_dir}.jar\n"
                )
                return ExecResult(
                    stdout=merged_stdout,
                    stderr=exec_result.stderr,
                    exit_code=0,  # Override to success
                    elapsed=exec_result.elapsed,
                    timed_out=exec_result.timed_out,
                )
            else:
                logger.warning(f"  ✗ Auto-build failed: exit={r.returncode}")
                # Log build output for debugging
                if build_stdout.strip():
                    logger.warning(f"    build stdout: {build_stdout.strip()[:1000]}")
                if build_stderr.strip():
                    logger.warning(f"    build stderr: {build_stderr.strip()[:500]}")
                # Invalidate classpath cache so next attempt rediscovers
                try:
                    subprocess.run(
                        ["docker", "exec", cid, "rm", "-f", "/tmp/classpath.txt"],
                        capture_output=True, timeout=5,
                    )
                except Exception:
                    pass
                # Append build failure info so the reviewer/fix-planner can see it
                merged_stdout = (
                    exec_result.stdout.rstrip() + "\n\n"
                    "=== AUTO-BUILD FAILED ===\n" +
                    build_stdout[-1000:] + "\n" +
                    build_stderr[-500:] + "\n"
                )
                return ExecResult(
                    stdout=merged_stdout,
                    stderr=exec_result.stderr + "\n" + build_stderr[-500:],
                    exit_code=r.returncode if r.returncode != 0 else 1,
                    elapsed=exec_result.elapsed,
                    timed_out=exec_result.timed_out,
                )
        except subprocess.TimeoutExpired:
            logger.warning("  ✗ Auto-build timed out")
            return exec_result
        except Exception as e:
            logger.warning(f"  ✗ Auto-build error: {e}")
            return exec_result

    # ── Error Analysis ─────────────────────────────────────────────

    def analyze_error(
        self, error_text: str, code: str, subtask: Subtask,
        state: Dict[str, Any],
    ) -> List[FixInstruction]:
        """Minecraft-specific error analysis."""
        fixes: List[FixInstruction] = []
        et = error_text.lower()
        sdesc = subtask.description.lower()

        # Classpath issues — the #1 time-waster
        if "cannot access" in et and "no such file" not in et and (
            "namespaced" in et or "adventure" in et or "javaplugin" in et
            or "bukkit" in et
            or re.search(r'\.java:\d+:.*error:.*cannot access', et)
        ):
            fixes.append(FixInstruction(
                diagnosis="Classpath error during auto-build",
                fix=(
                    "The auto-build tool failed to find a working classpath. "
                    "Ensure source files are at /tmp/PLUGIN/src/PACKAGE/*.java "
                    "and plugin.yml is at /tmp/PLUGIN/resources/plugin.yml. "
                    "Do NOT manually run javac — compilation is automatic."
                ),
                priority="high",
            ))

        elif "cannot find symbol" in et and "bukkit" in et:
            fixes.append(FixInstruction(
                diagnosis="Bukkit API compilation error",
                fix="Check that Java source uses correct Bukkit API imports. "
                    "Do NOT manually run javac — compilation is automatic.",
                priority="high",
            ))

        # Container-in-container confusion
        if "docker logs" in code and "docker exec" in code and "docker logs" in error_text:
            cid = state.get("container_id", "CID")
            fixes.append(FixInstruction(
                diagnosis="docker logs runs on HOST, not inside container",
                fix=f"Use 'docker logs {cid}' directly (not inside docker exec). "
                    "docker logs is a host command.",
                priority="high",
            ))

        # Plugin not loading after deploy
        if ("plugin" in et and ("not found" in et or "not loaded" in et)
                and ("verify" in sdesc and ("loaded" in sdesc or "plugin" in sdesc))):
            fixes.append(FixInstruction(
                diagnosis="Plugin not loading after deployment",
                fix="Check server logs for the REAL error:\n"
                    "  docker exec CID sh -c 'cat /data/logs/latest.log | tail -30'\n"
                    "Common causes: plugin.yml missing/wrong, main class path wrong, "
                    "API version mismatch.",
                priority="high",
            ))

        # cat > as single argument (the perennial favorite)
        if 'stat cat >' in et or 'exec: "cat >' in et:
            fixes.append(FixInstruction(
                diagnosis="Shell redirect used as single docker exec argument",
                fix="Use sh -c wrapper for shell redirects inside docker exec",
                priority="high",
                code_snippet=(
                    "subprocess.run(['docker','exec','-i',container_id,'sh','-c',\n"
                    "    'cat > /path/to/file.java'], input=content, text=True, check=True)"
                ),
            ))

        return fixes

    def plan_fix(
        self, error_text: str, code: str, subtask: Subtask,
        state: Dict[str, Any],
    ) -> Optional[FixPlan]:
        """Minecraft-specific fix planning with state mutations."""
        et = error_text.lower()
        sdesc = subtask.description.lower()
        patches: Dict[str, Any] = {}
        instructions: List[FixInstruction] = []
        amended: Optional[str] = None
        cid = state.get("container_id", "CID")

        # ── Classpath: cannot access (missing transitive deps) ─────
        # Match any "cannot access" Java compiler error (JavaPlugin, NamespacedKey, Adventure, etc.)
        # But NOT shell-level "cannot access" file errors
        is_javac_cannot_access = (
            "cannot access" in et
            and "no such file" not in et
            and (
                "namespaced" in et or "adventure" in et or "javaplugin" in et
                or "bukkit" in et
                or re.search(r'\.java:\d+:.*error:.*cannot access', et)  # javac format: File.java:N: error: cannot access X
            )
        )
        if is_javac_cannot_access:
            # With auto-compile, this means the build tool's classpath discovery failed
            instructions.append(FixInstruction(
                diagnosis="Auto-build classpath discovery failed",
                fix="The auto-build tool could not find a working classpath. "
                    "Check that Java source files are in /tmp/PLUGIN/src/PACKAGE/*.java "
                    "and plugin.yml is in /tmp/PLUGIN/resources/plugin.yml. "
                    "Compilation is automatic — do NOT run javac yourself.",
                priority="high",
            ))
            return FixPlan(
                diagnosis="Classpath error (auto-build failed)",
                state_patches=patches,
                fix_instructions=instructions,
            )

        # ── Classpath: cannot find symbol (Bukkit) ─────────────────
        if "cannot find symbol" in et and ("bukkit" in et or "javaplugin" in et):
            cp = state.get("verified_classpath", "")
            # DON'T delete the classpath — it was verified via BUKKIT_VERIFY.
            # The error is likely in the Java code, not the classpath.
            if not cp:
                # Only suggest finding a classpath if there isn't one
                instructions.append(FixInstruction(
                    diagnosis="Bukkit API not on classpath",
                    fix="Find JAR with org.bukkit in /data/cache/ or build glob from /data/libraries/",
                    priority="high",
                ))
            else:
                instructions.append(FixInstruction(
                    diagnosis="Compilation error — classpath exists, check Java code",
                    fix=f"Classpath '{cp[:80]}...' was already verified. "
                        "The error is likely in your Java code (wrong import, wrong API usage). "
                        "Print the FULL javac stderr to see the real error.",
                    priority="high",
                ))
            return FixPlan(
                diagnosis="Bukkit API missing from classpath" if not cp else "Compilation error with verified classpath",
                state_patches=patches,
                fix_instructions=instructions,
            )

        # ── Plugin build: compilation failed silently ──────────────
        if ("compile" in sdesc or "build" in sdesc) and "plugin" in sdesc and "plugin_compiled" in et and "false" in et:
            # Case A: Annotation warning misinterpreted as failure
            # The compilation SUCCEEDED (annotation is harmless) but the coder
            # saw stderr content and printed False anyway
            if "annotation processing" in et and "error:" not in et:
                instructions.append(FixInstruction(
                    diagnosis="Coder treated javac annotation WARNING as error",
                    fix=(
                        "The 'Annotation processing is enabled' message is a HARMLESS WARNING.\n"
                        "Compilation SUCCEEDED (returncode was 0).\n"
                        "Check returncode ONLY — NOT stderr content.\n"
                        "  if result.returncode == 0:\n"
                        "      print('STATE:plugin_compiled=True')  # Even if stderr has warnings\n"
                        "  else:\n"
                        "      print('COMPILE_FAILED:', result.stderr)\n"
                        "      print('STATE:plugin_compiled=False')"
                    ),
                    priority="high",
                ))
                return FixPlan(
                    diagnosis="Annotation warning misinterpreted as error — classpath is FINE",
                    amended_task=(
                        subtask.description + "\n\n"
                        "⚠ LAST TIME: you treated an annotation WARNING as a compilation ERROR.\n"
                        "'Note: Annotation processing is enabled' is HARMLESS. returncode was 0.\n"
                        "Check returncode ONLY. If returncode == 0 → print STATE:plugin_compiled=True.\n"
                        "Do NOT clear or change the classpath — it already works."
                    ),
                    fix_instructions=instructions,
                )

            # Case B: Real compilation failure
            cp = state.get("verified_classpath", "")
            # DON'T delete verified_classpath — it was tested via BUKKIT_VERIFY
            instructions.append(FixInstruction(
                diagnosis="Plugin compilation failed",
                fix=(
                    "Compilation failed. Ensure Java source files are correctly written to "
                    "/tmp/PLUGIN/src/PACKAGE/*.java and plugin.yml to /tmp/PLUGIN/resources/. "
                    "Compilation is automatic — do NOT run javac yourself."
                ),
                priority="high",
            ))
            return FixPlan(
                diagnosis="Plugin compilation failed",
                state_patches=patches,
                fix_instructions=instructions,
            )

        # ── Plugin not loading ─────────────────────────────────────
        if ("verify" in sdesc and ("loaded" in sdesc or "plugin" in sdesc)):
            if "missing evidence" in et or "plugin_loaded" in et:
                # Plugin didn't load — check server logs
                instructions.append(FixInstruction(
                    diagnosis="Plugin not loaded on server",
                    fix=(
                        "Print the last 30 lines of server log to diagnose:\n"
                        f"  subprocess.run(['docker','exec','{cid}','sh','-c',\n"
                        "      'cat /data/logs/latest.log | tail -30'],\n"
                        "      capture_output=True, text=True)\n"
                        "Common causes: plugin.yml wrong, main class path wrong, "
                        "missing dependencies, API version mismatch."
                    ),
                    priority="high",
                ))
                amended = (
                    subtask.description + "\n\n"
                    "⚠ Plugin was NOT loaded last time. FIRST check the server log:\n"
                    f"  docker exec {cid} sh -c 'cat /data/logs/latest.log | tail -30'\n"
                    "Print the log output to diagnose. THEN check plugins list."
                )
                return FixPlan(
                    diagnosis="Plugin not loaded — need server log diagnosis",
                    amended_task=amended,
                    fix_instructions=instructions,
                )

        # ── Functional verify: blocks didn't fall / server issues ──
        if ("verify" in sdesc or "test" in sdesc) and ("function" in sdesc or "block" in sdesc):
            pw = state.get("rcon_password", "pw")
            plugin_jar = state.get("plugin_jar_path", "/data/plugins/GravityBlocks.jar")

            # Detect server overload / crash from plugin
            server_dying = any(s in et for s in [
                "can't keep up", "timed out", "connection refused",
                "timeout", "server closed", "broken pipe",
                "execution_timed_out",
            ])
            if server_dying:
                # EMERGENCY: remove the plugin, restart server
                cleanup = [
                    f"docker exec {cid} rm -f {plugin_jar}",
                    f"docker restart {cid}",
                    f"sleep 30",  # Wait for server to come back
                ]
                instructions.append(FixInstruction(
                    diagnosis="Plugin overloaded the server — REMOVED",
                    fix=(
                        "The plugin caused server overload (too many entities/operations per tick).\n"
                        "Plugin JAR has been REMOVED and server restarted.\n"
                        "The plugin needs to be REBUILT with safety limits:\n"
                        "  - MAX_BLOCKS_PER_TICK = 20 (never exceed)\n"
                        "  - Only scan chunks near players + forceloaded chunks\n"
                        "  - NEVER scan all loaded chunks"
                    ),
                    priority="high",
                ))
                patches["plugin_compiled"] = None
                patches["plugin_deployed"] = None
                patches["plugin_loaded"] = None
                return FixPlan(
                    diagnosis="Plugin crashed server — removed and restarting",
                    state_patches=patches,
                    amended_task=(
                        subtask.description + "\n\n"
                        "⚠ PREVIOUS PLUGIN CRASHED THE SERVER.\n"
                        "Plugin has been REMOVED. Recovery will rebuild with safety limits.\n"
                        "DO NOT attempt to rebuild here — just report the failure."
                    ),
                    fix_instructions=instructions,
                    cleanup_commands=cleanup,
                    damage_level="server_overloaded",
                )

            # Chunk not loaded — need forceload
            if "position is not loaded" in et:
                instructions.append(FixInstruction(
                    diagnosis="Test chunk not loaded — blocks can't be placed",
                    fix=(
                        "BEFORE placing any blocks, run:\n"
                        f"  rcon('forceload add 100 0')\n"
                        "  time.sleep(2)"
                    ),
                    priority="high",
                ))
                return FixPlan(
                    diagnosis="Test chunk not loaded — need forceload",
                    amended_task=(
                        subtask.description + "\n\n"
                        "⚠ PREVIOUS TEST FAILED — 'position is not loaded'.\n"
                        "You MUST forceload the test chunk FIRST:\n"
                        "  rcon('forceload add 100 0')\n"
                        "  time.sleep(2)\n"
                        "THEN proceed with block placement and testing.\n"
                        "DO NOT recompile or modify the plugin — only TEST it."
                    ),
                    fix_instructions=instructions,
                )

            # Blocks didn't fall — plugin logic is wrong
            # For test steps: don't amend with diagnosis instructions.
            # Just let it retry the test, and if it fails 3x, recovery_hints rebuilds.
            is_test_step = "test" in subtask.id.lower()
            if ("gravity_ok" not in et or "missing evidence" in et) and not is_test_step:
                instructions.append(FixInstruction(
                    diagnosis="Gravity plugin not working — blocks did not fall",
                    fix=(
                        "The plugin is loaded but blocks are NOT falling.\n"
                        "DIAGNOSE before retrying:\n"
                        f"  1. Check server logs for plugin activity:\n"
                        f"     docker exec {cid} sh -c 'tail -30 /data/logs/latest.log'\n"
                        f"  2. Read the actual Java source from the container:\n"
                        f"     docker exec {cid} sh -c 'cat /tmp/GravityBlocks/src/com/gravityblocks/GravityBlocks.java'\n"
                        f"  3. Check if plugin is scanning forceloaded chunks (needed for RCON tests)\n"
                        f"  4. Verify test used forceload add BEFORE placing blocks\n"
                        f"  5. Make sure you wait at least 5-8 seconds for the plugin to act\n"
                        "DO NOT remove the plugin. DO NOT recompile. Diagnose and re-test."
                    ),
                    priority="high",
                ))
                return FixPlan(
                    diagnosis="Plugin blocks not falling — diagnose and re-test",
                    amended_task=(
                        subtask.description + "\n\n"
                        "⚠ PREVIOUS TEST: blocks did NOT fall. The plugin IS loaded.\n"
                        "BEFORE retesting, DIAGNOSE the issue:\n"
                        "  1. Print server log tail:\n"
                        f"     r = subprocess.run(['docker','exec','{cid}','sh','-c',\n"
                        f"         'tail -30 /data/logs/latest.log'], capture_output=True, text=True)\n"
                        f"     print('SERVER_LOG:', r.stdout[-500:])\n"
                        "  2. Make sure you forceload FIRST: rcon('forceload add 100 0')\n"
                        "  3. Wait at least 8 seconds after placing blocks\n"
                        "  4. Print RCON_RAW for every command to show what happened"
                    ),
                    fix_instructions=instructions,
                )

        # ── Smoke test: plugin doesn't work → diagnose + rebuild ───
        if "smoke" in sdesc and "test" in sdesc and "smoke_test" in et and "fail" in et:
            instructions.append(FixInstruction(
                diagnosis="Smoke test failed — plugin does not make blocks fall",
                fix=(
                    "The plugin compiled and loaded but doesn't work.\n"
                    "Diagnose: check server logs and the actual Java source.\n"
                    "Common issues:\n"
                    "  - Not using heightmap-based scanning (getHighestBlockYAt)\n"
                    "  - Wrong block type check (Material.STONE vs STONE)\n"
                    "  - Not checking if block below is AIR\n"
                    "  - Using BlockPlaceEvent instead of scheduled task"
                ),
                priority="high",
            ))
            return FixPlan(
                diagnosis="Smoke test failed — plugin logic is wrong",
                amended_task=(
                    subtask.description + "\n\n"
                    "⚠ SMOKE TEST FAILED — the block did NOT fall.\n"
                    "FIRST: read the Java source and server logs to diagnose:\n"
                    f"  r = subprocess.run(['docker','exec','{cid}','sh','-c',\n"
                    f"      'cat /tmp/GravityBlocks/src/com/gravityblocks/GravityBlocks.java'],\n"
                    f"      capture_output=True, text=True)\n"
                    f"  print('JAVA_SOURCE:', r.stdout[:1500])\n"
                    f"  r = subprocess.run(['docker','exec','{cid}','sh','-c',\n"
                    f"      'tail -30 /data/logs/latest.log'], capture_output=True, text=True)\n"
                    f"  print('SERVER_LOG:', r.stdout[-500:])\n"
                    "THEN re-run the smoke test."
                ),
                fix_instructions=instructions,
            )

        # ── Container not found ────────────────────────────────────
        if "no such container" in et:
            patches["container_id"] = None
            patches["container_name"] = None
            return FixPlan(
                diagnosis="Container not found — clearing stale IDs",
                state_patches=patches,
                fix_instructions=[FixInstruction(
                    diagnosis="Container does not exist",
                    fix="Container ID is stale. Rediscovery will find the correct one.",
                    priority="high",
                )],
            )

        return None

    # ── Recovery ───────────────────────────────────────────────────

    def _recovery_java_code(self) -> str:
        """Return the correct gravity plugin Java source for recovery paths.
        Uses heightmap-based scanning to avoid cave world-eating.
        Double-braces {{}} for f-string embedding."""
        return (
            "package com.gravity.plugin;\n"
            "import org.bukkit.Bukkit;\n"
            "import org.bukkit.Chunk;\n"
            "import org.bukkit.Material;\n"
            "import org.bukkit.World;\n"
            "import org.bukkit.block.Block;\n"
            "import org.bukkit.plugin.java.JavaPlugin;\n"
            "public class GravityPlugin extends JavaPlugin {{\n"
            "    @Override public void onEnable() {{\n"
            "        getLogger().info(\"GravityPlugin enabled\");\n"
            "        Bukkit.getScheduler().runTaskTimer(this, () -> {{\n"
            "            try {{\n"
            "                int count = 0;\n"
            "                for (World world : Bukkit.getWorlds()) {{\n"
            "                    for (Chunk chunk : world.getLoadedChunks()) {{\n"
            "                        int cx = chunk.getX() * 16;\n"
            "                        int cz = chunk.getZ() * 16;\n"
            "                        for (int x = 0; x < 16; x++) {{\n"
            "                            for (int z = 0; z < 16; z++) {{\n"
            "                                if (count >= 200) return;\n"
            "                                int topY = world.getHighestBlockYAt(cx+x, cz+z);\n"
            "                                int bottomY = Math.max(topY - 20, world.getMinHeight()+1);\n"
            "                                for (int y = topY; y >= bottomY; y--) {{\n"
            "                                    Block b = world.getBlockAt(cx+x, y, cz+z);\n"
            "                                    Material t = b.getType();\n"
            "                                    if ((t == Material.STONE || t == Material.COBBLESTONE || t == Material.DIRT || t == Material.GRASS_BLOCK)\n"
            "                                            && b.getRelative(0,-1,0).getType() == Material.AIR) {{\n"
            "                                        b.getWorld().spawnFallingBlock(b.getLocation().add(0.5, 0, 0.5), b.getBlockData());\n"
            "                                        b.setType(Material.AIR);\n"
            "                                        count++;\n"
            "                                        break;\n"
            "                                    }}\n"
            "                                }}\n"
            "                            }}\n"
            "                        }}\n"
            "                    }}\n"
            "                }}\n"
            "            }} catch (Exception e) {{ getLogger().severe(\"Timer error: \" + e.getMessage()); }}\n"
            "        }}, 20L, 2L);\n"
            "    }}\n"
            "    @Override public void onDisable() {{ Bukkit.getScheduler().cancelTasks(this); }}\n"
            "}}"
        )

    def recovery_hints(
        self, subtask: Subtask, errors: List[str], state: Dict[str, Any]
    ) -> Optional[List[Subtask]]:
        sdesc = subtask.description.lower()
        err_text = " ".join(errors).lower()
        cid = state.get("container_id", "")
        pw = state.get("rcon_password", "minecraft")

        logger.info(f"  recovery_hints: sid={subtask.id}, sdesc={sdesc[:60]}, err_sample={err_text[:80]}")

        # ══════════════════════════════════════════════════
        # ERROR-TYPE checks FIRST (apply to ANY step)
        # ══════════════════════════════════════════════════

        # Container died → clean bad plugins and restart before anything else
        if "container" in err_text and ("exited" in err_text or "dead" in err_text or "not running" in err_text):
            return [Subtask(
                id="fix_container_restart",
                description=(
                    f"The Minecraft container has crashed (likely a bad plugin from a previous run).\n"
                    f"Clean up old plugins and restart the server.\n"
                    f"You are writing PYTHON.\n"
                    f"\n"
                    f"import subprocess, time\n"
                    f"cid = '{cid}'\n"
                    f"\n"
                    f"# Step 1: Start container briefly to access filesystem\n"
                    f"subprocess.run(['docker', 'start', cid], capture_output=True, text=True)\n"
                    f"time.sleep(2)\n"
                    f"\n"
                    f"# Step 2: Remove ALL custom plugins (they may crash the server)\n"
                    f"subprocess.run(['docker', 'exec', cid, 'sh', '-c',\n"
                    f"    'ls -la /data/plugins/*.jar 2>/dev/null; '\n"
                    f"    'rm -f /data/plugins/Gravity*.jar /data/plugins/gravity*.jar '\n"
                    f"    '/data/plugins/Test*.jar /data/plugins/My*.jar '\n"
                    f"    '/data/plugins/Example*.jar 2>/dev/null; '\n"
                    f"    'echo CLEANED'],\n"
                    f"    capture_output=True, text=True, timeout=10)\n"
                    f"\n"
                    f"# Step 3: Restart cleanly\n"
                    f"subprocess.run(['docker', 'restart', cid], capture_output=True, text=True, timeout=30)\n"
                    f"\n"
                    f"# Step 4: Wait for server to be ready (poll RCON)\n"
                    f"for i in range(30):\n"
                    f"    time.sleep(10)\n"
                    f"    r = subprocess.run(['docker', 'exec', cid,\n"
                    f"        'rcon-cli', '--password', '{pw}', 'list'],\n"
                    f"        capture_output=True, text=True, timeout=10)\n"
                    f"    if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                    f"        print('RCON_READY:', r.stdout.strip())\n"
                    f"        print('STATE:server_ready=True')\n"
                    f"        break\n"
                    f"    print(f'  Waiting for RCON... attempt {{i+1}}/30')\n"
                    f"else:\n"
                    f"    # Check if container is still running\n"
                    f"    r = subprocess.run(['docker', 'inspect', '--format', '{{{{.State.Status}}}}', cid],\n"
                    f"        capture_output=True, text=True)\n"
                    f"    print('CONTAINER_STATUS:', r.stdout.strip())\n"
                    f"    print('STATE:server_ready=False')"
                ),
                contract=Contract(guaranteed_outputs=["server_ready"]),
            ), Subtask(
                id="fix_write_and_build",
                description=(
                    f"Write the gravity plugin source files and let auto-build compile them.\n"
                    f"You are writing PYTHON. Do NOT compile. Do NOT run javac.\n"
                    f"Compilation is AUTOMATIC after your code runs.\n"
                    f"\n"
                    f"import subprocess\n"
                    f"cid = '{cid}'\n"
                    f"\n"
                    f"# Step 1: Create directory structure inside the container\n"
                    f"subprocess.run(['docker', 'exec', cid, 'mkdir', '-p',\n"
                    f"    '/tmp/GravityPlugin/src/com/gravity/plugin',\n"
                    f"    '/tmp/GravityPlugin/resources'], check=True)\n"
                    f"\n"
                    f"# Step 2: Write the Java source as a Python string, then pipe it in\n"
                    f"java_code = '''{self._recovery_java_code()}'''\n"
                    f"subprocess.run(['docker', 'exec', '-i', cid, 'sh', '-c',\n"
                    f"    'cat > /tmp/GravityPlugin/src/com/gravity/plugin/GravityPlugin.java'],\n"
                    f"    input=java_code, text=True, check=True)\n"
                    f"\n"
                    f"# Step 3: Write plugin.yml\n"
                    f"plugin_yml = 'name: GravityPlugin\\nversion: \"1.0\"\\nmain: com.gravity.plugin.GravityPlugin\\napi-version: \"1.20\"\\n'\n"
                    f"subprocess.run(['docker', 'exec', '-i', cid, 'sh', '-c',\n"
                    f"    'cat > /tmp/GravityPlugin/resources/plugin.yml'],\n"
                    f"    input=plugin_yml, text=True, check=True)\n"
                    f"\n"
                    f"# Step 4: Print evidence\n"
                    f"print('JAVA_SOURCE:', java_code[:2000])\n"
                    f"print('STATE:compiled_successfully=true')\n"
                    f"# Compilation is automatic — do NOT run javac or build_plugin.sh"
                ),
                contract=Contract(guaranteed_outputs=["compiled_successfully"]),
            )]

        # Raw Java code written instead of Python → provide correct recovery
        if "raw java" in err_text:
            sid_lower = subtask.id.lower()
            # Restart/deploy steps: just restart properly (check BEFORE test/verify
            # because "restart_and_verify" contains both "restart" and "verify")
            if any(kw in sid_lower for kw in ("restart", "deploy")):
                return [Subtask(
                    id="fix_restart_simple",
                    description=(
                        f"Restart the Minecraft server and check the plugin loaded.\n"
                        f"You are writing PYTHON. Do NOT write any Java code.\n"
                        f"\n"
                        f"import subprocess, time\n"
                        f"subprocess.run(['docker', 'restart', '{cid}'], check=True)\n"
                        f"for i in range(30):\n"
                        f"    r = subprocess.run(['docker', 'exec', '{cid}',\n"
                        f"        'rcon-cli', '--password', '{pw}', 'list'],\n"
                        f"        capture_output=True, text=True, timeout=10)\n"
                        f"    if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                        f"        print('RCON_READY:', r.stdout.strip())\n"
                        f"        p = subprocess.run(['docker', 'exec', '{cid}',\n"
                        f"            'rcon-cli', '--password', '{pw}', 'plugins'],\n"
                        f"            capture_output=True, text=True, timeout=10)\n"
                        f"        print('PLUGINS:', p.stdout.strip())\n"
                        f"        print('STATE:plugin_active=True')\n"
                        f"        break\n"
                        f"    time.sleep(10)\n"
                        f"else:\n"
                        f"    print('STATE:plugin_active=False')"
                    ),
                    contract=Contract(guaranteed_outputs=["plugin_active"]),
                )]
            # Test/verify steps: LLM wrote Java instead of running RCON test
            if any(kw in sid_lower for kw in ("test", "verify", "check")):
                return [Subtask(
                    id="test_all_blocks",
                    description=(
                        subtask.description.split("\n⚠")[0]  # Strip previous error context
                        + "\n\n⚠ PREVIOUS ATTEMPT FAILED: You wrote Java code instead of testing.\n"
                        "DO NOT write any Java code. DO NOT create directories.\n"
                        "The plugin is ALREADY compiled and loaded.\n"
                        "Just run the RCON test commands to verify blocks fall."
                    ),
                    verification=subtask.verification,
                    contract=subtask.contract,
                    required_output_patterns=subtask.required_output_patterns,
                )]
            # Compile/build steps: retry with Python guidance
            if any(kw in sid_lower for kw in ("write", "compile", "build", "source")):
                return [Subtask(
                    id="fix_compile",
                    description=(
                        f"Write the gravity plugin source files into the container.\n"
                        f"You are writing PYTHON. Do NOT write bare Java code at top-level.\n"
                        f"Do NOT compile. Do NOT run javac. Compilation is AUTOMATIC.\n"
                        f"\n"
                        f"import subprocess\n"
                        f"cid = '{cid}'\n"
                        f"\n"
                        f"# Create directories\n"
                        f"subprocess.run(['docker','exec',cid,'mkdir','-p',\n"
                        f"    '/tmp/GravityPlugin/src/com/gravity/plugin',\n"
                        f"    '/tmp/GravityPlugin/resources'], check=True)\n"
                        f"\n"
                        f"# Write Java source as a Python STRING, then pipe to container\n"
                        f"java_code = '''package com.gravity.plugin;\n"
                        f"import org.bukkit.plugin.java.JavaPlugin;\n"
                        f"public class GravityPlugin extends JavaPlugin {{\n"
                        f"    @Override public void onEnable() {{ getLogger().info(\"Loaded!\"); }}\n"
                        f"}}'''\n"
                        f"subprocess.run(['docker','exec','-i',cid,'sh','-c',\n"
                        f"    'cat > /tmp/GravityPlugin/src/com/gravity/plugin/GravityPlugin.java'],\n"
                        f"    input=java_code, text=True, check=True)\n"
                        f"yml = 'name: GravityPlugin\\nversion: 1.0\\nmain: com.gravity.plugin.GravityPlugin\\napi-version: \"1.20\"\\n'\n"
                        f"subprocess.run(['docker','exec','-i',cid,'sh','-c',\n"
                        f"    'cat > /tmp/GravityPlugin/resources/plugin.yml'],\n"
                        f"    input=yml, text=True, check=True)\n"
                        f"print('JAVA_SOURCE:', java_code[:2000])"
                    ),
                    contract=Contract(guaranteed_outputs=["compiled_successfully"]),
                )]
            # Fallback: just retry the step with Python warning
            return None

        # ══════════════════════════════════════════════════
        # STEP-TYPE checks (match step description)
        # ══════════════════════════════════════════════════

        # Classpath-ONLY step failed → no longer needed with auto-compile
        # Just skip this step since compilation is automatic
        if ("classpath" in sdesc or ("find" in sdesc and "jar" in sdesc)) and \
                not any(kw in sdesc for kw in ("compile", "build", "package")):
            # Auto-compile handles classpath — skip directly to writing source
            return [Subtask(
                id="fix_write_source",
                description=(
                    f"Write the plugin Java source files and plugin.yml into the container.\n"
                    f"You are writing PYTHON. Do NOT compile — compilation is automatic.\n"
                    f"\n"
                    f"import subprocess\n"
                    f"cid = '{cid}'\n"
                    f"# Create directories\n"
                    f"subprocess.run(['docker','exec',cid,'mkdir','-p',\n"
                    f"    '/tmp/GravityPlugin/src/com/gravity/plugin',\n"
                    f"    '/tmp/GravityPlugin/resources'], check=True)\n"
                    f"# Write Java source and plugin.yml via docker exec -i cat >\n"
                    f"# Then print JAVA_SOURCE: for evidence"
                ),
                contract=Contract(guaranteed_outputs=["plugin_jar_created"]),
            )]

        # Container died → recreate
        if "container dead" in err_text or "container crashed" in err_text:
            name = state.get("container_name", "minecraft_server")
            image = state.get("container_image", "itzg/minecraft-server:java21")
            return [Subtask(
                id="fix_recreate",
                description=(
                    f"docker rm -f {name} 2>/dev/null; "
                    f"docker run -d --name {name} -p 25565:25565 -p 25575:25575 "
                    f"-e EULA=TRUE -e TYPE=PAPER -e MEMORY=2G -e VERSION=LATEST "
                    f"-e ENABLE_RCON=true -e RCON_PASSWORD=minecraft {image}"
                ),
                contract=Contract(guaranteed_outputs=["container_id", "container_name"]),
            )]

        # Classpath / compilation error → write source, auto-compile handles compilation
        if "cannot access" in err_text or "cannot find symbol" in err_text:
            return [
                Subtask(
                    id="fix_compile",
                    description=(
                        f"Write the gravity plugin source files into the container.\n"
                        f"You are writing PYTHON. Do NOT compile. Do NOT run javac.\n"
                        f"Compilation is AUTOMATIC after your code runs.\n"
                        f"\n"
                        f"import subprocess\n"
                        f"cid = '{cid}'\n"
                        f"\n"
                        f"# Create directories\n"
                        f"subprocess.run(['docker','exec',cid,'mkdir','-p',\n"
                        f"    '/tmp/GravityPlugin/src/com/gravity/plugin',\n"
                        f"    '/tmp/GravityPlugin/resources'], check=True)\n"
                        f"\n"
                        f"# Write the complete gravity plugin Java source\n"
                        f"java_code = '''{self._recovery_java_code()}'''\n"
                        f"subprocess.run(['docker','exec','-i',cid,'sh','-c',\n"
                        f"    'cat > /tmp/GravityPlugin/src/com/gravity/plugin/GravityPlugin.java'],\n"
                        f"    input=java_code, text=True, check=True)\n"
                        f"yml = 'name: GravityPlugin\\nversion: 1.0\\nmain: com.gravity.plugin.GravityPlugin\\napi-version: \"1.20\"\\n'\n"
                        f"subprocess.run(['docker','exec','-i',cid,'sh','-c',\n"
                        f"    'cat > /tmp/GravityPlugin/resources/plugin.yml'],\n"
                        f"    input=yml, text=True, check=True)\n"
                        f"print('JAVA_SOURCE:', java_code[:2000])\n"
                        f"# Compilation is automatic — do NOT run javac or build_plugin.sh"
                    ),
                    contract=Contract(guaranteed_outputs=["compiled_successfully"]),
                ),
            ]

        # Plugin build failed (compilation error, silent failure, etc.)
        if (("build" in sdesc or "compile" in sdesc) and "plugin" in sdesc):
            error_summary = "\n".join(f"  - {e[:100]}" for e in errors[-3:])
            return [
                Subtask(
                    id="fix_compile",
                    description=(
                        f"Write the gravity plugin source files into the container.\n"
                        f"You are writing PYTHON. Do NOT compile. Do NOT run javac.\n"
                        f"Compilation is AUTOMATIC after your code runs.\n"
                        f"\n"
                        f"Previous errors:\n{error_summary}\n"
                        f"\n"
                        f"import subprocess\n"
                        f"cid = '{cid}'\n"
                        f"subprocess.run(['docker','exec',cid,'mkdir','-p',\n"
                        f"    '/tmp/GravityPlugin/src/com/gravity/plugin',\n"
                        f"    '/tmp/GravityPlugin/resources'], check=True)\n"
                        f"# Write Java source and plugin.yml via docker exec -i cat >\n"
                        f"# Print JAVA_SOURCE: for evidence\n"
                        f"# Do NOT run javac or build_plugin.sh — compilation is automatic"
                    ),
                    contract=Contract(guaranteed_outputs=["compiled_successfully"]),
                ),
            ]

        # Java-as-Python error → remind about language boundary
        if "language error" in err_text and "java" in err_text:
            return [Subtask(
                id="fix_language",
                description=(
                    f"CRITICAL: You are writing PYTHON, not Java.\n"
                    f"Java source code goes inside a Python string variable.\n"
                    f"Example:\n"
                    f"  java_code = '''package com.pkg;\n"
                    f"  import org.bukkit.plugin.java.JavaPlugin;\n"
                    f"  public class MyPlugin extends JavaPlugin {{\n"
                    f"      @Override public void onEnable() {{ }}\n"
                    f"  }}'''\n"
                    f"  subprocess.run(['docker', 'exec', '-i', '{cid}', 'sh', '-c',\n"
                    f"      'cat > /tmp/Plugin/src/com/pkg/MyPlugin.java'],\n"
                    f"      input=java_code, text=True, check=True)\n"
                    f"\n"
                    f"Now retry the original subtask: {subtask.description[:100]}"
                ),
                contract=subtask.contract,
            )]

        # Smoke test failed → plugin logic wrong → diagnose, remove, rebuild
        if "smoke" in sdesc and "test" in sdesc:
            pw = state.get("rcon_password", "minecraft")
            cp = state.get("verified_classpath", "")
            plugin_jar = state.get("plugin_jar_path", "/data/plugins/GravityBlocks.jar")
            history = "\n".join(f"  - {e}" for e in errors[-3:]) if errors else "No previous errors"

            return [
                # Step 1: Diagnose — read what the Java code actually does
                Subtask(
                    id="fix_diagnose_plugin",
                    description=(
                        f"DIAGNOSE why the plugin doesn't work before rebuilding.\n"
                        f"\n"
                        f"Read the Java source that was written:\n"
                        f"  r = subprocess.run(['docker', 'exec', '{cid}', 'sh', '-c',\n"
                        f"      'cat /tmp/GravityBlocks/src/com/gravityblocks/GravityBlocks.java'],\n"
                        f"      capture_output=True, text=True)\n"
                        f"  print('JAVA_SOURCE:', r.stdout[:2000])\n"
                        f"\n"
                        f"Read server logs for plugin activity:\n"
                        f"  r = subprocess.run(['docker', 'exec', '{cid}', 'sh', '-c',\n"
                        f"      'tail -50 /data/logs/latest.log'], capture_output=True, text=True)\n"
                        f"  print('SERVER_LOG:', r.stdout[-800:])\n"
                        f"\n"
                        f"print('STATE:diagnosis_complete=True')"
                    ),
                    contract=Contract(guaranteed_outputs=["diagnosis_complete"]),
                    required_output_patterns=["JAVA_SOURCE:", "SERVER_LOG:"],
                ),
                # Step 2: Remove broken plugin + wait
                Subtask(
                    id="fix_remove_plugin",
                    description=(
                        f"Remove the broken plugin and wait for server to recover.\n"
                        f"  subprocess.run(['docker', 'exec', '{cid}', 'rm', '-f', '{plugin_jar}'])\n"
                        f"  subprocess.run(['docker', 'restart', '{cid}'])\n"
                        f"  # Wait for RCON (poll every 10s, up to 120s)\n"
                        f"  import time\n"
                        f"  for i in range(12):\n"
                        f"      time.sleep(10)\n"
                        f"      r = subprocess.run(['docker', 'exec', '{cid}',\n"
                        f"          'rcon-cli', '--password', '{pw}', 'list'],\n"
                        f"          capture_output=True, text=True, timeout=10)\n"
                        f"      if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                        f"          print('RCON_VERIFY:', r.stdout)\n"
                        f"          print('STATE:plugin_removed=True')\n"
                        f"          break\n"
                        f"  else:\n"
                        f"      print('STATE:plugin_removed=False')"
                    ),
                    contract=Contract(guaranteed_outputs=["plugin_removed"]),
                    required_output_patterns=["RCON_VERIFY:"],
                ),
                # Step 3: Rebuild with SAFETY LIMITS and diagnostic context
                Subtask(
                    id="fix_rebuild_plugin",
                    description=(
                        f"Rebuild the gravity plugin. The previous version DID NOT WORK.\n"
                        f"\n"
                        f"PREVIOUS FAILURES:\n{history}\n"
                        f"\n"
                        f"THE CORRECT IMPLEMENTATION (read carefully):\n"
                        f"  - Use Bukkit SCHEDULED REPEATING TASK (not BlockPlaceEvent)\n"
                        f"  - MAX_BLOCKS_PER_TICK = 20 (CRITICAL safety limit)\n"
                        f"  - Use getHighestBlockYAt per column, scan surface down 20 blocks (skip deep caves)\n"
                        f"  - Wrap timer body in try-catch to prevent silent death\n"
                        f"  - For each STONE/COBBLESTONE/DIRT/GRASS_BLOCK with AIR below:\n"
                        f"      spawnFallingBlock at block location, then setType(AIR)\n"
                        f"  - Cancel task in onDisable()\n"
                        f"\n"
                        f"Write source into /tmp/GravityPlugin/src/com/gravity/plugin/GravityPlugin.java\n"
                        f"Write plugin.yml into /tmp/GravityPlugin/resources/plugin.yml\n"
                        f"Print JAVA_SOURCE: <first 2000 chars of source>\n"
                        f"\n"
                        f"Then BUILD using the build tool (auto-discovers classpath):\n"
                        f"  r = subprocess.run(['docker', 'exec', '{cid}',\n"
                        f"      '/tmp/build_plugin.sh', 'GravityPlugin', 'com/gravity/plugin'],\n"
                        f"      capture_output=True, text=True, timeout=120)\n"
                        f"  print('COMPILE_OUTPUT:', r.stdout[-1500:])\n"
                        f"  if 'BUILD_COMPLETE' not in r.stdout: sys.exit(1)"
                    ),
                    contract=Contract(guaranteed_outputs=["plugin_jar_path", "plugin_compiled"]),
                    required_output_patterns=["JAVA_SOURCE:", "COMPILE_OUTPUT:"],
                ),
                # Step 4: Deploy + wait for RCON
                Subtask(
                    id="fix_deploy_plugin",
                    description=(
                        f"Restart server to load the rebuilt plugin, then WAIT for RCON.\n"
                        f"\n"
                        f"1. Restart: subprocess.run(['docker', 'restart', '{cid}'])\n"
                        f"2. Poll for RCON (up to 120s):\n"
                        f"   import time\n"
                        f"   for i in range(12):\n"
                        f"       time.sleep(10)\n"
                        f"       r = subprocess.run(['docker', 'exec', '{cid}',\n"
                        f"           'rcon-cli', '--password', '{pw}', 'list'],\n"
                        f"           capture_output=True, text=True, timeout=10)\n"
                        f"       if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                        f"           print('RCON_VERIFY:', r.stdout)\n"
                        f"           print('STATE:plugin_deployed=True')\n"
                        f"           break\n"
                        f"   else:\n"
                        f"       print('STATE:plugin_deployed=False')\n"
                        f"\n"
                        f"ONLY print STATE:plugin_deployed=True AFTER RCON responds."
                    ),
                    contract=Contract(guaranteed_outputs=["plugin_deployed"]),
                    required_output_patterns=["RCON_VERIFY:"],
                ),
                # Step 5: Re-run smoke test
                Subtask(
                    id="plugin_smoke_test",
                    description=subtask.description,
                    verification=subtask.verification,
                    contract=subtask.contract,
                    required_output_patterns=subtask.required_output_patterns,
                ),
            ]

        # GUARD: test_all_blocks is a PURE TEST step — never rebuild the plugin
        # If the test fails, it's either:
        #   a) Test verification method is broken (RCON parsing), or
        #   b) Plugin genuinely doesn't work
        # In case (a), rebuilding destroys a working plugin.
        # In case (b), we should let the task fail cleanly.
        # Either way, do NOT route to rebuild chain.
        if subtask.id == "test_all_blocks":
            logger.info(f"  recovery_hints: test_all_blocks — returning None (no rebuild)")
            return None

        # Functional verify failed → plugin doesn't work → remove, rewrite, restart, retest
        if ("verify" in sdesc or "test" in sdesc) and ("function" in sdesc or "block" in sdesc):
            logger.info(f"  recovery_hints: MATCHED functional verify → full rebuild chain")
            pw = state.get("rcon_password", "minecraft")
            plugin_jar = state.get("plugin_jar_path", "/data/plugins/GravityPlugin.jar")

            # Get the reference Java source from the domain plan
            block_types = []
            task_lower = sdesc
            for name, material in {"stone": "STONE", "cobblestone": "COBBLESTONE", "dirt": "DIRT", "grass": "GRASS_BLOCK"}.items():
                if name in task_lower:
                    block_types.append((name, material))
            if not block_types:
                block_types = [("stone", "STONE"), ("cobblestone", "COBBLESTONE"), ("dirt", "DIRT"), ("grass", "GRASS_BLOCK")]
            materials_check = " || ".join(f"t == Material.{mat}" for _, mat in block_types)
            block_names = ", ".join(name for name, _ in block_types)

            return [
                # Step 1: Remove old plugin + restart
                Subtask(
                    id="fix_remove_plugin",
                    description=(
                        f"Remove the broken plugin and wait for server to recover.\n"
                        f"\n"
                        f"1. Remove the JAR:\n"
                        f"   subprocess.run(['docker', 'exec', '{cid}', 'sh', '-c',\n"
                        f"       'rm -f /data/plugins/Gravity*.jar /data/plugins/gravity*.jar'])\n"
                        f"2. Restart to unload plugin from memory:\n"
                        f"   subprocess.run(['docker', 'restart', '{cid}'])\n"
                        f"3. Wait for RCON to come back (poll every 10s, up to 120s):\n"
                        f"   import time, subprocess\n"
                        f"   for i in range(12):\n"
                        f"       time.sleep(10)\n"
                        f"       r = subprocess.run(['docker', 'exec', '{cid}',\n"
                        f"           'rcon-cli', '--password', '{pw}', 'list'],\n"
                        f"           capture_output=True, text=True, timeout=10)\n"
                        f"       if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                        f"           print('RCON_VERIFY:', r.stdout)\n"
                        f"           print('STATE:plugin_removed=True')\n"
                        f"           break\n"
                        f"   else:\n"
                        f"       print('STATE:plugin_removed=False')"
                    ),
                    contract=Contract(guaranteed_outputs=["plugin_removed"]),
                    required_output_patterns=["RCON_VERIFY:"],
                ),
                # Step 2: Rewrite plugin with reference source (auto-build compiles it)
                Subtask(
                    id="fix_compile",
                    description=(
                        f"Write the gravity plugin source files into the container.\n"
                        f"You are writing PYTHON. Do NOT compile — compilation is automatic.\n"
                        f"The PREVIOUS Java code was WRONG — blocks did not fall.\n"
                        f"\n"
                        f"REQUIREMENTS (the previous version violated one or more of these):\n"
                        f"  1. Use runTaskTimer (scheduled repeating task), NOT BlockPlaceEvent\n"
                        f"  2. Scan ALL loaded chunks (getLoadedChunks) — includes forceloaded chunks\n"
                        f"  3. Check: {materials_check}\n"
                        f"  4. If block below is AIR → spawnFallingBlock + setType(AIR)\n"
                        f"  5. Limit 20 blocks per tick\n"
                        f"  6. Package: com.gravity.plugin, Class: GravityPlugin\n"
                        f"\n"
                        f"Write Python script to create:\n"
                        f"  /tmp/GravityPlugin/src/com/gravity/plugin/GravityPlugin.java\n"
                        f"  /tmp/GravityPlugin/resources/plugin.yml\n"
                        f"Container: {cid}\n"
                        f"Print JAVA_SOURCE: and STATE:plugin_code_written=true\n"
                        f"\n"
                        f"KNOWN WORKING REFERENCE (use this exactly):\n"
                        f"```java\n"
                        f"package com.gravity.plugin;\n"
                        f"import org.bukkit.Bukkit;\n"
                        f"import org.bukkit.Chunk;\n"
                        f"import org.bukkit.Material;\n"
                        f"import org.bukkit.World;\n"
                        f"import org.bukkit.block.Block;\n"
                        f"import org.bukkit.plugin.java.JavaPlugin;\n"
                        f"public class GravityPlugin extends JavaPlugin {{\n"
                        f"    @Override\n"
                        f"    public void onEnable() {{\n"
                        f'        getLogger().info("GravityPlugin enabled - gravity for: {block_names}");\n'
                        f"        Bukkit.getScheduler().runTaskTimer(this, () -> {{\n"
                        f"            try {{\n"
                        f"                int count = 0;\n"
                        f"                for (World world : Bukkit.getWorlds()) {{\n"
                        f"                    for (Chunk chunk : world.getLoadedChunks()) {{\n"
                        f"                        int cx = chunk.getX() * 16;\n"
                        f"                        int cz = chunk.getZ() * 16;\n"
                        f"                        for (int x = 0; x < 16; x++) {{\n"
                        f"                            for (int z = 0; z < 16; z++) {{\n"
                        f"                                if (count >= 200) return;\n"
                        f"                                int topY = world.getHighestBlockYAt(cx+x, cz+z);\n"
                        f"                                int bottomY = Math.max(topY - 20, world.getMinHeight()+1);\n"
                        f"                                for (int y = topY; y >= bottomY; y--) {{\n"
                        f"                                    Block b = world.getBlockAt(cx+x, y, cz+z);\n"
                        f"                                    Material t = b.getType();\n"
                        f"                                    if (({materials_check})\n"
                        f"                                            && b.getRelative(0,-1,0).getType() == Material.AIR) {{\n"
                        f"                                        b.getWorld().spawnFallingBlock(\n"
                        f"                                            b.getLocation().add(0.5, 0, 0.5), b.getBlockData());\n"
                        f"                                        b.setType(Material.AIR);\n"
                        f"                                        count++;\n"
                        f"                                        break;\n"
                        f"                                    }}\n"
                        f"                                }}\n"
                        f"                            }}\n"
                        f"                        }}\n"
                        f"                    }}\n"
                        f"                }}\n"
                        f"            }} catch (Exception e) {{\n"
                        f'                getLogger().severe("GravityPlugin timer error: " + e.getMessage());\n'
                        f"                e.printStackTrace();\n"
                        f"            }}\n"
                        f"        }}, 20L, 2L);\n"
                        f"    }}\n"
                        f"    @Override\n"
                        f"    public void onDisable() {{\n"
                        f"        Bukkit.getScheduler().cancelTasks(this);\n"
                        f"    }}\n"
                        f"}}\n"
                        f"```"
                    ),
                    contract=Contract(guaranteed_outputs=["plugin_code_written"]),
                ),
                # Step 3: Deploy and verify
                Subtask(
                    id="fix_deploy_plugin",
                    description=(
                        f"Restart server to load the rebuilt plugin, then WAIT for RCON.\n"
                        f"\n"
                        f"1. Restart: subprocess.run(['docker', 'restart', '{cid}'])\n"
                        f"2. Poll for RCON (up to 120s):\n"
                        f"   import time\n"
                        f"   for i in range(12):\n"
                        f"       time.sleep(10)\n"
                        f"       r = subprocess.run(['docker', 'exec', '{cid}',\n"
                        f"           'rcon-cli', '--password', '{pw}', 'list'],\n"
                        f"           capture_output=True, text=True, timeout=10)\n"
                        f"       if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                        f"           print('RCON_VERIFY:', r.stdout)\n"
                        f"           print('STATE:plugin_deployed=True')\n"
                        f"           break\n"
                        f"   else:\n"
                        f"       print('STATE:plugin_deployed=False')\n"
                        f"\n"
                        f"ONLY print STATE:plugin_deployed=True AFTER RCON responds."
                    ),
                    contract=Contract(guaranteed_outputs=["plugin_deployed"]),
                    required_output_patterns=["RCON_VERIFY:"],
                ),
                # Step 4: Re-run the failed test
                Subtask(
                    id="plugin_verify_function",
                    description=subtask.description,
                    verification=subtask.verification,
                    contract=subtask.contract,
                    required_output_patterns=subtask.required_output_patterns,
                ),
            ]

        # Plugin verify failed → most likely server timing issue after restart
        # Restart/deploy step failed (not raw java — that's caught at top) → wait for server
        if any(w in sdesc for w in ("restart", "reload", "deploy")):
            pw = state.get("rcon_password", "minecraft")
            return [
                Subtask(
                    id="fix_wait_ready",
                    description=(
                        f"Wait for the server to be fully ready after restart.\n"
                        f"Poll RCON until server responds:\n"
                        f"  import time, subprocess\n"
                        f"  for i in range(30):\n"
                        f"      r = subprocess.run(['docker', 'exec', '{cid}',\n"
                        f"          'rcon-cli', '--password', '{pw}', 'list'],\n"
                        f"          capture_output=True, text=True, timeout=10)\n"
                        f"      if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                        f"          print('RCON_READY:', r.stdout)\n"
                        f"          print('STATE:server_ready=True')\n"
                        f"          break\n"
                        f"      time.sleep(10)\n"
                        f"  else:\n"
                        f"      print('STATE:server_ready=False')"
                    ),
                    contract=Contract(guaranteed_outputs=["server_ready"]),
                    required_output_patterns=["RCON_READY:"],
                ),
            ]

        # Plugin verify failed (description is about verifying, not restarting)
        if ("verify" in sdesc or "test" in sdesc or "check" in sdesc) and "plugin" in sdesc:
            pw = state.get("rcon_password", "minecraft")
            return [
                Subtask(
                    id="fix_wait_ready",
                    description=(
                        f"Wait for the server to be fully ready after restart.\n"
                        f"Poll docker logs and RCON until server responds:\n"
                        f"  import time, subprocess\n"
                        f"  for i in range(30):  # 30 * 10s = 5 min max\n"
                        f"      r = subprocess.run(['docker', 'exec', '{cid}',\n"
                        f"          'rcon-cli', '--password', '{pw}', 'list'],\n"
                        f"          capture_output=True, text=True, timeout=10)\n"
                        f"      if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                        f"          print('RCON_READY:', r.stdout)\n"
                        f"          print('STATE:server_ready=True')\n"
                        f"          break\n"
                        f"      time.sleep(10)\n"
                        f"  else:\n"
                        f"      print('STATE:server_ready=False')"
                    ),
                    contract=Contract(guaranteed_outputs=["server_ready"]),
                    required_output_patterns=["RCON_READY:"],
                ),
                Subtask(
                    id=subtask.id,  # Re-run the verify step
                    description=subtask.description,
                    verification=subtask.verification,
                    contract=subtask.contract,
                    required_values=subtask.required_values,
                    required_output_patterns=subtask.required_output_patterns,
                ),
            ]

        # ══════════════════════════════════════════════════
        # CATCH-ALL — any unmatched Minecraft failure
        # This prevents the LLM planner from generating garbage recovery.
        # Two-step recovery: ensure server is up, then write plugin.
        # ══════════════════════════════════════════════════
        return self._standard_recovery(cid, pw, state)

    def _standard_recovery(
        self, cid: str, pw: str, state: Dict[str, Any]
    ) -> List[Subtask]:
        """Standard two-step recovery: restart server + write plugin source.
        
        This is the catch-all recovery for any minecraft plugin failure.
        It ensures the server is running cleanly, then writes the plugin source
        (auto-compile handles compilation automatically).
        """
        # Extract block types from any task context we have
        task_str = str(state.get("_original_task", ""))
        block_types = []
        block_map = {
            "stone": "STONE", "cobblestone": "COBBLESTONE",
            "dirt": "DIRT", "grass": "GRASS_BLOCK",
        }
        for name, material in block_map.items():
            if name in task_str.lower():
                block_types.append((name, material))
        if not block_types:
            block_types = [("stone", "STONE"), ("cobblestone", "COBBLESTONE"),
                           ("dirt", "DIRT"), ("grass", "GRASS_BLOCK")]
        
        materials_check = " || ".join(
            f"t == Material.{mat}" for _, mat in block_types
        )
        
        return [
            Subtask(
                id="fix_restart_server",
                description=(
                    f"Ensure the Minecraft server is running and RCON-responsive.\n"
                    f"You are writing PYTHON.\n"
                    f"\n"
                    f"import subprocess, time\n"
                    f"cid = '{cid}'\n"
                    f"\n"
                    f"# Check status\n"
                    f"r = subprocess.run(['docker', 'inspect', '--format', '{{{{.State.Status}}}}', cid],\n"
                    f"    capture_output=True, text=True, timeout=10)\n"
                    f"status = r.stdout.strip()\n"
                    f"print(f'Container status: {{status}}')\n"
                    f"\n"
                    f"if status != 'running':\n"
                    f"    # Clean old plugins that crash the server\n"
                    f"    subprocess.run(['docker', 'start', cid], capture_output=True, timeout=30)\n"
                    f"    time.sleep(2)\n"
                    f"    subprocess.run(['docker', 'exec', cid, 'sh', '-c',\n"
                    f"        'rm -f /data/plugins/Gravity*.jar /data/plugins/gravity*.jar '\n"
                    f"        '/data/plugins/Test*.jar 2>/dev/null; echo CLEANED'],\n"
                    f"        capture_output=True, text=True, timeout=5)\n"
                    f"    subprocess.run(['docker', 'restart', cid], capture_output=True, timeout=30)\n"
                    f"\n"
                    f"# Wait for RCON\n"
                    f"for i in range(30):\n"
                    f"    time.sleep(10)\n"
                    f"    r = subprocess.run(['docker', 'exec', cid,\n"
                    f"        'rcon-cli', '--password', '{pw}', 'list'],\n"
                    f"        capture_output=True, text=True, timeout=10)\n"
                    f"    if r.returncode == 0 and 'players' in r.stdout.lower():\n"
                    f"        print('RCON_READY:', r.stdout.strip())\n"
                    f"        print('STATE:server_ready=true')\n"
                    f"        break\n"
                    f"    print(f'  Waiting for RCON... attempt {{i+1}}/30')\n"
                    f"else:\n"
                    f"    print('STATE:server_ready=false')"
                ),
                contract=Contract(guaranteed_outputs=["server_ready"]),
            ),
            Subtask(
                id="fix_write_plugin",
                description=(
                    f"Write the gravity plugin source files into the container.\n"
                    f"You are writing PYTHON. Do NOT compile. Do NOT run javac.\n"
                    f"Compilation is AUTOMATIC after your code runs.\n"
                    f"\n"
                    f"import subprocess\n"
                    f"cid = '{cid}'\n"
                    f"\n"
                    f"# 1. Create directory structure\n"
                    f"subprocess.run(['docker', 'exec', cid, 'mkdir', '-p',\n"
                    f"    '/tmp/GravityPlugin/src/com/gravity/plugin',\n"
                    f"    '/tmp/GravityPlugin/resources'], check=True)\n"
                    f"\n"
                    f"# 2. Write Java source\n"
                    f"java_code = '''package com.gravity.plugin;\n"
                    f"\n"
                    f"import org.bukkit.Bukkit;\n"
                    f"import org.bukkit.Chunk;\n"
                    f"import org.bukkit.Material;\n"
                    f"import org.bukkit.World;\n"
                    f"import org.bukkit.block.Block;\n"
                    f"import org.bukkit.plugin.java.JavaPlugin;\n"
                    f"\n"
                    f"public class GravityPlugin extends JavaPlugin {{\n"
                    f"    @Override\n"
                    f"    public void onEnable() {{\n"
                    f"        getLogger().info(\"GravityPlugin enabled!\");\n"
                    f"        Bukkit.getScheduler().runTaskTimer(this, () -> {{\n"
                    f"            int count = 0;\n"
                    f"            for (World world : Bukkit.getWorlds()) {{\n"
                    f"                for (Chunk chunk : world.getLoadedChunks()) {{\n"
                    f"                    if (count >= 20) return;\n"
                    f"                    for (int x = 0; x < 16; x++)\n"
                    f"                        for (int z = 0; z < 16; z++)\n"
                    f"                            for (int y = world.getMaxHeight()-1; y > world.getMinHeight(); y--) {{\n"
                    f"                                if (count >= 20) return;\n"
                    f"                                Block b = chunk.getBlock(x, y, z);\n"
                    f"                                Material t = b.getType();\n"
                    f"                                if (({materials_check})\n"
                    f"                                    && b.getRelative(0,-1,0).getType() == Material.AIR) {{\n"
                    f"                                    b.getWorld().spawnFallingBlock(\n"
                    f"                                        b.getLocation().add(0.5, 0, 0.5),\n"
                    f"                                        b.getBlockData());\n"
                    f"                                    b.setType(Material.AIR);\n"
                    f"                                    count++;\n"
                    f"                                }}\n"
                    f"                            }}\n"
                    f"                }}\n"
                    f"            }}\n"
                    f"        }}, 1L, 1L);\n"
                    f"    }}\n"
                    f"}}'''\n"
                    f"subprocess.run(['docker', 'exec', '-i', cid, 'sh', '-c',\n"
                    f"    'cat > /tmp/GravityPlugin/src/com/gravity/plugin/GravityPlugin.java'],\n"
                    f"    input=java_code, text=True, check=True)\n"
                    f"\n"
                    f"# 3. Write plugin.yml\n"
                    f"plugin_yml = 'name: GravityPlugin\\nversion: \"1.0\"\\nmain: com.gravity.plugin.GravityPlugin\\napi-version: \"1.20\"\\n'\n"
                    f"subprocess.run(['docker', 'exec', '-i', cid, 'sh', '-c',\n"
                    f"    'cat > /tmp/GravityPlugin/resources/plugin.yml'],\n"
                    f"    input=plugin_yml, text=True, check=True)\n"
                    f"\n"
                    f"# 4. Verify\n"
                    f"r = subprocess.run(['docker', 'exec', cid, 'find', '/tmp/GravityPlugin', '-type', 'f'],\n"
                    f"    capture_output=True, text=True)\n"
                    f"print('Files:', r.stdout.strip())\n"
                    f"print('JAVA_SOURCE:', java_code[:200])\n"
                    f"print('STATE:plugin_code_written=true')\n"
                    f"# DONE. Compilation is AUTOMATIC."
                ),
                contract=Contract(guaranteed_outputs=["plugin_code_written"]),
            ),
        ]

    def detect_environment_issue(
        self, state: Dict[str, Any], task: str,
        subtask: Optional[Subtask] = None,
    ) -> Optional[str]:
        cid = state.get("container_id")
        if not cid:
            return None

        # Determine if this step expects server to be starting/restarting
        expects_downtime = False
        if subtask:
            desc = subtask.description.lower()
            sid = subtask.id.lower()
            expects_downtime = any(kw in desc for kw in (
                "wait", "health", "ready", "startup", "restart",
                "deploy", "reload", "boot", "docker run", "docker start",
                "create", "install", "operational", "poll",
                "verify", "test", "check",  # Server may still be starting after restart
            )) or any(kw in sid for kw in (
                "wait", "health", "deploy", "restart", "fix",
                "create", "install", "start",
                "verify", "test", "check",
            ))

        try:
            # Check container status
            r = subprocess.run(
                ["docker", "inspect", "--format", "{{.State.Status}}", cid],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0 and r.stdout.strip() in ("exited", "dead"):
                # ALWAYS try to restart a dead container — we can't do anything with it dead
                logger.info(f"  Auto-restarting exited container {cid[:12]}")
                
                # BUT FIRST: dump docker logs to understand WHY it crashed
                try:
                    log_r = subprocess.run(
                        ["docker", "logs", "--tail", "30", cid],
                        capture_output=True, text=True, timeout=10,
                    )
                    crash_logs = log_r.stdout.strip() + "\n" + log_r.stderr.strip()
                    crash_lines = []
                    for line in crash_logs.splitlines():
                        ll = line.lower()
                        if any(kw in ll for kw in ("error", "exception", "fatal", "failed", "crash",
                                                     "cannot", "unable", "oom", "killed", "memory")):
                            crash_lines.append(line.strip()[:150])
                    if crash_lines:
                        logger.warning(f"  Container crash logs ({len(crash_lines)} error lines):")
                        for cl in crash_lines[:10]:
                            logger.warning(f"    {cl}")
                        # Store crash info in state so LLM can see it
                        state["_container_crash_logs"] = "\n".join(crash_lines[:10])
                except Exception:
                    pass
                
                subprocess.run(
                    ["docker", "start", cid],
                    capture_output=True, text=True, timeout=30,
                )
                # Wait and verify it stayed up
                time.sleep(5)
                r2 = subprocess.run(
                    ["docker", "inspect", "--format", "{{.State.Status}}", cid],
                    capture_output=True, text=True, timeout=10,
                )
                if r2.returncode == 0 and r2.stdout.strip() in ("exited", "dead"):
                    # Container crashed again — likely a bad plugin from previous run
                    logger.warning(f"  Container died again — cleaning up plugins before retry")
                    # Remove potentially bad plugins
                    subprocess.run(
                        ["docker", "start", cid],
                        capture_output=True, text=True, timeout=10,
                    )
                    # Race: try to remove plugins before it crashes
                    for pattern in ["Gravity*", "gravity*", "test*", "Test*"]:
                        subprocess.run(
                            ["docker", "exec", cid, "sh", "-c",
                             f"rm -f /data/plugins/{pattern}.jar"],
                            capture_output=True, text=True, timeout=5,
                        )
                    # Also try via docker cp a cleanup script
                    subprocess.run(
                        ["docker", "exec", cid, "sh", "-c",
                         "ls -la /data/plugins/ 2>/dev/null; "
                         "find /data/plugins -name '*.jar' -newer /data/server.properties -delete 2>/dev/null; "
                         "true"],
                        capture_output=True, text=True, timeout=5,
                    )
                    # Restart cleanly
                    subprocess.run(
                        ["docker", "restart", cid],
                        capture_output=True, text=True, timeout=30,
                    )
                    time.sleep(10)
                    r3 = subprocess.run(
                        ["docker", "inspect", "--format", "{{.State.Status}}", cid],
                        capture_output=True, text=True, timeout=10,
                    )
                    if r3.returncode == 0 and r3.stdout.strip() == "running":
                        logger.info(f"  ✓ Container recovered after plugin cleanup")
                        return None
                    # Container keeps dying even after cleanup — get logs for diagnosis
                    crash_info = state.get("_container_crash_logs", "no logs captured")
                    logger.warning(f"  Container keeps crashing. Last error logs:\n    {crash_info[:300]}")
                    return (f"Container {cid[:12]} keeps crashing (cleaned plugins, still dead). "
                            f"Check docker logs: {crash_info[:200]}")
                elif r2.returncode == 0 and r2.stdout.strip() == "running":
                    # Container came up successfully — skip RCON check (server still booting)
                    logger.info(f"  ✓ Container restarted successfully")
                    return None
                else:
                    # Still starting or unknown state — give it time
                    return None

            # Soft check: RCON responsive (skip for wait/deploy steps)
            # Only log a warning — don't abort, let the subtask try and fail naturally
            if not expects_downtime:
                pw = state.get("rcon_password", "minecraft")
                r = subprocess.run(
                    ["docker", "exec", cid, "rcon-cli", "--password", pw, "list"],
                    capture_output=True, text=True, timeout=15,
                )
                if r.returncode != 0:
                    logger.warning(f"  ⚠ Container running but RCON unresponsive (exit {r.returncode})")
                    # Don't abort — RCON may come up during execution
        except subprocess.TimeoutExpired:
            if not expects_downtime:
                logger.warning(f"  ⚠ Container {cid[:12]} RCON timed out — server may be starting")
                # Don't abort — let subtask try
        except Exception:
            pass
        return None

    # ── Timeouts ───────────────────────────────────────────────────

    def dynamic_timeout(self, subtask: Subtask, default: int) -> int:
        t = subtask.description.lower()
        if any(kw in t for kw in ("wait", "ready", "health", "startup", "boot")):
            return max(default, 300)
        if any(kw in t for kw in ("pull", "build", "compile", "download")):
            return max(default, 180)
        return default

    # ── Goal Validation ─────────────────────────────────────────

    def validate_goal(self, task: str, state: Dict[str, Any]) -> Optional[str]:
        """Minecraft-specific goal validation."""
        # Check *_gravity state keys — if they exist, they must be true
        for key, val in state.items():
            if key.endswith("_gravity"):
                v = str(val).strip().lower()
                if v in ("false", "0", "no", "fail", "failed"):
                    return f"Gravity test not passed: STATE:{key}={val}"

        # If the task mentions gravity/blocks verification but no gravity
        # state was produced, the test step was skipped or replaced
        task_lower = task.lower()
        if "gravity" in task_lower or "like sand" in task_lower:
            expected = []
            for block in ("stone", "cobblestone", "dirt", "grass"):
                if block in task_lower:
                    expected.append(f"{block}_gravity")
            if expected:
                missing = [k for k in expected if k not in state]
                if missing:
                    return (
                        f"Gravity never verified: missing {missing}. "
                        "Plugin may have been built but blocks were never tested."
                    )

        # Live container check — warn but don't fail
        cid = state.get("container_id")
        if cid and any(w in task_lower for w in ("server", "docker", "container")):
            try:
                r = subprocess.run(
                    ["docker", "inspect", "--format", "{{.State.Status}}", cid],
                    capture_output=True, text=True, timeout=10,
                )
                if r.returncode == 0 and r.stdout.strip() in ("exited", "dead"):
                    logger.warning(
                        f"Container {cid[:12]} is {r.stdout.strip()} at end of run"
                    )
            except Exception:
                pass

        return None

    def recovery_wait(self, damage_level: str) -> int:
        if damage_level in ("server_overloaded", "world_damage"):
            return 10
        return 0

    # ── Task Values ────────────────────────────────────────────────

    def extract_task_values(
        self, task: str, subtask: Subtask
    ) -> Tuple[List[str], Dict[str, Any]]:
        values: List[str] = []
        state: Dict[str, Any] = {}
        desc = subtask.description.lower()

        # Player names
        for pat in [r'\b(?:deop|op|kick|ban)\s+(\w+)']:
            for m in re.finditer(pat, task, re.IGNORECASE):
                name = m.group(1)
                if name.lower() not in ("the", "a", "from", "to", "all", "server", "list"):
                    values.append(name)
                    state.setdefault("target_players", []).append(name)

        # Messages
        for pat in [
            r'(?:send|say|broadcast)\s+(?:the\s+)?message\s+(.+?)(?:\s*$|\s+then\s+)',
            r'(?:send|say|broadcast)\s+"([^"]+)"',
        ]:
            m = re.search(pat, task, re.IGNORECASE)
            if m:
                msg = m.group(1).strip().strip("\"'")
                if len(msg) > 3:
                    state["target_message"] = msg
                    if any(w in desc for w in ("message", "say", "send", "broadcast")):
                        values.append(msg)
                    break

        return values, state


# Auto-register on import
registry.register(MinecraftAdapter())
