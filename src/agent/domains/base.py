"""
Domain Adapter Interface

This is the central abstraction that separates domain-specific knowledge
from the general agent framework. Each domain (Minecraft, Kubernetes,
database management, etc.) implements this interface.

The framework calls these hooks at well-defined points in the workflow:

  1. detect()           - Can this adapter handle the given task?
  2. discovery_commands() - What commands should we run to learn the environment?
  3. parse_discovery()   - Interpret discovery command outputs into state.
  4. planning_context()  - Domain knowledge to inject into the planner prompt.
  5. coding_guidance()   - Domain tips to inject into the coder prompt.
  6. output_validators()  - Extra output patterns that indicate failure.
  7. safe_output_patterns() - Output patterns that look bad but are actually OK.
  8. extract_state()     - Domain-specific state extraction from output.
  9. recovery_hints()    - When a subtask fails, suggest domain-specific recovery.
  10. inject_tools()     - Write helper scripts/tools into the environment.
  11. dynamic_timeout()  - Suggest execution timeout based on subtask content.

To add a new domain: create a subclass and register it in domains/__init__.py.
"""
from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional, Tuple

from agent.core.types import (
    DiscoveryCommand, ToolCapability, Subtask, DiscoveryResult,
    FixInstruction, FixPlan, Contract
)


