"""
Coder Agent

Generates Python code for a subtask using discovered environment state.
Domain-specific guidance is injected from the DomainAdapter.
State variables are prepended to generated code as real Python assignments.
"""
import dspy
import re
import logging
from typing import Dict, Any, List

from agent.core.types import CodeRequest, CodeResult, ToolCapability, FixInstruction
from agent.core.llm import use_lm
from agent.domains.base import DomainAdapter

logger = logging.getLogger(__name__)

TEMPERATURE_SCHEDULE = [0.3, 0.5, 0.6, 0.7, 0.7]


class GenerateSignature(dspy.Signature):
    """Generate Python code for a subtask using REAL discovered values.

    TEST-DRIVEN CODING — your code is probably wrong, so PROVE it works:

    BEFORE each operation:
      print('Creating directory...')
    AFTER each operation:
      print(f'  result: exit={r.returncode} stdout={r.stdout[:200]}')
      if r.returncode != 0:
          print(f'  FAILED: {r.stderr[:300]}')
          sys.exit(1)

    SELF-TEST every assumption:
      - Wrote a file? → read it back, print size/content
      - Compiled code? → check returncode, print stderr, verify .class exists
      - Built a JAR? → jar tf to verify contents
      - Started a service? → poll until it responds

    NEVER silently swallow errors:
      BAD:  try: ... except: pass
      GOOD: r = subprocess.run([...], capture_output=True, text=True)
            print(f'exit={r.returncode} stderr={r.stderr}')

    CRITICAL RULES:
    1. Use EXACT values from discovered_state — they are verified.
    2. Copy tool_usage_examples exactly — they are tested working patterns.
    3. Include ALL required_values or the code will be rejected.
    4. NEVER use placeholders like 'your_password', 'abc123', '/path/to/...'.
    5. NEVER use -it flags with docker exec.
    6. Print STATE:key=value for EVERY required output.
    7. Do NOT redefine the discovered_state variables — they are already defined.
    8. If fix_instructions are provided, follow them with HIGH PRIORITY.
    """
    task_description: str = dspy.InputField()
    discovered_state: str = dspy.InputField(desc="Real values already defined as Python variables.")
    tool_usage_examples: str = dspy.InputField(desc="Tested working command patterns.")
    required_values: str = dspy.InputField(desc="Values that MUST appear in code.")
    required_state_outputs: str = dspy.InputField(desc="MUST print STATE:key=value for each.")
    previous_errors: str = dspy.InputField(desc="Previous failures — do NOT repeat.")
    fix_instructions: str = dspy.InputField(desc="PRIORITY: specific fixes for the last failure. Follow these FIRST.")
    domain_guidance: str = dspy.InputField(desc="Domain-specific tips and constraints.")
    approach: str = dspy.OutputField(desc="Brief explanation of approach and what you will test.")
    code: str = dspy.OutputField(desc="Test-driven Python code. PROVE each step works before proceeding. MUST print STATE: lines.")


class NewApproachSignature(dspy.Signature):
    """Generate a COMPLETELY DIFFERENT approach after multiple failures.

    Read the failed approaches carefully. Your new code MUST:
    1. Address the specific failures (not repeat them)
    2. Include self-tests to verify each step works
    3. Print diagnostic output so failures can be understood
    """
    task_description: str = dspy.InputField()
    discovered_state: str = dspy.InputField()
    tool_usage_examples: str = dspy.InputField()
    failed_approaches: str = dspy.InputField(desc="What was tried and WHY it failed — learn from these.")
    required_state_outputs: str = dspy.InputField()
    analysis: str = dspy.OutputField(desc="Root cause of previous failures.")
    new_strategy: str = dspy.OutputField(desc="Fundamentally different strategy that addresses root cause.")
    code: str = dspy.OutputField(desc="New implementation with self-tests. Print diagnostic output.")


