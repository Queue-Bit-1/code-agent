"""
Local code executor with language detection and auto-import.
"""
import subprocess
import tempfile
import os
import sys
import re
import ast
import time
import logging
from typing import Optional

from agent.core.types import ExecResult

logger = logging.getLogger(__name__)


def execute(code: str, timeout: int = 60) -> ExecResult:
    """Execute code, auto-detecting Python vs Bash."""
    start = time.time()

    lang = _detect_language(code)
    logger.info(f"  Language: {lang}")

    if lang == "python":
        # Check for raw bash masquerading as Python
        err = _detect_bash_as_python(code)
        if err:
            logger.error(f"  {err[:150]}")
            return ExecResult(stdout="", stderr=err, exit_code=99, elapsed=0.0)
        # Check for raw Java masquerading as Python
        err = _detect_java_as_python(code)
        if err:
            logger.error(f"  {err[:150]}")
            return ExecResult(stdout="", stderr=err, exit_code=99, elapsed=0.0)
        code = _add_missing_imports(code)
        suffix, cmd = ".py", [sys.executable]
    else:
        suffix, cmd = ".sh", ["bash"]

    with tempfile.NamedTemporaryFile(mode="w", suffix=suffix, delete=False) as f:
        f.write(code)
        path = f.name

    if lang == "bash":
        os.chmod(path, 0o755)

    try:
        proc = subprocess.run(
            cmd + [path], capture_output=True, text=True, timeout=timeout,
        )
        return ExecResult(
            stdout=proc.stdout, stderr=proc.stderr,
            exit_code=proc.returncode, elapsed=time.time() - start,
        )
    except subprocess.TimeoutExpired:
        return ExecResult(
            stdout="", stderr=f"Timed out after {timeout}s",
            exit_code=-1, elapsed=float(timeout), timed_out=True,
        )
    except Exception as e:
        return ExecResult(
            stdout="", stderr=str(e),
            exit_code=-1, elapsed=time.time() - start,
        )
    finally:
        if os.path.exists(path):
            os.remove(path)


def _detect_language(code: str) -> str:
    s = code.strip()
    if s.startswith(("#!/bin/bash", "#!/bin/sh", "#!/usr/bin/env bash")):
        return "bash"
    if s.startswith(("docker ", "sudo ", "curl ", "wget ")):
        if "import " not in code and "def " not in code:
            return "bash"
    return "python"


def _detect_bash_as_python(code: str) -> Optional[str]:
    """Detect raw shell commands in what should be Python code."""
    in_generated = False
    issues = []
    for i, line in enumerate(code.split("\n")):
        s = line.strip()
        if "GENERATED CODE" in s or "Generated code" in s:
            in_generated = True
            continue
        if not in_generated or not s or s.startswith("#"):
            continue

        BASH = [
            ("docker exec ", "wrap in subprocess.run()"),
            ("docker run ", "wrap in subprocess.run()"),
            ("docker rm ", "wrap in subprocess.run()"),
            ("#!/bin/bash", "use Python with subprocess"),
            ("#!/bin/sh", "use Python with subprocess"),
        ]
        for pat, msg in BASH:
            if s.startswith(pat) and "subprocess" not in line and not s.startswith(("'", '"', "f'")):
                issues.append(f"  Line {i+1}: '{pat.strip()}' — {msg}")

        if s.startswith("STATE:") and "=" in s and "print" not in line:
            issues.append(f"  Line {i+1}: raw STATE: line — use print(\"STATE:...\")")

    if issues:
        return "LANGUAGE ERROR: raw bash in Python code.\n" + "\n".join(issues[:5])
    return None


def _detect_java_as_python(code: str) -> Optional[str]:
    """Detect raw Java code in what should be a Python script.
    
    LLMs sometimes write bare Java (import java.io.*, public class Foo, etc.)
    instead of wrapping Java source in Python strings + subprocess calls.
    """
    issues = []
    in_string = False
    
    for i, line in enumerate(code.split("\n")):
        s = line.strip()
        if not s:
            continue
        
        # Track if we're inside a Python triple-quoted string (where Java is OK)
        if "'''" in s or '"""' in s:
            count = s.count("'''") + s.count('"""')
            if count % 2 == 1:
                in_string = not in_string
            continue
        if in_string:
            continue
        
        # Skip Python comments
        if s.startswith("#"):
            continue
        
        # Java import statements
        if re.match(r'^import\s+java\.', s):
            issues.append(f"  Line {i+1}: Java import '{s[:50]}' — Java code must be a Python string variable")
        
        # Java class declarations
        if re.match(r'^(?:public\s+)?class\s+\w+\s+(?:extends|implements)', s):
            issues.append(f"  Line {i+1}: Java class declaration — wrap Java in a Python string")
        
        # Java-style comments at start of line (not in a string)
        if s.startswith("//") and "STATE:" not in s:
            issues.append(f"  Line {i+1}: Java comment '//' — this is Python, use '#'")
        
        # Java annotations
        if re.match(r'^@Override\b|^@EventHandler\b|^@SuppressWarnings', s):
            issues.append(f"  Line {i+1}: Java annotation '{s[:30]}' — Java code must be a Python string")
    
    if len(issues) >= 2:  # Need at least 2 indicators to avoid false positives
        return (
            "LANGUAGE ERROR: raw Java code in Python file.\n"
            "You are writing a PYTHON script. Java source code must be stored in\n"
            "a Python string variable and written to the container via subprocess.\n"
            "Example: java_code = '''package com.pkg;\\nimport org.bukkit...'''\n"
            "         subprocess.run(['docker','exec','-i',cid,'sh','-c','cat > /path'], input=java_code)\n"
            + "\n".join(issues[:5])
        )
    return None


def _add_missing_imports(code: str) -> str:
    """Auto-add missing imports for commonly used modules."""
    MODULES = {
        "subprocess": [r"subprocess\."],
        "os": [r"os\.path", r"os\.environ"],
        "sys": [r"sys\.exit"],
        "json": [r"json\."],
        "time": [r"time\.sleep", r"time\.time"],
        "re": [r"re\.search", r"re\.match", r"re\.findall"],
    }
    used = set()
    for mod, patterns in MODULES.items():
        if any(re.search(p, code) for p in patterns):
            used.add(mod)

    imported = set()
    try:
        tree = ast.parse(code)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    imported.add(a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
    except SyntaxError:
        for m in re.finditer(r"^(?:import|from)\s+(\w+)", code, re.MULTILINE):
            imported.add(m.group(1))

    missing = used - imported
    if not missing:
        return code
    imports = "\n".join(f"import {m}" for m in sorted(missing))
    logger.info(f"  Auto-added imports: {', '.join(sorted(missing))}")
    return f"{imports}\n\n{code}"
