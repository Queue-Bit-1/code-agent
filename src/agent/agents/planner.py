"""
Planner Agent

Decomposes a task into contract-enforced subtasks.
Domain knowledge is injected via the DomainAdapter, not hardcoded.
"""
import dspy
import re
import json
import logging
from typing import Dict, Any, List, Optional

from agent.core.types import Subtask, Contract, Decomposition
from agent.core.llm import use_lm
from agent.domains.base import DomainAdapter

logger = logging.getLogger(__name__)


class DecomposeSignature(dspy.Signature):
    """Decompose a task into subtasks with contracts.

    Each subtask MUST specify:
    - required_inputs: state keys needed from prior steps
    - guaranteed_outputs: state keys this MUST produce (as STATE:key=value prints)
    - verification: how to verify success

    RULES:
    1. Check already_known_state FIRST — skip subtasks for things already discovered.
    2. Action subtasks MUST use state from discovery.
    3. One action per subtask. Keep focused.
    4. Include EXACT values from the task in relevant subtask descriptions.
    5. guaranteed_outputs: simple snake_case KEY NAMES ONLY (no values like "key=true").
    """
    task: str = dspy.InputField()
    already_known_state: str = dspy.InputField(
        desc="State already discovered — do NOT create subtasks for these."
    )
    domain_context: str = dspy.InputField(
        desc="Domain-specific knowledge and constraints."
    )
    decomposition: str = dspy.OutputField(
        desc='JSON array: [{id, description, required_inputs:[], guaranteed_outputs:[], verification:[]}]'
    )


class RecoverySignature(dspy.Signature):
    """Create recovery tasks for a failed subtask.

    RULES:
    1. Create ACTION tasks, not diagnostic tasks.
    2. If error is 'missing STATE output', retry with explicit STATE:key=value requirement.
    3. Don't repeat what's in accumulated_state.
    """
    failed_task: str = dspy.InputField()
    errors: str = dspy.InputField()
    accumulated_state: str = dspy.InputField()
    analysis: str = dspy.OutputField(desc="Root cause of failure")
    recovery_tasks: str = dspy.OutputField(desc="JSON array of recovery subtasks")


