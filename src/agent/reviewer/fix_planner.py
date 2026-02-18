"""
Fix Planner

Bridges REVIEWER → CODER with structural corrections, not just text hints.

When a subtask attempt fails, the FixPlanner:
  1. Diagnoses the root cause (rule-based, then domain, then LLM)
  2. Produces a FixPlan containing:
     - state_patches: keys to set/clear (e.g. delete bad classpath)
     - amended_task: rewritten subtask description with fix baked in
     - fix_instructions: prioritized hints for the coder

The workflow APPLIES state_patches and amended_task before the next
coder attempt, so the coder sees genuinely different inputs — not just
the same broken prompt with an error string appended.

Two-tier strategy:
  Tier 1: Rule-based pattern matching (fast, deterministic)
  Tier 2: LLM diagnosis for novel errors (adaptive, slower)
"""
import re
import logging
from typing import List, Optional, Dict, Any

from agent.core.types import (
    ReviewResult, Verdict, Subtask, FixInstruction, FixPlan, ExecResult,
)
from agent.domains.base import DomainAdapter

logger = logging.getLogger(__name__)

# Sentinel for "delete this key from state"
DELETE = object()


class FixPlanner:
    """Produces FixPlans that structurally correct failures between review and coder."""

    def __init__(self, domain: DomainAdapter):
        self.domain = domain

    def plan_fix(
        self,
        verdict: ReviewResult,
        exec_result: ExecResult,
        code: str,
        subtask: Subtask,
        state: Dict[str, Any],
    ) -> FixPlan:
        """Analyze a failure and produce a fix plan.

        Always returns a FixPlan (possibly with no mutations if we can't
        diagnose the issue — but fix_instructions will still have the
        verdict's suggestions).
        """
        if verdict.passed:
            return FixPlan(diagnosis="passed")

        error_text = "\n".join(filter(None, [
            verdict.reason,
            exec_result.stderr,
            exec_result.stdout,
            "EXECUTION_TIMED_OUT" if exec_result.timed_out else "",
        ]))

        # ── Tier 1: Rule-based (generic + domain) ─────────────────
        plan = self._rule_based(error_text, code, subtask, state, verdict)

        # ── Tier 2: Domain-specific fix planning ──────────────────
        domain_plan = self.domain.plan_fix(
            error_text=error_text,
            code=code,
            subtask=subtask,
            state=state,
        )
        if domain_plan:
            plan = self._merge_plans(plan, domain_plan)

        # ── Always: extract useful stderr lines as instructions ───
        stderr_fix = self._extract_stderr_fix(verdict, exec_result)
        if stderr_fix:
            plan.fix_instructions.append(stderr_fix)

        # ── Always: include reviewer's own suggestions ────────────
        for suggestion in verdict.suggestions:
            plan.fix_instructions.append(FixInstruction(
                diagnosis=verdict.reason[:80],
                fix=suggestion,
                priority="medium",
            ))

        # Deduplicate instructions
        plan.fix_instructions = self._dedup(plan.fix_instructions)

        # ── Hard cap: prevent amended_task from growing unbounded ──
        MAX_AMENDED = 2000
        if plan.amended_task and len(plan.amended_task) > MAX_AMENDED:
            logger.warning(f"    amended_task too long ({len(plan.amended_task)} chars), truncating to {MAX_AMENDED}")
            plan.amended_task = plan.amended_task[:MAX_AMENDED] + "\n[truncated]"

        # Cap diagnosis too (can contain classpath strings)
        if plan.diagnosis and len(plan.diagnosis) > 200:
            plan.diagnosis = plan.diagnosis[:200] + "..."

        if plan.has_mutations:
            logger.info(f"  FixPlanner: {plan.diagnosis}")
            if plan.state_patches:
                logger.info(f"    state patches: {list(plan.state_patches.keys())}")
            if plan.amended_task:
                logger.info(f"    task amended ({len(plan.amended_task)} chars)")
        if plan.fix_instructions:
            logger.info(f"    {len(plan.fix_instructions)} fix instructions")

        return plan

    # ── Rule-Based Tier ───────────────────────────────────────────

    def _rule_based(
        self, error_text: str, code: str, subtask: Subtask,
        state: Dict[str, Any], verdict: ReviewResult,
    ) -> FixPlan:
        """Apply generic rules. Returns a base plan (may be empty)."""
        et = error_text.lower()
        patches: Dict[str, Any] = {}
        instructions: List[FixInstruction] = []
        amended: Optional[str] = None
        diagnosis = verdict.reason[:100]

        # ── Language confusion: Java written as Python ─────────
        if re.search(r'import java\.\w+|^public class \w+', error_text, re.MULTILINE):
            diagnosis = "Raw Java code written as Python file"
            # Don't re-append if already warned
            if "⚠ CRITICAL: You are writing a PYTHON script" not in subtask.description:
                amended = (
                    subtask.description + "\n\n"
                    "⚠ CRITICAL: You are writing a PYTHON script, NOT Java.\n"
                    "Java source code must be stored in a Python string variable,\n"
                    "then written to the container via subprocess:\n\n"
                    "  java_code = '''package com.pkg;\n"
                    "  import org.bukkit.plugin.java.JavaPlugin;\n"
                    "  public class MyPlugin extends JavaPlugin {\n"
                    "      @Override public void onEnable() {}\n"
                    "  }'''\n"
                    "  subprocess.run(['docker','exec','-i',container_id,'sh','-c',\n"
                    "      'cat > /tmp/Plugin/src/com/pkg/MyPlugin.java'],\n"
                    "      input=java_code, text=True, check=True)"
                )
            instructions.append(FixInstruction(
                diagnosis=diagnosis,
                fix="Put ALL Java code inside Python triple-quoted strings. "
                    "The file you write is .py, executed by Python interpreter.",
                priority="high",
            ))

        # ── Markdown fences in code ────────────────────────────
        if re.search(r'```(?:java|yaml|xml)', error_text):
            diagnosis = "Markdown code fences embedded in Python"
            instructions.append(FixInstruction(
                diagnosis=diagnosis,
                fix="Remove ALL ``` fences. This is a .py file, not markdown.",
                priority="high",
            ))

        # ── Classpath: cannot access (missing transitive deps) ─
        # Only match Java compiler "cannot access" errors, not shell "cannot access" file errors
        if re.search(r'error:.*cannot access \w+', et) and "no such file" not in et:
            m = re.search(r'cannot access (\w+)', error_text)
            missing_class = m.group(1) if m else "unknown"
            diagnosis = f"Incomplete classpath — missing {missing_class}"

            instructions.append(FixInstruction(
                diagnosis=diagnosis,
                fix=(
                    "Compilation failed (classpath issue). "
                    "Ensure .java files are in /tmp/PLUGIN/src/PACKAGE/ and "
                    "plugin.yml is in /tmp/PLUGIN/resources/. "
                    "Compilation is automatic — do NOT run javac yourself."
                ),
                priority="high",
            ))

        # ── Classpath: cannot find symbol (Bukkit) ─────────────
        elif "cannot find symbol" in et and "bukkit" in et:
            diagnosis = "Bukkit API not on classpath"
            instructions.append(FixInstruction(
                diagnosis=diagnosis,
                fix="Compilation failed. Ensure source files use correct Bukkit API imports. "
                    "Compilation is automatic — do NOT run javac yourself.",
                priority="high",
            ))

        # ── Docker: cat > as single argument ───────────────────
        if re.search(r'stat cat >|exec: "cat >', et):
            diagnosis = "Shell redirect used as single docker exec argument"
            instructions.append(FixInstruction(
                diagnosis=diagnosis,
                fix="Use sh -c wrapper",
                priority="high",
                code_snippet=(
                    "subprocess.run(['docker','exec','-i',cid,'sh','-c',\n"
                    "    'cat > /path/file'], input=content, text=True, check=True)"
                ),
            ))

        # ── Docker: No such container ──────────────────────────
        if "no such container" in et:
            diagnosis = "Container does not exist"
            cid = state.get("container_id", "")
            if cid:
                patches["container_id"] = DELETE
                patches["container_name"] = DELETE
            instructions.append(FixInstruction(
                diagnosis=diagnosis,
                fix="Container not found. Rediscovery will find the correct ID.",
                priority="high",
            ))

        # ── Python: indentation ────────────────────────────────
        if "indentationerror" in et:
            diagnosis = "Python indentation error"
            instructions.append(FixInstruction(
                diagnosis=diagnosis,
                fix="Use consistent 4-space indentation. Ensure all if/else/try "
                    "blocks have properly indented bodies.",
                priority="high",
            ))

        # ── Bare step/label copied as Python ─────────────────
        # Coder copies "STEP 1:", "--- Creating dir", etc. as raw Python
        if ("invalid decimal literal" in et or "invalid syntax" in et) and \
           (re.search(r'STEP\s+\d', error_text) or
            re.search(r'^-{2,}\s+\w', error_text, re.MULTILINE)):
            diagnosis = "Bare pseudocode label copied as Python code"
            instructions.append(FixInstruction(
                diagnosis=diagnosis,
                fix="You wrote a label like 'STEP 1: Create dirs' or '--- Creating directory' "
                    "as raw Python. These are NOT valid Python. "
                    "Use print() for progress messages:\n"
                    "  WRONG: --- Creating directory\n"
                    "  RIGHT: print('Creating directory...')",
                priority="high",
            ))

        # ── Java annotation processing warning (not an error) ──
        if "annotation processing" in et and "note:" in et:
            diagnosis = "javac annotation warning (not an error)"
            instructions.append(FixInstruction(
                diagnosis=diagnosis,
                fix="The 'Annotation processing' message is a HARMLESS WARNING. "
                    "Fix: add -proc:none to javac to suppress it entirely:\n"
                    "  javac -proc:none -cp $classpath ...\n"
                    "Also: check returncode (0 = success), NOT stderr content.",
                priority="high",
            ))

        # ── Timeout ────────────────────────────────────────────
        if "timed out" in et:
            diagnosis = "Execution timeout"
            instructions.append(FixInstruction(
                diagnosis=diagnosis,
                fix="Script took too long. Use shorter sleeps, fewer polling iterations, "
                    "or check completion via a single command instead of polling.",
                priority="high",
            ))

        return FixPlan(
            diagnosis=diagnosis,
            state_patches=patches,
            amended_task=amended,
            fix_instructions=instructions,
        )

    # ── Helpers ───────────────────────────────────────────────────

    def _extract_stderr_fix(
        self, verdict: ReviewResult, exec_result: ExecResult
    ) -> Optional[FixInstruction]:
        """Extract the most useful error line from stderr."""
        if verdict.verdict != Verdict.FAIL_EXIT_CODE:
            return None
        stderr = exec_result.stderr or ""
        useful = [
            l.strip() for l in stderr.split("\n")
            if l.strip()
            and "Traceback" not in l
            and "File \"/tmp/" not in l
            and not l.strip().startswith("^")
        ]
        if useful:
            return FixInstruction(
                diagnosis=f"Exit code {exec_result.exit_code}",
                fix=f"Actual error:\n  " + "\n  ".join(useful[:5]) +
                    "\nFix the root cause shown above.",
                priority="high",
            )
        return None

    def _merge_plans(self, base: FixPlan, domain: FixPlan) -> FixPlan:
        """Merge domain fix plan into base. Domain wins on conflicts."""
        merged_patches = {**base.state_patches, **domain.state_patches}
        merged_task = domain.amended_task or base.amended_task
        merged_instr = domain.fix_instructions + base.fix_instructions
        merged_cleanup = base.cleanup_commands + domain.cleanup_commands
        diagnosis = domain.diagnosis if domain.has_mutations else base.diagnosis
        # Take the more severe damage level
        damage_order = {"none": 0, "server_overloaded": 2, "world_damage": 3}
        damage = domain.damage_level if damage_order.get(domain.damage_level, 0) >= damage_order.get(base.damage_level, 0) else base.damage_level
        return FixPlan(
            diagnosis=diagnosis,
            state_patches=merged_patches,
            amended_task=merged_task,
            fix_instructions=merged_instr,
            cleanup_commands=merged_cleanup,
            damage_level=damage,
        )

    def _dedup(self, instructions: List[FixInstruction]) -> List[FixInstruction]:
        seen = set()
        unique = []
        for inst in instructions:
            key = inst.diagnosis[:40]
            if key not in seen:
                seen.add(key)
                unique.append(inst)
        return unique


def apply_state_patches(state: Dict[str, Any], patches: Dict[str, Any]):
    """Apply FixPlan.state_patches to accumulated state.

    DELETE sentinel or None removes the key. Any other value sets it.
    """
    for key, value in patches.items():
        if value is DELETE or value is None:
            state.pop(key, None)
        else:
            state[key] = value
