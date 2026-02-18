"""
Review Analyzer

Bridges the gap between REVIEWER and CODER. Takes a failed ReviewResult +
execution context and produces actionable FixInstructions that the coder
can use to correct its approach.

Two-tier strategy:
  1. Rule-based pattern matching (fast, no LLM call)
  2. LLM diagnosis for novel errors (only when rules don't match)

Domain adapters can contribute error patterns via analyze_error().
"""
import re
import logging
from typing import List, Optional, Dict, Any

from agent.core.types import (
    ReviewResult, Verdict, Subtask, FixInstruction, ExecResult,
)
from agent.domains.base import DomainAdapter

logger = logging.getLogger(__name__)


# ── Generic Error Patterns ────────────────────────────────────────
# (pattern_on_stderr_or_reason, diagnosis, fix, optional_code_snippet)

GENERIC_PATTERNS = [
    # Language confusion
    (r"import java\.\w+",
     "Raw Java code written as Python",
     "Java source code must be a Python STRING variable, then written to the "
     "container via subprocess.run(['docker','exec','-i',cid,'sh','-c','cat > /path'], input=java_str)",
     "java_code = '''package com.pkg;\nimport org.bukkit.plugin.java.JavaPlugin;\n"
     "public class MyPlugin extends JavaPlugin {\n"
     "    @Override public void onEnable() { }\n}'''\n"
     "subprocess.run(['docker','exec','-i',cid,'sh','-c',\n"
     "    'cat > /tmp/Plugin/src/com/pkg/MyPlugin.java'],\n"
     "    input=java_code, text=True, check=True)"),

    (r"```java|```yaml|```xml",
     "Markdown code fences embedded in Python code",
     "Remove all ``` markdown fences. This is a Python file, not a markdown document.",
     ""),

    # Docker exec patterns
    (r'exec: "cat > [^"]+": stat',
     "cat > /path used as single docker exec argument",
     "Use sh -c wrapper: ['docker','exec','-i',cid,'sh','-c','cat > /path']",
     "subprocess.run(['docker','exec','-i',cid,'sh','-c',\n"
     "    'cat > /tmp/file.txt'], input=content, text=True, check=True)"),

    (r"docker exec.*-it",
     "Interactive -it flag will hang in automated execution",
     "Remove -it flag. Use -i only if piping input, or neither flag.",
     ""),

    # File/path issues
    (r"No such file or directory",
     "File or directory does not exist",
     "Create parent directories first with mkdir -p, or check path is correct. "
     "Remember: Python open() writes to HOST, not container.",
     ""),

    (r"Permission denied",
     "Permission denied on file operation",
     "Use chmod +x for scripts, or run commands with appropriate user. "
     "For container files, write to /tmp/ first then copy.",
     ""),

    # Compilation
    (r"cannot find symbol.*import org\.bukkit",
     "Missing Bukkit API on classpath",
     "The classpath JAR doesn't contain Bukkit classes. "
     "Find patched_*.jar in /data/cache/ or build a glob classpath from /data/libraries/.",
     "# Find the right JAR\n"
     "result = subprocess.run(['docker','exec',cid,'sh','-c',\n"
     "    \"find /data/cache -name 'patched_*.jar' 2>/dev/null\"],\n"
     "    capture_output=True, text=True)\nprint(result.stdout)"),

    (r"cannot access (\w+)",
     "Missing transitive dependency on classpath",
     "The paper-api JAR alone is insufficient — it's missing transitive dependencies. "
     "Use the BUNDLED patched_*.jar from /data/cache/, or build classpath from ALL JARs in /data/libraries/.",
     "# Build glob classpath from all library JARs\n"
     "r = subprocess.run(['docker','exec',cid,'sh','-c',\n"
     "    'find /data/libraries -name \"*.jar\" -type f'],\n"
     "    capture_output=True, text=True)\n"
     "all_jars = [j for j in r.stdout.strip().split('\\n') if j]\n"
     "classpath = ':'.join(all_jars)"),

    (r"javac.*not found|executable file not found.*javac",
     "javac (Java compiler) not installed in container",
     "Install JDK first: docker exec CID sh -c 'apt-get update -qq && apt-get install -y -qq default-jdk-headless'",
     "subprocess.run(['docker','exec',cid,'sh','-c',\n"
     "    'apt-get update -qq && apt-get install -y -qq default-jdk-headless'],\n"
     "    check=True, capture_output=True)"),

    # Container issues
    (r"No such container",
     "Container does not exist or wrong container name/ID",
     "Re-run discovery to find the correct container ID. "
     "Use the container_id variable from discovered state.",
     ""),

    (r"container process.*exec.*not found",
     "Command/binary not found inside container",
     "The binary doesn't exist in this container. Check if you need to install it "
     "or use a different command path.",
     ""),

    # Timeout
    (r"Timed out after \d+s",
     "Script exceeded execution timeout",
     "Reduce polling intervals, use shorter sleep times, or break into smaller steps. "
     "Don't wait for full completion if a quick check suffices.",
     ""),

    # Python-specific
    (r"IndentationError",
     "Python indentation error in generated code",
     "Fix indentation. Ensure consistent use of spaces (not tabs). "
     "Check that if/else/try blocks have properly indented bodies.",
     ""),

    (r"unterminated (?:triple-quoted )?string literal",
     "Unclosed string literal, likely from embedded Java/YAML code",
     "Check that all triple-quoted strings (''' or \"\"\") are properly closed. "
     "Escape any ''' or \"\"\" that appear in the embedded content.",
     ""),

    (r"SyntaxError: invalid syntax.*line (\d+)",
     "Python syntax error",
     "Review the specific line for syntax issues. Common causes: "
     "Java code not inside a string, missing colons, wrong operators.",
     ""),
]


