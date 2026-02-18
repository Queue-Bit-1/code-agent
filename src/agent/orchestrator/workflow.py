"""
Orchestrator — Discovery-First Workflow Engine

Pipeline per subtask:
  DISCOVER → CODE → EXECUTE → REVIEW

State flows forward: each subtask's outputs become the next subtask's inputs.
Domain-specific behavior is injected entirely via the DomainAdapter.
"""
import re
import time
import logging
import subprocess
from typing import Dict, List, Optional

from agent.core.types import (
    WorkflowState, SubtaskState, Phase, Verdict,
    CodeRequest, Subtask, Contract, ApproachRecord,
    ReviewResult,
)
from agent.core.config import Config
from agent.core.llm import configure
from agent.agents.discovery import DiscoveryAgent
from agent.agents.planner import PlannerAgent
from agent.agents.coder import CoderAgent
from agent.executor.local import execute as run_code
from agent.reviewer.reviewer import Reviewer
from agent.reviewer.fix_planner import FixPlanner, apply_state_patches
from agent.domains.base import DomainAdapter
from agent.domains import registry

logger = logging.getLogger(__name__)


def _norm_error(e: str) -> str:
    n = re.sub(r'[a-f0-9]{12,}', '<ID>', e.lower())
    return re.sub(r'\s+', ' ', n).strip()[:200]


def _summarize_code(code: str) -> str:
    """Extract a brief summary of what the code does for approach history."""
    lines = code.strip().split('\n')
    key_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('#') and len(stripped) > 5:
            key_lines.append(stripped[2:])
        elif 'subprocess.run' in stripped:
            key_lines.append('runs subprocess')
        elif 'docker exec' in stripped:
            key_lines.append('docker exec')
        elif 'javac' in stripped:
            key_lines.append('compiles java')
        elif 'rcon-cli' in stripped:
            key_lines.append('RCON command')
    return "; ".join(key_lines[:3]) if key_lines else f"({len(lines)} lines)"