class DomainAdapter(ABC):
    """Base class for domain-specific knowledge adapters."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable domain name (e.g. 'minecraft', 'kubernetes')."""

    @abstractmethod
    def detect(self, task: str) -> float:
        """Return confidence 0.0-1.0 that this adapter handles the task.

        The registry picks the adapter with the highest score.
        Return 0.0 if the task is definitely not in your domain.
        """

    # ── Planning ────────────────────────────────────────────────────

    def domain_plan(
        self, task: str, state: Dict[str, Any]
    ) -> Optional[List[Subtask]]:
        """Return a deterministic plan for known task patterns.

        If this returns a list of Subtasks, the planner will use them
        directly instead of asking the LLM. Return None to fall through
        to LLM-based planning.

        Use this for well-known task patterns where the LLM planner
        consistently produces bad plans (e.g. unnecessary steps,
        ignoring domain context).
        """
        return None

    # ── Discovery ──────────────────────────────────────────────────

    def discovery_commands(
        self, task: str, subtask: Subtask, state: Dict[str, Any]
    ) -> List[DiscoveryCommand]:
        """Return commands to run for environment discovery.

        Called before each subtask. Return an empty list if no
        domain-specific discovery is needed.
        """
        return []

    def parse_discovery(
        self,
        cmd: DiscoveryCommand,
        stdout: str,
        stderr: str,
        exit_code: int,
        state: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Parse the output of a discovery command into state updates.

        Default: if cmd.state_key is set, store stdout.strip() under it.
        Override for structured parsing (e.g. docker ps output → container list).
        """
        if cmd.state_key and exit_code == 0 and stdout.strip():
            return {cmd.state_key: stdout.strip()}
        return {}

    def inject_tools(
        self, state: Dict[str, Any], subtask: Optional[Subtask] = None
    ) -> Tuple[Dict[str, Any], List[ToolCapability]]:
        """Write helper scripts/tools into the environment and register them.

        Returns (state_updates, new_tools).
        Called after discovery, before coding.
        subtask is provided so adapters can decide which tools are relevant.
        """
        return {}, []

    # ── Planning ───────────────────────────────────────────────────

    def planning_context(self, task: str, state: Dict[str, Any]) -> str:
        """Domain knowledge to add to the planner's system prompt.

        Return empty string if none needed.
        """
        return ""

    # ── Coding ─────────────────────────────────────────────────────

    def coding_guidance(
        self, task: str, subtask: Subtask, state: Dict[str, Any]
    ) -> str:
        """Domain tips to inject into the coder prompt.

        Return empty string if none needed.
        """
        return ""

    # ── Review ─────────────────────────────────────────────────────

    def output_validators(self) -> List[Tuple[str, str]]:
        """Extra (regex_pattern, description) pairs that indicate failure.

        These are added to the reviewer's negative output patterns.
        """
        return []

    def safe_output_patterns(self, subtask: Subtask) -> List[str]:
        """Regex patterns that look like failures but are actually fine.

        E.g. in a verification subtask, "not found" might be the expected
        result rather than an error.
        """
        return []

    def extract_state(
        self, output: str, subtask: Subtask, state: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Extract domain-specific state from execution output.

        Called after the generic STATE:key=value extraction.
        """
        return {}

    # ── Recovery ───────────────────────────────────────────────────

    def recovery_hints(
        self, subtask: Subtask, errors: List[str], state: Dict[str, Any]
    ) -> Optional[List[Subtask]]:
        """Suggest domain-specific recovery subtasks.

        Return None to fall through to generic recovery.
        """
        return None

    def detect_environment_issue(
        self, state: Dict[str, Any], task: str,
        subtask: Optional[Subtask] = None,
    ) -> Optional[str]:
        """Check for domain-specific environment issues.

        Return a description of the issue, or None if everything is OK.
        Called before each subtask's coding phase.

        Subtask is passed so implementations can skip checks for steps
        whose purpose is to wait for the environment (e.g. wait_healthy).
        """
        return None

    # ── Timeouts ───────────────────────────────────────────────────

    def dynamic_timeout(self, subtask: Subtask, default: int) -> int:
        """Suggest a timeout for this subtask. Return default if no opinion."""
        return default

    # ── Error Analysis ────────────────────────────────────────────

    def analyze_error(
        self, error_text: str, code: str, subtask: Subtask,
        state: Dict[str, Any],
    ) -> List[FixInstruction]:
        """Produce domain-specific fix instructions for a failed attempt.

        Called by ReviewAnalyzer after generic pattern matching.
        Return actionable instructions that tell the coder exactly
        what to change.
        """
        return []

    def plan_fix(
        self, error_text: str, code: str, subtask: Subtask,
        state: Dict[str, Any],
    ) -> Optional[FixPlan]:
        """Produce a domain-specific fix plan with state mutations.

        Called by FixPlanner after generic rule matching.
        Return a FixPlan with state_patches (keys to set/clear),
        amended_task (rewritten subtask), and fix_instructions.
        Return None to use only the generic plan.
        """
        return None

    # ── Post-Execution Hook ─────────────────────────────────────

    def post_execute(
        self, exec_result: 'ExecResult', subtask: Subtask,
        state: Dict[str, Any], code: str,
    ) -> 'ExecResult':
        """Hook called after code execution, before review.

        Domains can use this to auto-run build tools, validate artifacts,
        or augment the execution result. Returns a (possibly modified)
        ExecResult. Default: pass through unchanged.
        """
        return exec_result

    # ── Task Value Extraction ──────────────────────────────────────

    def extract_task_values(
        self, task: str, subtask: Subtask
    ) -> Tuple[List[str], Dict[str, Any]]:
        """Extract domain-specific values from the task text.

        Returns (required_values, state_updates).
        required_values: strings that MUST appear in generated code.
        state_updates: key-value pairs to add to accumulated state.
        """
        return [], {}

    # ── Goal Validation ────────────────────────────────────────────

    def validate_goal(
        self, task: str, state: Dict[str, Any]
    ) -> Optional[str]:
        """Check domain-specific goal completion after all subtasks pass.

        Return a description of why the goal was NOT met, or None if OK.
        Called by the orchestrator after all subtasks complete.
        """
        return None

    # ── Recovery Timing ────────────────────────────────────────────

    def recovery_wait(self, damage_level: str) -> int:
        """Seconds to wait after detecting damage before retrying.

        Default: 0 (no wait). Override for domains where the
        environment needs time to recover (e.g. server restart).
        """
        return 0


class NullDomain(DomainAdapter):
    """Fallback adapter when no domain matches. Provides no guidance."""

    @property
    def name(self) -> str:
        return "generic"

    def detect(self, task: str) -> float:
        return 0.01  # Always available as lowest-priority fallback