class CoderAgent(dspy.Module):
    """Generates code using real discovered values. Domain-agnostic core."""

    def __init__(self, domain: DomainAdapter, lm_role: str = "coder"):
        super().__init__()
        self.domain = domain
        self._lm_role = lm_role
        self._generate = dspy.ChainOfThought(GenerateSignature)
        self._new_approach = dspy.ChainOfThought(NewApproachSignature)
        self._failures: List[Dict[str, str]] = []
        self._current_task = ""

    def reset(self):
        self._failures.clear()
        self._current_task = ""

    def generate(self, req: CodeRequest) -> CodeResult:
        if req.task != self._current_task:
            self.reset()
            self._current_task = req.task

        # Switch to new approach after 2 failures (was 3)
        # Also switch if last 2 errors have the same root cause
        use_new = False
        if req.attempt > 2 and len(self._failures) >= 2:
            use_new = True
        elif len(self._failures) >= 2:
            # Same error twice in a row → switch immediately
            last_two = [f["error"][:60].lower() for f in self._failures[-2:]]
            if last_two[0] == last_two[1]:
                use_new = True
        if use_new:
            logger.info("  Switching to new approach generation")
            return self._gen_new(req)
        return self._gen_standard(req)

    def record_failure(self, code: str, error: str):
        self._failures.append({
            "summary": _summarize(code),
            "error": error[:300],
        })

    # ── Standard generation ────────────────────────────────────────

    def _gen_standard(self, req: CodeRequest) -> CodeResult:
        state_info = _format_state_info(req.state)
        tools_info = _format_tools(req.tools)
        values_info = _format_values(req.required_values, req.state)
        outputs_info = _format_outputs(req.guaranteed_outputs)
        errors_info = _format_errors(req.previous_errors)
        fix_info = _format_fix_instructions(req.fix_instructions)

        # Build task with budget and domain guidance
        # IMPORTANT: Guidance comes FIRST because subtask descriptions from
        # LLM recovery can be garbage (raw docker commands). The domain
        # guidance provides the real context the coder needs.
        guidance = req.domain_guidance or self.domain.coding_guidance(
            req.original_task,
            # We don't have the subtask object here, use a minimal one
            type("S", (), {"description": req.task, "id": "unknown"})(),
            req.state,
        )

        if guidance:
            task_text = (
                f"{guidance}\n\n"
                f"── SUBTASK ──\n"
                f"{req.task}\n\n"
                f"── OVERALL GOAL ──\n"
                f"{req.original_task}\n\n"
                f"EXECUTION BUDGET: Script killed after {req.timeout_budget}s. "
                f"Keep total runtime under {max(10, req.timeout_budget - 15)}s."
            )
        else:
            task_text = (
                f"{req.task}\n\n"
                f"EXECUTION BUDGET: Script killed after {req.timeout_budget}s. "
                f"Keep total runtime under {max(10, req.timeout_budget - 15)}s."
            )
        if req.approach_history:
            task_text += f"\n\n{req.approach_history}"

        try:
            with use_lm(self._lm_role):
                resp = self._generate(
                    task_description=task_text,
                    discovered_state=state_info,
                    tool_usage_examples=tools_info,
                    required_values=values_info,
                    required_state_outputs=outputs_info,
                    previous_errors=errors_info,
                    fix_instructions=fix_info,
                    domain_guidance=guidance,
                )
            raw = _extract_code(resp.code)
            code = _prepend_state(raw, req.state)
            return CodeResult(code=code, approach=getattr(resp, "approach", ""))
        except Exception as e:
            logger.error(f"Code generation failed: {e}")
            return CodeResult(
                code=f"import sys; sys.exit(1)  # Generation failed: {e}",
                error=str(e),
            )

    def _gen_new(self, req: CodeRequest) -> CodeResult:
        state_info = _format_state_info(req.state)
        tools_info = _format_tools(req.tools)
        outputs_info = _format_outputs(req.guaranteed_outputs)
        failed = "\n".join(
            f"Attempt {i+1}: {f['summary']}\n  Error: {f['error']}"
            for i, f in enumerate(self._failures[-3:])
        )
        # Append fix instructions to failed_approaches so LLM sees the diagnosis
        fix_info = _format_fix_instructions(req.fix_instructions)
        if fix_info:
            failed += f"\n\nANALYSIS OF FAILURES — follow these fixes:\n{fix_info}"

        # Include domain guidance in new approach generation too
        guidance = req.domain_guidance or ""
        if guidance:
            task_with_guidance = (
                f"{guidance}\n\n"
                f"── SUBTASK ──\n{req.task}\n"
                f"── OVERALL GOAL ──\n{req.original_task}\n"
                f"BUDGET: {req.timeout_budget}s"
            )
        else:
            task_with_guidance = f"{req.task}\nBUDGET: {req.timeout_budget}s"

        try:
            with use_lm(self._lm_role):
                resp = self._new_approach(
                    task_description=task_with_guidance,
                    discovered_state=state_info,
                    tool_usage_examples=tools_info,
                    failed_approaches=failed,
                    required_state_outputs=outputs_info,
                )
            raw = _extract_code(resp.code)
            code = _prepend_state(raw, req.state)
            strategy = getattr(resp, "new_strategy", "alternative")
            return CodeResult(code=code, approach=f"NEW: {strategy[:80]}")
        except Exception as e:
            logger.error(f"New approach failed: {e}")
            return CodeResult(
                code=f"import sys; sys.exit(1)  # Failed: {e}",
                error=str(e),
            )


