"""
Configuration loading from YAML, env vars, or defaults.
"""
import os
from dataclasses import dataclass, field
from typing import Dict, Optional
from pathlib import Path


@dataclass
class ModelConfig:
    model_name: str = ""
    provider: str = ""
    base_url: str = ""
    api_key: str = ""
    temperature: float = -1
    max_tokens: int = -1
    reasoning: int = -1  # -1=auto, 0=no, 1=yes — strips <think> tags


@dataclass
class LLMConfig:
    provider: str = "ollama"
    model_name: str = "qwen2.5-coder:32b"
    base_url: str = "http://localhost:11434"
    api_key: str = ""
    temperature: float = 0.3
    max_tokens: int = 4096
    role_models: Dict[str, ModelConfig] = field(default_factory=dict)

    def resolve(self, role: str) -> "ResolvedModel":
        """Resolve config for a role: role-specific → default → top-level."""
        role_cfg = self.role_models.get(role) or self.role_models.get("default")
        return ResolvedModel(
            model_name=(role_cfg.model_name if role_cfg and role_cfg.model_name else self.model_name),
            provider=(role_cfg.provider if role_cfg and role_cfg.provider else self.provider),
            base_url=(role_cfg.base_url if role_cfg and role_cfg.base_url else self.base_url),
            api_key=(role_cfg.api_key if role_cfg and role_cfg.api_key else self.api_key),
            temperature=(role_cfg.temperature if role_cfg and role_cfg.temperature >= 0 else self.temperature),
            max_tokens=(role_cfg.max_tokens if role_cfg and role_cfg.max_tokens >= 0 else self.max_tokens),
            reasoning=(role_cfg.reasoning if role_cfg and role_cfg.reasoning >= 0 else -1),
            role=role,
        )


@dataclass
class ResolvedModel:
    model_name: str
    provider: str
    base_url: str
    api_key: str
    temperature: float
    max_tokens: int
    role: str = "default"
    reasoning: int = -1  # -1=auto, 0=no, 1=yes


@dataclass
class WorkflowLimits:
    phase1_max: int = 5
    phase2_max: int = 5
    same_error_abort: int = 3
    max_recovery: int = 2
    max_subtasks: int = 20

    @property
    def total_max(self) -> int:
        return self.phase1_max + self.phase2_max


@dataclass
class Config:
    llm: LLMConfig = field(default_factory=LLMConfig)
    exec_timeout: int = 60
    discovery_timeout: int = 30
    limits: WorkflowLimits = field(default_factory=WorkflowLimits)
    verbose: bool = False

    @classmethod
    def from_file(cls, path: str) -> "Config":
        import yaml
        with open(path) as f:
            data = yaml.safe_load(f) or {}
        cfg = cls()
        if "llm" in data:
            for k, v in data["llm"].items():
                if k == "models" and isinstance(v, dict):
                    for role, rd in v.items():
                        if isinstance(rd, dict):
                            mc = ModelConfig()
                            for rk, rv in rd.items():
                                if hasattr(mc, rk):
                                    setattr(mc, rk, rv)
                            cfg.llm.role_models[role] = mc
                elif hasattr(cfg.llm, k):
                    setattr(cfg.llm, k, v)
        if "execution" in data:
            cfg.exec_timeout = data["execution"].get("timeout", cfg.exec_timeout)
            cfg.discovery_timeout = data["execution"].get("discovery_timeout", cfg.discovery_timeout)
        if "workflow" in data:
            wf = data["workflow"]
            for k, v in (wf.get("limits") or wf).items():
                if hasattr(cfg.limits, k):
                    setattr(cfg.limits, k, v)
        cfg.verbose = data.get("verbose", cfg.verbose)
        return cfg

    @classmethod
    def from_env(cls) -> "Config":
        cfg = cls()
        cfg.llm.provider = os.environ.get("LLM_PROVIDER", cfg.llm.provider)
        cfg.llm.model_name = os.environ.get("LLM_MODEL", cfg.llm.model_name)
        cfg.llm.base_url = os.environ.get("LLM_BASE_URL", cfg.llm.base_url)
        cfg.llm.api_key = os.environ.get("LLM_API_KEY", "")
        cfg.exec_timeout = int(os.environ.get("EXEC_TIMEOUT", str(cfg.exec_timeout)))
        cfg.verbose = os.environ.get("VERBOSE", "").lower() in ("1", "true")
        for role in ("planner", "coder"):
            model = os.environ.get(f"{role.upper()}_MODEL", "")
            if model:
                cfg.llm.role_models[role] = ModelConfig(model_name=model)
        return cfg

    @classmethod
    def load(cls, path: Optional[str] = None) -> "Config":
        if path and Path(path).exists():
            return cls.from_file(path)
        if Path("config.yaml").exists():
            return cls.from_file("config.yaml")
        return cls.from_env()
