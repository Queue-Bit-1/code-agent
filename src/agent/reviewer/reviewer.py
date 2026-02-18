"""
Strict Reviewer

Hard verdicts: PASS or a specific FAIL reason. No confidence scores.
Domain-specific output validation comes from the DomainAdapter.
"""
import re
import ast
import logging
from typing import Dict, Any, List, Optional, Tuple

from agent.core.types import Verdict, ReviewResult, Subtask, ToolCapability
from agent.domains.base import DomainAdapter

logger = logging.getLogger(__name__)


# Generic placeholder patterns (domain-agnostic)
PLACEHOLDERS = [
    (r"['\"]your_\w+['\"]", "Placeholder: 'your_...'"),
    (r"['\"]abc123['\"]", "Placeholder: 'abc123'"),
    (r"['\"]placeholder\w*['\"]", "Placeholder value"),
    (r"['\"]changeme['\"]", "Placeholder: 'changeme'"),
    (r"['\"]password123['\"]", "Placeholder: 'password123'"),
    (r"['\"]replace_with_\w+['\"]", "Placeholder: 'replace_with_...'"),
    (r"['\"]/path/to/", "Placeholder path"),
    (r"your_\w+_here", "Placeholder: '..._here'"),
    (r"#\s*Replace with", "Comment indicates placeholder"),
    (r"#\s*TODO:\s*replace", "Comment indicates placeholder"),
]

# Generic negative output patterns
NEGATIVES = [
    (r'\bnot found\b', "Not found"),
    (r'\bdoes not exist\b', "Does not exist"),
    (r'\bno such\b', "No such resource"),
    (r'\bunable to\b', "Unable to complete"),
    (r'\bfailed to\b', "Failed"),
    (r'\bcannot\b', "Cannot complete"),
    (r'\bcould not\b', "Could not complete"),
    (r'\bconnection refused\b', "Connection refused"),
    (r'\btimed out\b', "Timed out"),
    (r'\bdenied\b', "Permission denied"),
]

# Java/Python safe patterns that look like placeholders but aren't
SAFE_CONTEXTS = ["com.example", "com/example", "org.example", "org/example"]

# STATE values that mean failure (exact match after lowercasing)
FAILURE_VALUES = {"false", "fail", "failed", "error", "no", "none", "timeout"}

# STATE value substrings that indicate failure (partial match)
FAILURE_SUBSTRINGS = [
    "not_found", "not found", "denied", "unavailable", "unreachable",
    "timed_out", "timed out", "connection_refused", "does not exist",
]

# Keys where false = good (e.g. plugin_errors=false)
INVERTED_KEYS = {"errors", "error", "plugin_errors", "error_count", "warnings"}


class Reviewer:
    """Reviews execution results with hard verdicts."""

    def __init__(self, domain: DomainAdapter):
        self.domain = domain

    def review(
        self,
        subtask: Subtask,
        original_task: str,
        code: str,
        stdout: str,
        stderr: str,
        exit_code: int,
        state: Dict[str, Any],
    ) -> ReviewResult:
        """Run all checks in severity order."""
        combined = f"{stdout}\n{stderr}".strip()

        # 1. Syntax
        err = _check_syntax(code)
        if err:
            return ReviewResult(Verdict.FAIL_SYNTAX, f"Syntax error: {err}", issues=[err])

        # 2. Placeholders
        err = _check_placeholders(code, state)
        if err:
            return ReviewResult(Verdict.FAIL_PLACEHOLDER, f"Placeholder: {err}", issues=[err])

        # 3. Interactive commands
        err = _check_interactive(code)
        if err:
            return ReviewResult(Verdict.FAIL_INTERACTIVE, err, issues=[err])

        # 4. Exit code
        if exit_code != 0:
            return ReviewResult(
                Verdict.FAIL_EXIT_CODE,
                f"Exit code {exit_code}: {stderr[:200]}",
                issues=[f"exit_code={exit_code}"],
                suggestions=_suggest(stderr),
            )

        # 5. Output integrity (with domain-aware safe patterns)
        err = self._check_output(combined, subtask)
        if err:
            return ReviewResult(Verdict.FAIL_OUTPUT, f"Output: {err}", issues=[err])

        # 6. Required values
        missing = _check_values(code, subtask, state)
        if missing:
            return ReviewResult(
                Verdict.FAIL_MISSING_VALUE,
                f"Missing values: {missing}",
                issues=[f"Missing: {v}" for v in missing],
            )

        # 7. Contract (STATE:key=value extraction)
        produced, missing_out = self._check_contract(subtask, combined, state)
        if missing_out:
            return ReviewResult(
                Verdict.FAIL_CONTRACT,
                f"Contract violation — missing outputs: {missing_out}",
                state_produced=produced,
                issues=[f"Missing: {m}" for m in missing_out],
                suggestions=["Print STATE:key=value for each required output"],
            )

        # 8. Required output patterns (evidence that commands actually ran)
        if subtask.required_output_patterns:
            # Check stdout (not STATE: lines) for required evidence
            raw_output = "\n".join(
                l for l in stdout.split("\n")
                if not l.strip().upper().startswith("STATE:")
            )
            missing_patterns = []
            for pattern in subtask.required_output_patterns:
                if pattern.lower() not in raw_output.lower():
                    missing_patterns.append(pattern)
            if missing_patterns:
                return ReviewResult(
                    Verdict.FAIL_OUTPUT,
                    f"Missing evidence in output: {missing_patterns}. "
                    "The actual command output must contain these strings.",
                    state_produced=produced,
                    issues=[f"Missing output: {p}" for p in missing_patterns],
                    suggestions=[
                        "Print the raw output of the verification command, not just STATE lines",
                        f"Output must contain: {missing_patterns}",
                    ],
                )

        # 9. State value failure (STATE:key=false when goal is true)
        err = _check_state_failure(produced)
        if err:
            return ReviewResult(
                Verdict.FAIL_OUTPUT, err,
                state_produced=produced, issues=[err],
            )

        # Domain-specific state extraction
        extra = self.domain.extract_state(combined, subtask, state)
        produced.update(extra)

        logger.info("  ✓ PASSED")
        return ReviewResult(Verdict.PASS, "All checks passed", state_produced=produced)

    def _check_output(self, output: str, subtask: Subtask) -> Optional[str]:
        """Check output for failure indicators, respecting domain safe patterns."""
        if not output:
            return None

        # Filter STATE: lines
        filtered = "\n".join(
            l for l in output.split("\n")
            if not l.strip().lower().startswith("state:")
        ).lower()

        # Get domain safe patterns for this subtask
        safe = self.domain.safe_output_patterns(subtask)

        # Combine generic + domain negatives
        all_negatives = list(NEGATIVES) + self.domain.output_validators()

        for pattern, desc in all_negatives:
            if re.search(pattern, filtered):
                # Check if this pattern is safe for this subtask
                if any(re.search(s, filtered) for s in safe if s == pattern):
                    continue
                # Check for negated negatives
                if re.search(r'no\s+errors?\s+found', filtered):
                    continue
                return desc
        return None

    def _check_contract(
        self, subtask: Subtask, output: str, state: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], List[str]]:
        produced = {}
        for line in output.split("\n"):
            m = re.search(r'STATE:(\w+)=(.+)', line)
            if m:
                produced[m.group(1)] = m.group(2).strip()

        missing = []
        for req in subtask.contract.guaranteed_outputs:
            key = req.split("=")[0].strip()
            if key not in produced and key not in state:
                missing.append(key)
        return produced, missing