# ── State Prepending ───────────────────────────────────────────────

def _prepend_state(raw_code: str, state: Dict[str, Any]) -> str:
    """Prepend discovered state as Python variable assignments."""
    if not state:
        return raw_code

    lines = [
        "# ═══ Auto-injected: real values from environment discovery ═══",
    ]
    defined = set()
    for key, val in state.items():
        if val is None:
            continue
        if key.startswith("_"):
            continue  # Internal state — don't inject as variable
        if isinstance(val, (list, dict)):
            if isinstance(val, list) and all(isinstance(v, str) for v in val):
                lines.append(f"{key} = {repr(val)}")
                defined.add(key)
            else:
                lines.append(f"# {key} = {repr(val)[:200]}")
            continue
        if isinstance(val, bool):
            lines.append(f"{key} = {val}")
        elif isinstance(val, str):
            escaped = val.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n').replace('\r', '\\r')
            if len(escaped) > 2000:
                escaped = escaped[:2000]
            lines.append(f'{key} = "{escaped}"')
        else:
            lines.append(f"{key} = {repr(val)}")
        defined.add(key)

    lines.append("# ═══ Generated code below ═══\n")

    # Strip LLM's redundant re-definitions of state vars
    cleaned = _strip_redefs(raw_code, defined)
    return "\n".join(lines) + "\n" + cleaned


def _strip_redefs(code: str, defined: set) -> str:
    """Remove lines where LLM re-defines a state variable with a literal."""
    out = []
    for line in code.split("\n"):
        stripped = line.strip()
        skip = False
        for var in defined:
            if re.match(rf'^{re.escape(var)}\s*=\s*(?:"[^"]*"|\'[^\']*\'|True|False|\d+)\s*(#.*)?$', stripped):
                skip = True
                break
        if not skip:
            out.append(line)
    return "\n".join(out)


# ── Formatting ─────────────────────────────────────────────────────

def _format_state_info(state: Dict[str, Any]) -> str:
    if not state:
        return "# No state discovered yet."
    lines = ["# Variables already defined — use directly:"]
    for k, v in state.items():
        if v is not None and not k.startswith("_"):
            lines.append(f"#   {k} = {repr(v)[:100]}")
    return "\n".join(lines)


def _format_tools(tools: List[ToolCapability]) -> str:
    if not tools:
        return "# No specific tools. Use standard subprocess."
    lines = ["# Available tools (tested working):"]
    for t in tools:
        lines.append(f"# {t.name}: {t.usage_pattern}")
        for ex in t.examples[:2]:
            lines.append(f"#   {ex}")
    return "\n".join(lines)


def _format_values(required: List[str], state: Dict[str, Any]) -> str:
    parts = [f"- {v}" for v in required]
    if state.get("target_message"):
        parts.append(f'- Message: "{state["target_message"]}"')
    if state.get("target_players"):
        parts.append(f"- Players: {state['target_players']}")
    return "REQUIRED VALUES:\n" + "\n".join(parts) if parts else "No specific values required."


def _format_outputs(outputs: List[str]) -> str:
    if not outputs:
        return "Print STATE:key=value for any useful values."
    lines = ["CRITICAL — print ALL of these or the task FAILS:"]
    for k in outputs:
        clean = k.split("=")[0].strip()
        lines.append(f'  print("STATE:{clean}=<actual_value>")')
    return "\n".join(lines)


def _format_errors(errors: List[str]) -> str:
    if not errors:
        return "First attempt."
    return "PREVIOUS ERRORS:\n" + "\n".join(f"- {e[:200]}" for e in errors)


