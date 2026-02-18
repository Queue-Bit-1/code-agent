"""
Core data types for the agent framework.

All types are domain-agnostic. Domain-specific behavior is injected
via the DomainAdapter interface (see domains/base.py).
"""
from enum import Enum
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any


# ── Enums ──────────────────────────────────────────────────────────

class Phase(str, Enum):
    DISCOVERY = "discovery"
    PLANNING = "planning"
    CODING = "coding"
    EXECUTING = "executing"
    REVIEWING = "reviewing"
    SUCCESS = "success"
    FAILED = "failed"


class Verdict(str, Enum):
    PASS = "pass"
    FAIL_EXIT_CODE = "fail_exit_code"
    FAIL_PLACEHOLDER = "fail_placeholder"
    FAIL_OUTPUT = "fail_output"
    FAIL_CONTRACT = "fail_contract"
    FAIL_MISSING_VALUE = "fail_missing_value"
    FAIL_SYNTAX = "fail_syntax"
    FAIL_INTERACTIVE = "fail_interactive"
    FAIL_LANGUAGE = "fail_language"


# ── Discovery ──────────────────────────────────────────────────────

@dataclass
class DiscoveryCommand:
    """A command to run during environment discovery."""
    cmd: List[str]
    description: str
    state_key: Optional[str] = None          # If set, stdout → state[key]
    parse_fn: Optional[str] = None           # Name of parser in domain adapter
    timeout: int = 30
    run_inside_container: Optional[str] = None  # Container ID prefix

    @property
    def display(self) -> str:
        return " ".join(self.cmd)


@dataclass
class ToolCapability:
    """A discovered tool available in the environment."""
    name: str
    category: str
    location: str
    usage_pattern: str
    examples: List[str] = field(default_factory=list)
    values: Dict[str, str] = field(default_factory=dict)


@dataclass
class DiscoveryResult:
    """Aggregated result of environment discovery."""
    state: Dict[str, Any] = field(default_factory=dict)
    tools: List[ToolCapability] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    commands_run: List[str] = field(default_factory=list)
    raw_outputs: Dict[str, str] = field(default_factory=dict)


# ── Contracts & Subtasks ───────────────────────────────────────────

@dataclass
class Contract:
    """What a subtask needs and must produce."""
    required_inputs: List[str] = field(default_factory=list)
    guaranteed_outputs: List[str] = field(default_factory=list)


@dataclass
class Subtask:
    id: str
    description: str
    verification: List[str] = field(default_factory=list)
    contract: Contract = field(default_factory=Contract)
    required_values: List[str] = field(default_factory=list)
    # Strings that MUST appear in stdout for the task to pass.
    # Unlike required_values (checked in code), these are checked in OUTPUT.
    # This prevents the LLM from lying about results.
    required_output_patterns: List[str] = field(default_factory=list)


@dataclass
class Decomposition:
    subtasks: List[Subtask]
    rationale: str = ""

    @property
    def order(self) -> List[str]:
        return [s.id for s in self.subtasks]


# ── Code Generation ────────────────────────────────────────────────

@dataclass
class FixInstruction:
    """Actionable feedback from the review analyzer to the coder."""
    diagnosis: str          # Root cause of the failure
    fix: str                # Specific instructions for the coder
    priority: str = "high"  # "high" = must follow, "medium" = suggested
    code_snippet: str = ""  # Example fix code if applicable

    def __str__(self):
        s = f"[{self.priority.upper()}] {self.diagnosis}\n  FIX: {self.fix}"
        if self.code_snippet:
            s += f"\n  EXAMPLE:\n{self.code_snippet}"
        return s


