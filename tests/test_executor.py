"""Tests for code executor."""
import pytest
from agent.executor.local import (
    execute, _detect_language, _detect_bash_as_python, _add_missing_imports,
)


class TestLanguageDetection:
    def test_python_import(self):
        assert _detect_language("import os\nos.listdir('.')") == "python"

    def test_python_def(self):
        assert _detect_language("def foo():\n  pass") == "python"

    def test_bash_shebang(self):
        assert _detect_language("#!/bin/bash\necho hi") == "bash"

    def test_bash_docker(self):
        assert _detect_language("docker ps") == "bash"

    def test_default_python(self):
        assert _detect_language("x = 1") == "python"


class TestBashAsPython:
    def test_clean_python(self):
        code = "# ═══ Generated code below ═══\nimport subprocess\nsubprocess.run(['ls'])"
        assert _detect_bash_as_python(code) is None

    def test_raw_docker(self):
        code = "# ═══ Generated code below ═══\ndocker exec abc123 ls"
        err = _detect_bash_as_python(code)
        assert err is not None
        assert "LANGUAGE ERROR" in err

    def test_raw_state_line(self):
        code = "# ═══ Generated code below ═══\nSTATE:result=ok"
        err = _detect_bash_as_python(code)
        assert err is not None

    def test_state_in_print_ok(self):
        code = '# ═══ Generated code below ═══\nprint("STATE:result=ok")'
        assert _detect_bash_as_python(code) is None


class TestAutoImport:
    def test_adds_subprocess(self):
        code = "subprocess.run(['ls'])"
        result = _add_missing_imports(code)
        assert "import subprocess" in result

    def test_no_duplicate(self):
        code = "import subprocess\nsubprocess.run(['ls'])"
        result = _add_missing_imports(code)
        assert result.count("import subprocess") == 1

    def test_adds_time(self):
        code = "time.sleep(1)"
        result = _add_missing_imports(code)
        assert "import time" in result


class TestExecution:
    def test_simple_python(self):
        result = execute('print("hello")', timeout=10)
        assert result.ok
        assert "hello" in result.stdout

    def test_exit_code(self):
        result = execute("import sys; sys.exit(42)", timeout=10)
        assert not result.ok
        assert result.exit_code == 42

    def test_stderr(self):
        result = execute('import sys; print("err", file=sys.stderr)', timeout=10)
        assert result.ok
        assert "err" in result.stderr

    def test_timeout(self):
        result = execute("import time; time.sleep(100)", timeout=2)
        assert not result.ok
        assert result.timed_out

    def test_bash(self):
        result = execute("#!/bin/bash\necho hello", timeout=10)
        assert result.ok
        assert "hello" in result.stdout