def _format_fix_instructions(instructions: List[FixInstruction]) -> str:
    if not instructions:
        return "No specific fixes needed."
    parts = ["⚠ FIX INSTRUCTIONS — follow these to fix the previous failure:"]
    for i, inst in enumerate(instructions[:5], 1):
        parts.append(f"\n{i}. [{inst.priority.upper()}] {inst.diagnosis}")
        parts.append(f"   FIX: {inst.fix}")
        if inst.code_snippet:
            parts.append(f"   EXAMPLE:\n{inst.code_snippet}")
    return "\n".join(parts)


def _extract_code(code: str) -> str:
    if not code:
        return ""
    # Step 1: If wrapped in ```python fences, extract the content
    if "```" in code:
        m = re.search(r'```(?:python|bash|sh)?\s*\n(.*?)```', code, re.DOTALL)
        if m:
            code = m.group(1).strip()
        else:
            # Strip stray fences
            code = "\n".join(
                l for l in code.split("\n")
                if not re.match(r'\s*```(?:python|bash|sh)?\s*$', l)
            ).strip()

    # Step 2: Strip any remaining markdown fences embedded inside the code
    # LLMs sometimes embed ```java, ```yaml, ```xml blocks inside Python code
    code = re.sub(r'^\s*```\w*\s*$', '', code, flags=re.MULTILINE)

    # Step 3: Convert bare pseudocode labels into Python comments
    # LLMs copy "STEP 1: Create dirs" as raw Python → SyntaxError
    code = _sanitize_bare_labels(code)

    return code.strip()


def _sanitize_bare_labels(code: str) -> str:
    """Fix common coder model mistakes that produce invalid Python.

    The coder model copies patterns from descriptions as bare text:
        STEP 1: Create directory structure  →  SyntaxError
        --- Creating directory...           →  SyntaxError
        STATE:plugin_compiled=True          →  LANGUAGE ERROR
        result: exit=0 stdout=...           →  SyntaxError
    We fix these before execution.
    """
    lines = code.split("\n")
    out = []
    for line in lines:
        stripped = line.strip()
        indent = line[:len(line) - len(line.lstrip())] if line.strip() else ""

        # Pattern 1: STEP N: ... → comment
        if re.match(r'^STEP\s+\d+[a-z]?\s*:', stripped, re.IGNORECASE):
            out.append(f"{indent}# {stripped}")
        # Pattern 2: --- Label... → comment
        elif re.match(r'^-{2,}\s+[A-Za-z]', stripped):
            out.append(f"{indent}# {stripped}")
        # Pattern 3: bare STATE:key=value → wrap in print()
        elif re.match(r'^STATE:\w+=', stripped):
            out.append(f"{indent}print('{stripped}')")
        # Pattern 4: bare "result: exit=..." output template → comment
        elif re.match(r'^result:\s+exit=', stripped):
            out.append(f"{indent}# {stripped}")
        else:
            out.append(line)

    # Compile-and-fix: try to compile, fix remaining invalid lines
    result = "\n".join(out)
    for _ in range(15):  # max 15 fixes
        try:
            compile(result, "<sanitize>", "exec")
            break
        except SyntaxError as e:
            if e.lineno is None:
                break
            fix_lines = result.split("\n")
            idx = e.lineno - 1
            if 0 <= idx < len(fix_lines):
                bad_line = fix_lines[idx].strip()
                bad_indent = fix_lines[idx][:len(fix_lines[idx]) - len(fix_lines[idx].lstrip())]
                # Skip if already a comment or empty
                if not bad_line or bad_line.startswith('#'):
                    break
                # Don't touch real Python code
                if bad_line.startswith(('import ', 'from ', 'def ', 'class ',
                                        'print(', 'if ', 'for ', 'while ',
                                        'try:', 'except', 'with ', 'return ',
                                        'raise ', 'assert ')):
                    break
                # Lines that look like bare labels/prose: comment them out
                # Be generous — if it causes a SyntaxError, it's probably not real code
                fix_lines[idx] = f"{bad_indent}# {bad_line}"
                result = "\n".join(fix_lines)
                continue
            break

    return result


def _summarize(code: str) -> str:
    if not code:
        return "empty"
    lines = [l for l in code.strip().split("\n") if l.strip() and not l.strip().startswith("#")]
    return "; ".join(lines[:5])[:300]