# ── Check Implementations ──────────────────────────────────────────

def _check_syntax(code: str) -> Optional[str]:
    if code.strip().startswith(("#!/bin/", "docker ")):
        return None
    try:
        ast.parse(code)
        return None
    except SyntaxError as e:
        return f"Line {e.lineno}: {e.msg}"


def _check_placeholders(code: str, state: Dict[str, Any]) -> Optional[str]:
    for pattern, desc in PLACEHOLDERS:
        m = re.search(pattern, code, re.IGNORECASE)
        if m:
            text = m.group()
            # Check if it's a real value from state
            if any(str(v) and str(v) in text for v in state.values()):
                continue
            # Check safe programming contexts
            ctx = code[max(0, m.start()-60):m.end()+60].lower()
            if any(s in ctx for s in SAFE_CONTEXTS):
                continue
            return f"{desc}: {text}"
    return None


def _check_interactive(code: str) -> Optional[str]:
    for pat, desc in [
        (r'docker\s+exec\s+[^|]*-it\b', "docker exec -it will hang"),
        (r'docker\s+run\s+[^|]*-it\b', "docker run -it will hang"),
    ]:
        if re.search(pat, code, re.IGNORECASE):
            return desc
    return None


def _check_values(
    code: str, subtask: Subtask, state: Dict[str, Any]
) -> List[str]:
    code_lower = code.lower()
    missing = []
    for v in subtask.required_values:
        if v.lower() not in code_lower:
            missing.append(v)
    # Check target message / players from state
    if state.get("target_message"):
        desc = subtask.description.lower()
        if any(w in desc for w in ("message", "say", "send", "broadcast")):
            if state["target_message"].lower() not in code_lower:
                missing.append(state["target_message"])
    if state.get("target_players"):
        desc = subtask.description.lower()
        if any(w in desc for w in ("deop", "op", "kick", "ban")):
            for p in state["target_players"]:
                if p.lower() not in code_lower:
                    missing.append(p)
    return missing


def _check_state_failure(produced: Dict[str, Any]) -> Optional[str]:
    for key, val in produced.items():
        v = str(val).strip().lower()
        if key.lower() in INVERTED_KEYS:
            continue
        # Exact match
        if v in FAILURE_VALUES:
            return f"STATE:{key}={val} indicates failure"
        # Substring match (catches "player_not_found", "connection_refused", etc.)
        for sub in FAILURE_SUBSTRINGS:
            if sub in v:
                return f"STATE:{key}={val} indicates failure (contains '{sub}')"
    return None


def _suggest(stderr: str) -> List[str]:
    s = stderr.lower()
    suggestions = []
    if "modulenotfounderror" in s:
        m = re.search(r"No module named '(\w+)'", stderr)
        if m:
            suggestions.append(f"pip install {m.group(1)}")
    if "permission denied" in s:
        suggestions.append("Check permissions")
    if "connection refused" in s:
        suggestions.append("Service may not be running")
    return suggestions