class ReviewAnalyzer:
    """Analyzes failures and produces actionable fix instructions."""

    def __init__(self, domain: DomainAdapter):
        self.domain = domain

    def analyze(
        self,
        verdict: ReviewResult,
        exec_result: ExecResult,
        code: str,
        subtask: Subtask,
        state: Dict[str, Any],
    ) -> List[FixInstruction]:
        """Produce fix instructions from a failed review.

        Returns a list of FixInstructions ordered by priority.
        """
        if verdict.passed:
            return []

        instructions: List[FixInstruction] = []

        # Combine all error text for pattern matching
        error_text = "\n".join([
            verdict.reason or "",
            exec_result.stderr or "",
            exec_result.stdout or "",
        ])

        # 1. Reviewer's own suggestions (already computed)
        for suggestion in verdict.suggestions:
            instructions.append(FixInstruction(
                diagnosis=verdict.reason[:100],
                fix=suggestion,
                priority="medium",
            ))

        # 2. Rule-based pattern matching (generic)
        matched = self._match_patterns(error_text, GENERIC_PATTERNS)
        instructions.extend(matched)

        # 3. Domain-specific error analysis
        domain_fixes = self.domain.analyze_error(
            error_text=error_text,
            code=code,
            subtask=subtask,
            state=state,
        )
        instructions.extend(domain_fixes)

        # 4. Verdict-specific guidance
        verdict_fix = self._verdict_guidance(verdict, exec_result, code)
        if verdict_fix:
            instructions.append(verdict_fix)

        # Deduplicate by diagnosis
        seen = set()
        unique = []
        for inst in instructions:
            key = inst.diagnosis[:50]
            if key not in seen:
                seen.add(key)
                unique.append(inst)

        if unique:
            logger.info(f"  Analyzer: {len(unique)} fix instructions")
            for inst in unique[:3]:
                logger.info(f"    → {inst.diagnosis[:60]}")

        return unique

    def _match_patterns(
        self, error_text: str, patterns: list
    ) -> List[FixInstruction]:
        """Match error text against known patterns."""
        results = []
        for entry in patterns:
            pattern, diagnosis, fix = entry[0], entry[1], entry[2]
            snippet = entry[3] if len(entry) > 3 else ""
            if re.search(pattern, error_text, re.IGNORECASE):
                results.append(FixInstruction(
                    diagnosis=diagnosis,
                    fix=fix,
                    priority="high",
                    code_snippet=snippet,
                ))
        return results

    def _verdict_guidance(
        self, verdict: ReviewResult, exec_result: ExecResult, code: str
    ) -> Optional[FixInstruction]:
        """Add guidance based on verdict type."""
        v = verdict.verdict

        if v == Verdict.FAIL_EXIT_CODE:
            # Extract the most useful part of stderr
            stderr_lines = [l for l in (exec_result.stderr or "").split("\n")
                           if l.strip() and "Traceback" not in l
                           and "File \"/tmp/" not in l]
            useful_stderr = "\n".join(stderr_lines[:5])
            if useful_stderr:
                return FixInstruction(
                    diagnosis=f"Command failed (exit code {exec_result.exit_code})",
                    fix=f"The actual error was:\n{useful_stderr}\nFix the root cause, not the symptoms.",
                    priority="high",
                )

        if v == Verdict.FAIL_OUTPUT:
            return FixInstruction(
                diagnosis="Output indicates failure despite exit code 0",
                fix=f"The output contained failure indicators. Reason: {verdict.reason}. "
                    "Check the actual command output and handle errors explicitly.",
                priority="high",
            )

        if v == Verdict.FAIL_CONTRACT:
            missing = [i for i in verdict.issues if i.startswith("Missing:")]
            if missing:
                return FixInstruction(
                    diagnosis=f"Missing required STATE outputs: {missing}",
                    fix="Print STATE:key=value for EVERY required output. "
                        "The value must reflect actual results, not hardcoded.",
                    priority="high",
                )

        if v == Verdict.FAIL_PLACEHOLDER:
            return FixInstruction(
                diagnosis="Code contains placeholder values",
                fix="Replace ALL placeholders with real values from discovered state. "
                    "The state variables are already defined — use them directly.",
                priority="high",
            )

        return None