class PlannerAgent:
    """Decomposes tasks into subtasks. Domain-agnostic core."""

    def __init__(self, domain: DomainAdapter, lm_role: str = "planner"):
        self.domain = domain
        self._lm_role = lm_role
        self._decompose = dspy.ChainOfThought(DecomposeSignature)
        self._recover = dspy.ChainOfThought(RecoverySignature)

    def decompose(self, task: str, state: Dict[str, Any] = None) -> Decomposition:
        state = state or {}

        # Domain-driven plan takes priority — it knows better than the LLM
        # for well-understood task patterns
        domain_subtasks = self.domain.domain_plan(task, state)
        if domain_subtasks:
            logger.info("Using domain-driven plan (bypassing LLM planner)")
            subtasks = domain_subtasks
        else:
            # Fall through to LLM for unknown task patterns
            subtasks = self._llm_decompose(task, state)

        # Filter already-satisfied subtasks
        subtasks = self._filter_satisfied(subtasks, state)

        # Inject required values from task
        for st in subtasks:
            vals, _ = self.domain.extract_task_values(task, st)
            st.required_values = list(set(st.required_values + vals))

        # Sanitize output keys
        for st in subtasks:
            st.contract.guaranteed_outputs = _sanitize_keys(st.contract.guaranteed_outputs)

        logger.info(f"Plan: {len(subtasks)} steps")
        for i, st in enumerate(subtasks):
            logger.info(f"  {i+1}. {st.description[:80]}")
            if st.contract.guaranteed_outputs:
                logger.info(f"     → produces: {st.contract.guaranteed_outputs}")

        return Decomposition(subtasks=subtasks, rationale="Task decomposed with contracts")

    def recover(
        self, failed: Subtask, errors: List[str], state: Dict[str, Any]
    ) -> Optional[List[Subtask]]:
        """Generate recovery subtasks for a failure."""
        errors_text = "\n".join(errors[-5:])

        # Domain-specific recovery FIRST — it knows what to do better than
        # a generic "retry with STATE hint" for things like plugin compilation
        domain_recovery = self.domain.recovery_hints(failed, errors, state)
        if domain_recovery:
            return domain_recovery

        # Contract violation (missing STATE output) — generic retry
        if "contract" in errors_text.lower() or "missing output" in errors_text.lower():
            return self._retry_with_state_hint(failed, errors)

        # State failure (e.g. plugin_compiled=False) — retry with error context
        if "indicates failure" in errors_text.lower():
            return self._retry_with_error_context(failed, errors)

        # LLM-based recovery
        try:
            with use_lm(self._lm_role):
                resp = self._recover(
                    failed_task=failed.description,
                    errors=errors_text,
                    accumulated_state=str(state),
                )
            tasks = _parse_subtask_json(resp.recovery_tasks, prefix="fix")
            if tasks:
                return tasks
        except Exception as e:
            logger.warning(f"LLM recovery failed: {e}")

        # Last resort: retry with errors appended
        return self._retry_with_error_context(failed, errors)

    @staticmethod
    def _retry_with_error_context(failed: Subtask, errors: List[str]) -> List[Subtask]:
        """Retry a failed subtask with previous errors included as context."""
        error_summary = "\n".join(f"  - {e[:120]}" for e in errors[-3:])
        return [Subtask(
            id="fix_retry",
            description=(
                f"{failed.description}\n\n"
                f"⚠ PREVIOUS ATTEMPTS FAILED:\n{error_summary}\n"
                f"You MUST take a DIFFERENT approach. Print ALL command output including errors."
            ),
            verification=failed.verification,
            contract=failed.contract,
            required_values=failed.required_values,
            required_output_patterns=failed.required_output_patterns,
        )]

    # ── Internal ───────────────────────────────────────────────────

    def _llm_decompose(self, task: str, state: Dict[str, Any]) -> List[Subtask]:
        known = "Nothing discovered yet."
        if state:
            lines = ["Already known (skip these):"]
            for k, v in state.items():
                lines.append(f"  {k} = {str(v)[:80]}")
            known = "\n".join(lines)

        domain_ctx = self.domain.planning_context(task, state) or "No domain-specific context."

        try:
            with use_lm(self._lm_role):
                resp = self._decompose(
                    task=task,
                    already_known_state=known,
                    domain_context=domain_ctx,
                )
            subtasks = _parse_subtask_json(resp.decomposition)
            if subtasks:
                return subtasks
        except Exception as e:
            logger.warning(f"LLM decomposition failed: {e}")

        # Fallback: single-step
        return [Subtask(
            id="step_1", description=task,
            verification=["Task completed"],
            contract=Contract(),
        )]

    def _filter_satisfied(
        self, subtasks: List[Subtask], state: Dict[str, Any]
    ) -> List[Subtask]:
        if not state:
            return subtasks
        filtered = []
        for st in subtasks:
            outputs = st.contract.guaranteed_outputs
            if outputs and all(k in state for k in outputs):
                logger.info(f"  Skipping '{st.description[:50]}' — outputs already in state")
                continue
            filtered.append(st)
        return filtered or subtasks[-1:]

    @staticmethod
    def _retry_with_state_hint(failed: Subtask, errors: List[str]) -> List[Subtask]:
        missing = []
        for err in errors:
            m = re.search(r"missing.*?:\s*\[([^\]]+)\]", err)
            if m:
                missing.extend(k.strip().strip("'\"") for k in m.group(1).split(","))
        hint = " and ".join(f"STATE:{k}=<value>" for k in missing) if missing else "STATE:key=value for all outputs"
        return [Subtask(
            id="fix_state",
            description=f"{failed.description}\nIMPORTANT: You MUST print {hint} in your output.",
            verification=failed.verification,
            contract=failed.contract,
            required_values=failed.required_values,
        )]


# ── Helpers ────────────────────────────────────────────────────────

def _parse_subtask_json(raw: str, prefix: str = "step") -> List[Subtask]:
    m = re.search(r'\[.*\]', raw, re.DOTALL)
    if not m:
        return []
    try:
        items = json.loads(m.group())
    except json.JSONDecodeError:
        return []

    subtasks = []
    for i, item in enumerate(items):
        if isinstance(item, str):
            item = {"description": item}
        if not isinstance(item, dict) or not item.get("description"):
            continue
        subtasks.append(Subtask(
            id=str(item.get("id", f"{prefix}_{i+1}")),
            description=item["description"],
            verification=_as_list(item.get("verification", item.get("verification_criteria", []))),
            contract=Contract(
                required_inputs=item.get("required_inputs", []),
                guaranteed_outputs=_sanitize_keys(item.get("guaranteed_outputs", [])),
            ),
        ))
    return subtasks


def _as_list(v) -> list:
    if isinstance(v, str):
        return [v]
    return list(v) if v else []


def _sanitize_keys(keys: List[str]) -> List[str]:
    """Strip =value suffixes from output keys (LLMs often produce 'key=true')."""
    clean = []
    for k in keys:
        k = str(k).split("=")[0].strip()
        if re.match(r'^[a-zA-Z_]\w*$', k) and k not in clean:
            clean.append(k)
    return clean
