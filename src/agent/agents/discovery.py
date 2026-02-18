"""
Discovery Agent

Runs environment discovery commands before each subtask.
Domain-specific commands come from the DomainAdapter;
this module handles execution, caching, and state assembly.
"""
import subprocess
import logging
from typing import Dict, Any, List, Optional, Tuple

from agent.core.types import DiscoveryCommand, DiscoveryResult, Subtask, ToolCapability
from agent.domains.base import DomainAdapter

logger = logging.getLogger(__name__)


class DiscoveryAgent:
    """Executes discovery commands and assembles environment state."""

    def __init__(self, domain: DomainAdapter, timeout: int = 30):
        self.domain = domain
        self.timeout = timeout
        self._cache: Dict[str, Tuple[str, int]] = {}

    def discover(
        self, subtask: Subtask, state: Dict[str, Any], original_task: str
    ) -> DiscoveryResult:
        """Run discovery for a subtask. Merges with existing state."""
        result = DiscoveryResult(state=dict(state))

        # Get domain-specific commands
        commands = self.domain.discovery_commands(original_task, subtask, state)

        for cmd in commands:
            stdout, stderr, rc = self._run(cmd.cmd, cmd.timeout)
            result.commands_run.append(cmd.display)
            result.raw_outputs[cmd.display] = f"{stdout}\n{stderr}".strip()

            # Let domain parse the output
            updates = self.domain.parse_discovery(cmd, stdout, stderr, rc, result.state)
            result.state.update(updates)

        # Inject tools (build scripts, etc.) — subtask passed so adapter
        # can decide which tools are relevant (e.g. skip build tools for non-plugin tasks)
        tool_updates, tools = self.domain.inject_tools(result.state, subtask)
        result.state.update(tool_updates)
        result.tools.extend(tools)

        # Extract task-specific values
        values, val_state = self.domain.extract_task_values(original_task, subtask)
        result.state.update(val_state)
        if values:
            subtask.required_values = list(set(subtask.required_values + values))

        # Check for environment issues
        issue = self.domain.detect_environment_issue(result.state, original_task)
        if issue:
            result.warnings.append(issue)

        self._log_result(result)
        return result

    def clear_cache(self):
        self._cache.clear()

    def _run(self, cmd: List[str], timeout: int = 0) -> Tuple[str, str, int]:
        key = " ".join(cmd)
        if key in self._cache:
            out, rc = self._cache[key]
            return out, "", rc
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=timeout or self.timeout,
            )
            self._cache[key] = (proc.stdout, proc.returncode)
            return proc.stdout, proc.stderr, proc.returncode
        except subprocess.TimeoutExpired:
            return "", "Timed out", -1
        except FileNotFoundError:
            return "", f"Not found: {cmd[0]}", 127
        except Exception as e:
            return "", str(e), -1

    @staticmethod
    def _log_result(result: DiscoveryResult):
        n = len(result.state)
        t = len(result.tools)
        if n:
            logger.info(f"  Discovery: {n} state values, {t} tools")
        for w in result.warnings:
            logger.warning(f"  ⚠ {w}")