@dataclass
class FixPlan:
    """Output of the FixPlanner — structural corrections between review and coder.

    Unlike FixInstructions (text hints the LLM can ignore), a FixPlan
    produces concrete mutations that change what the coder sees:
    - state_patches: keys to set/delete in accumulated state
    - amended_task: replaces the subtask description
    - fix_instructions: prioritized hints for the coder
    - cleanup_commands: shell commands run BEFORE next attempt (e.g. remove bad plugin)
    - damage_level: severity of what went wrong ("none", "server_overloaded", "world_damage")
    """
    diagnosis: str
    state_patches: Dict[str, Any] = field(default_factory=dict)
    amended_task: Optional[str] = None
    fix_instructions: List[FixInstruction] = field(default_factory=list)
    cleanup_commands: List[str] = field(default_factory=list)
    damage_level: str = "none"

    @property
    def has_mutations(self) -> bool:
        return bool(self.state_patches) or self.amended_task is not None or bool(self.fix_instructions)


@dataclass
class CodeRequest:
    task: str
    original_task: str
    state: Dict[str, Any]
    tools: List[ToolCapability]
    required_values: List[str]
    guaranteed_outputs: List[str]
    previous_errors: List[str]
    attempt: int
    timeout_budget: int = 60
    domain_guidance: str = ""
    fix_instructions: List[FixInstruction] = field(default_factory=list)
    approach_history: str = ""  # Formatted history of previous attempts


@dataclass
class CodeResult:
    code: str
    approach: str = ""
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.error is None


# ── Execution ──────────────────────────────────────────────────────

@dataclass
class ExecResult:
    stdout: str
    stderr: str
    exit_code: int
    elapsed: float
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    @property
    def combined(self) -> str:
        return f"{self.stdout}\n{self.stderr}".strip()


# ── Review ─────────────────────────────────────────────────────────

@dataclass
class ReviewResult:
    verdict: Verdict
    reason: str
    state_produced: Dict[str, Any] = field(default_factory=dict)
    issues: List[str] = field(default_factory=list)
    suggestions: List[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.verdict == Verdict.PASS


# ── Workflow State ─────────────────────────────────────────────────

@dataclass
class SubtaskState:
    subtask: Subtask
    phase: Phase = Phase.DISCOVERY
    code: Optional[str] = None
    output: Optional[str] = None
    exit_code: Optional[int] = None
    attempts: int = 0
    errors: List[str] = field(default_factory=list)
    produced_state: Dict[str, Any] = field(default_factory=dict)
    success: bool = False


@dataclass
class ApproachRecord:
    """Record of a tried approach and its outcome — fed to planner/coder as memory."""
    subtask_id: str
    attempt: int
    approach_summary: str  # Brief description of what was tried
    outcome: str  # "pass", "fail_exit_code", "fail_output", "server_crash", etc.
    error_snippet: str = ""  # Key error text (truncated)
    damage: str = ""  # "none", "server_overloaded", "world_damage", "plugin_broken"


@dataclass
class WorkflowState:
    task: str
    phase: Phase = Phase.PLANNING
    decomposition: Optional[Decomposition] = None
    subtask_states: Dict[str, SubtaskState] = field(default_factory=dict)
    execution_order: List[str] = field(default_factory=list)
    completed: List[str] = field(default_factory=list)
    current: Optional[str] = None
    state: Dict[str, Any] = field(default_factory=dict)
    tools: List[ToolCapability] = field(default_factory=list)
    success: bool = False
    approach_history: List[ApproachRecord] = field(default_factory=list)

    def history_for(self, subtask_id: str) -> List[ApproachRecord]:
        """Get approach history for a specific subtask."""
        return [a for a in self.approach_history if a.subtask_id == subtask_id]

    def format_history(self, subtask_id: Optional[str] = None) -> str:
        """Format approach history as text for coder/planner context."""
        records = self.history_for(subtask_id) if subtask_id else self.approach_history
        if not records:
            return ""
        lines = ["PREVIOUS ATTEMPTS (do NOT repeat failed approaches):"]
        for r in records[-5:]:  # Last 5 attempts max
            damage_note = f" [DAMAGE: {r.damage}]" if r.damage and r.damage != "none" else ""
            lines.append(
                f"  Attempt {r.attempt} ({r.subtask_id}): {r.approach_summary} "
                f"→ {r.outcome}{damage_note}"
            )
            if r.error_snippet:
                lines.append(f"    Error: {r.error_snippet[:120]}")
        return "\n".join(lines)
