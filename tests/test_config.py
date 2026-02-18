"""Tests for configuration."""
import pytest
import os
import tempfile
from agent.core.config import Config, LLMConfig, ModelConfig, WorkflowLimits


class TestConfig:
    def test_defaults(self):
        cfg = Config()
        assert cfg.llm.provider == "ollama"
        assert cfg.exec_timeout == 60
        assert cfg.limits.total_max == 10

    def test_from_env(self, monkeypatch):
        monkeypatch.setenv("LLM_PROVIDER", "openai")
        monkeypatch.setenv("LLM_MODEL", "gpt-4")
        monkeypatch.setenv("CODER_MODEL", "gpt-4-turbo")
        cfg = Config.from_env()
        assert cfg.llm.provider == "openai"
        assert cfg.llm.model_name == "gpt-4"
        assert "coder" in cfg.llm.role_models
        assert cfg.llm.role_models["coder"].model_name == "gpt-4-turbo"

    def test_from_file(self, tmp_path):
        yaml_content = """
llm:
  provider: openai
  model_name: gpt-4
  temperature: 0.5
  models:
    coder:
      model_name: gpt-4-turbo
execution:
  timeout: 120
workflow:
  limits:
    phase1_max: 3
"""
        f = tmp_path / "config.yaml"
        f.write_text(yaml_content)
        cfg = Config.from_file(str(f))
        assert cfg.llm.provider == "openai"
        assert cfg.llm.model_name == "gpt-4"
        assert cfg.exec_timeout == 120
        assert cfg.limits.phase1_max == 3
        assert "coder" in cfg.llm.role_models


class TestLLMConfig:
    def test_resolve_default(self):
        llm = LLMConfig(model_name="base-model")
        r = llm.resolve("planner")
        assert r.model_name == "base-model"
        assert r.role == "planner"

    def test_resolve_role(self):
        llm = LLMConfig(model_name="base")
        llm.role_models["coder"] = ModelConfig(model_name="code-model")
        r = llm.resolve("coder")
        assert r.model_name == "code-model"
        # Provider falls back to LLMConfig default
        assert r.provider == "ollama"

    def test_resolve_inherits(self):
        llm = LLMConfig(model_name="base", temperature=0.5)
        llm.role_models["coder"] = ModelConfig(model_name="code-model")
        r = llm.resolve("coder")
        assert r.temperature == 0.5  # Inherited


class TestWorkflowLimits:
    def test_total_max(self):
        wl = WorkflowLimits(phase1_max=3, phase2_max=4)
        assert wl.total_max == 7