class Orchestrator:
    """Runs the full agent workflow. Domain-agnostic core."""

    def __init__(self, config: Config, domain: Optional[DomainAdapter] = None):
        self.cfg = config
        configure(config.llm)

        # Domain is set lazily (after seeing the task) unless provided
        self._domain = domain
        self._planner: Optional[PlannerAgent] = None
        self._coder: Optional[CoderAgent] = None
        self._discovery: Optional[DiscoveryAgent] = None
        self._reviewer: Optional[Reviewer] = None
        self._fix_planner: Optional[FixPlanner] = None
        self._recovery_count = 0

    def _init_agents(self, domain: DomainAdapter):
        self._domain = domain
        self._planner = PlannerAgent(domain, lm_role="planner")
        self._coder = CoderAgent(domain, lm_role="coder")
        self._discovery = DiscoveryAgent(domain, timeout=self.cfg.discovery_timeout)
        self._reviewer = Reviewer(domain)
        self._fix_planner = FixPlanner(domain)

    def run(self, task: str) -> WorkflowState:
        """Main entry point."""
        # Detect domain from task
        domain = self._domain or registry.detect(task)
        self._init_agents(domain)

        ws = WorkflowState(task=task, phase=Phase.DISCOVERY)
        ws.state["_original_task"] = task  # For domain recovery to reference
        self._recovery_count = 0
        limits = self.cfg.limits

        # ── Phase 0: Initial Discovery ─────────────────────────────
        logger.info("═" * 50)
        logger.info("PHASE 0: INITIAL DISCOVERY")
        logger.info("═" * 50)

        seed = Subtask(id="_init", description=task, contract=Contract())
        disc = self._discovery.discover(seed, {}, task)
        ws.state.update(disc.state)
        ws.tools.extend(disc.tools)

        # ── Phase 1: Planning ──────────────────────────────────────
        logger.info("═" * 50)
        logger.info("PLANNING")
        logger.info("═" * 50)

        decomp = self._planner.decompose(task, state=ws.state)
        ws.decomposition = decomp
        ws.execution_order = list(decomp.order)
        for st in decomp.subtasks:
            ws.subtask_states[st.id] = SubtaskState(subtask=st)

        # ── Phase 2: Execute ───────────────────────────────────────
        return self._execute_all(ws)

    # ── Execution Loop ─────────────────────────────────────────────

    def _execute_all(self, ws: WorkflowState) -> WorkflowState:
        limits = self.cfg.limits
        i = 0
        while i < len(ws.execution_order):
            if len(ws.completed) > limits.max_subtasks:
                logger.error(f"Max subtasks ({limits.max_subtasks}) reached")
                ws.phase = Phase.FAILED
                return ws

            sid = ws.execution_order[i]
            ss = ws.subtask_states[sid]
            ws.current = sid

            logger.info("═" * 50)
            logger.info(f"SUBTASK {i+1}/{len(ws.execution_order)}: {sid}")
            logger.info(f"  {ss.subtask.description[:80]}")
            logger.info("═" * 50)

            ok = self._run_subtask(ss, ws)

            if ok:
                ss.phase = Phase.SUCCESS
                ss.success = True
                ws.state.update(ss.produced_state)
                ws.completed.append(sid)
                i += 1
            else:
                logger.warning(f"Subtask {sid} failed after {ss.attempts} attempts")
                if self._recovery_count >= limits.max_recovery:
                    ws.phase = Phase.FAILED
                    return ws

                recovery = self._planner.recover(ss.subtask, ss.errors, ws.state)
                if recovery:
                    self._recovery_count += 1
                    ws.execution_order.pop(i)
                    for rt in reversed(recovery):
                        ws.execution_order.insert(i, rt.id)
                        ws.subtask_states[rt.id] = SubtaskState(subtask=rt)
                else:
                    ws.phase = Phase.FAILED
                    return ws

        # Final validation
        issue = self._validate_goal(ws)
        if issue:
            logger.warning(f"Goal not achieved: {issue}")
            ws.phase = Phase.FAILED
        else:
            ws.phase = Phase.SUCCESS
            ws.success = True

        ws.current = None
        return ws

    # ── Single Subtask Pipeline ────────────────────────────────────

    def _run_subtask(self, ss: SubtaskState, ws: WorkflowState) -> bool:
        limits = self.cfg.limits
        max_attempts = limits.total_max
        error_counts: Dict[str, int] = {}
        fix_instructions = []  # Accumulated from analyzer
        original_description = ss.subtask.description  # Preserve original
        self._coder.reset()
        self._discovery.clear_cache()

        while ss.attempts < max_attempts:
            ss.attempts += 1
            attempt = ss.attempts

            # 1. Discover
            logger.info(f"  ── DISCOVER (attempt {attempt}/{max_attempts}) ──")
            ss.phase = Phase.DISCOVERY
            disc = self._discovery.discover(ss.subtask, ws.state, ws.task)
            ws.state.update(disc.state)

            # Check environment (soft-only, never aborts)
            issue = self._domain.detect_environment_issue(ws.state, ws.task, ss.subtask)
            if issue:
                logger.warning(f"  ⚠ Environment: {issue}")
                # Container issues are never fatal — auto-restart handled by domain,
                # subtask will fail naturally if container is still down, triggering recovery.
                if "RCON unresponsive" in issue or "timed out" in issue:
                    ws.state["_server_starting"] = True

            # 2. Code
            logger.info(f"  ── CODE (attempt {attempt}/{max_attempts}) ──")
            ss.phase = Phase.CODING
            timeout = self._domain.dynamic_timeout(ss.subtask, self.cfg.exec_timeout)
            guidance = self._domain.coding_guidance(ws.task, ss.subtask, ws.state)

            req = CodeRequest(
                task=ss.subtask.description,
                original_task=ws.task,
                state=ws.state,
                tools=disc.tools or ws.tools,
                required_values=ss.subtask.required_values,
                guaranteed_outputs=ss.subtask.contract.guaranteed_outputs,
                previous_errors=ss.errors[-3:],
                attempt=attempt,
                timeout_budget=timeout,
                domain_guidance=guidance,
                fix_instructions=fix_instructions,
                approach_history=ws.format_history(ss.subtask.id),
            )
            code_result = self._coder.generate(req)
            ss.code = code_result.code

            # 3. Execute
            logger.info("  ── EXECUTE ──")
            ss.phase = Phase.EXECUTING
            exec_result = run_code(code_result.code, timeout=timeout)
            ss.output = exec_result.combined
            ss.exit_code = exec_result.exit_code

            if exec_result.stdout.strip():
                logger.info(f"  stdout: {exec_result.stdout[:1500]}")
            if exec_result.stderr.strip():
                logger.warning(f"  stderr: {exec_result.stderr[:150]}")

            if exec_result.timed_out:
                ss.errors.append(
                    f"TIMEOUT after {timeout}s. Use efficient approaches, "
                    "not long polling loops."
                )

            # 3b. Post-execution hook (domain can auto-run build tools etc.)
            exec_result = self._domain.post_execute(
                exec_result, ss.subtask, ws.state, code_result.code,
            )
            ss.output = exec_result.combined
            ss.exit_code = exec_result.exit_code

            # 4. Review
            logger.info("  ── REVIEW ──")
            ss.phase = Phase.REVIEWING
            verdict = self._reviewer.review(
                subtask=ss.subtask,
                original_task=ws.task,
                code=code_result.code,
                stdout=exec_result.stdout,
                stderr=exec_result.stderr,
                exit_code=exec_result.exit_code,
                state=ws.state,
            )

            logger.info(f"  Verdict: {verdict.verdict.value}")

            if verdict.passed:
                # HARD CHECK: required_output_patterns must appear in stdout
                # This catches LLMs that write bogus tests claiming success
                missing_patterns = []
                for pattern in ss.subtask.required_output_patterns:
                    if pattern not in exec_result.stdout:
                        missing_patterns.append(pattern)
                if missing_patterns:
                    logger.warning(f"  ✗ Required output patterns missing: {missing_patterns}")
                    logger.warning(f"    Overriding reviewer PASS → fail_output")
                    # Override the verdict — create a failure
                    verdict = ReviewResult(
                        verdict=Verdict.FAIL_OUTPUT,
                        reason=f"Required output patterns missing from stdout: {missing_patterns}. "
                               f"The test must use the EXACT verification commands provided.",
                        state_produced=verdict.state_produced,
                    )
                else:
                    ss.produced_state = verdict.state_produced
                    # Record successful approach
                    ws.approach_history.append(ApproachRecord(
                        subtask_id=ss.subtask.id,
                        attempt=attempt,
                        approach_summary=code_result.approach[:120] or "passed",
                        outcome="pass",
                    ))
                    return True

            # 5. FIX PLANNING — structural corrections for next attempt
            # Pass original description to prevent fix text from growing each iteration
            subtask_for_fix = Subtask(
                id=ss.subtask.id,
                description=original_description,
                verification=ss.subtask.verification,
                contract=ss.subtask.contract,
                required_values=ss.subtask.required_values,
                required_output_patterns=ss.subtask.required_output_patterns,
            )
            fix_plan = self._fix_planner.plan_fix(
                verdict=verdict,
                exec_result=exec_result,
                code=code_result.code,
                subtask=subtask_for_fix,
                state=ws.state,
            )

            # 5a. Record approach in history (with damage level)
            approach_desc = code_result.approach[:120] if code_result.approach else _summarize_code(code_result.code)
            ws.approach_history.append(ApproachRecord(
                subtask_id=ss.subtask.id,
                attempt=attempt,
                approach_summary=approach_desc,
                outcome=verdict.verdict.value,
                error_snippet=verdict.reason[:120],
                damage=fix_plan.damage_level,
            ))

            # 5b. Run cleanup commands (e.g. remove bad plugin before next attempt)
            if fix_plan.cleanup_commands:
                logger.info(f"  Running {len(fix_plan.cleanup_commands)} cleanup commands")
                for cmd in fix_plan.cleanup_commands:
                    logger.info(f"    $ {cmd[:80]}")
                    try:
                        # Commands are built by trusted adapter code, not user input
                        subprocess.run(
                            cmd, shell=True, capture_output=True,
                            text=True, timeout=30,
                        )
                    except Exception as e:
                        logger.warning(f"    Cleanup failed: {e}")

            # 5c. If damage detected, let the domain decide how long to wait
            wait_secs = self._domain.recovery_wait(fix_plan.damage_level)
            if wait_secs > 0:
                logger.warning(
                    f"  Damage detected: {fix_plan.damage_level} "
                    f"— waiting {wait_secs}s for recovery"
                )
                time.sleep(wait_secs)
                issue = self._domain.detect_environment_issue(ws.state, ws.task)
                if issue:
                    logger.error(f"  Server not recovered: {issue}")

            # Apply state mutations (e.g. delete bad classpath)
            if fix_plan.state_patches:
                apply_state_patches(ws.state, fix_plan.state_patches)

            # Amend subtask description — always from ORIGINAL to prevent bloat
            if fix_plan.amended_task:
                # Extract just the fix section from the amended task
                fix_section = fix_plan.amended_task
                if original_description in fix_section:
                    fix_section = fix_section[len(original_description):]
                ss.subtask = Subtask(
                    id=ss.subtask.id,
                    description=original_description + fix_section,
                    verification=ss.subtask.verification,
                    contract=ss.subtask.contract,
                    required_values=ss.subtask.required_values,
                    required_output_patterns=ss.subtask.required_output_patterns,
                )

            # Pass fix instructions to next coder call
            fix_instructions = fix_plan.fix_instructions

            # Record failure (enriched with diagnosis)
            error = verdict.reason
            if fix_plan.diagnosis and fix_plan.diagnosis != error[:100]:
                error = f"{error} → Diagnosis: {fix_plan.diagnosis}"
            ss.errors.append(f"Attempt {attempt}: {error}")
            self._coder.record_failure(code_result.code, error)

            # Same-error detection
            key = _norm_error(error)
            error_counts[key] = error_counts.get(key, 0) + 1
            if error_counts[key] >= limits.same_error_abort:
                logger.warning(f"  Same error {limits.same_error_abort}x — aborting")
                return False

        logger.warning(f"  Max attempts ({max_attempts}) reached")
        return False

    # ── Goal Validation ────────────────────────────────────────────

    def _validate_goal(self, ws: WorkflowState) -> Optional[str]:
        """Check that the overall task goal was actually achieved."""
        # Generic: any well-known state key set to a failure value
        FAIL_KEYS = {
            "server_ready", "host_accessible", "server_accessible",
            "container_running", "plugin_active", "plugin_deployed",
        }
        for key in FAIL_KEYS:
            if key in ws.state:
                v = str(ws.state[key]).strip().lower()
                if v in ("false", "0", "no", "fail", "failed", "error"):
                    return f"STATE:{key}={ws.state[key]}"

        # Domain-specific validation
        return self._domain.validate_goal(ws.task, ws.state)
