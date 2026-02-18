"""
LLM management: configure DSPy, get per-role language models.

Supports reasoning models (QwQ, Qwen3, DeepSeek-R1) by stripping
<think>...</think> blocks before DSPy tries to parse output fields.
"""
import dspy
import re
import contextlib
import logging
from typing import Dict, Optional, List

from agent.core.config import LLMConfig, ResolvedModel

logger = logging.getLogger(__name__)

_registry: Dict[str, dspy.LM] = {}
_configured = False

# Models known to emit <think> blocks.
# Patterns are checked with word-boundary logic to avoid matching
# coding variants like "qwen3coder" which don't reason.
_REASONING_MODELS = [
    "qwq", "deepseek-r1", "r1-distill",
]

# Qwen3 (not qwen3-coder) has thinking mode — match carefully
_REASONING_PATTERNS = [
    r"(?i)\bqwq\b",
    r"(?i)deepseek-r1",
    r"(?i)r1-distill",
    r"(?i)\bqwen3(?![-_]?coder)\b",  # qwen3 but NOT qwen3-coder or qwen3coder
]


def _is_reasoning_model(model_name: str) -> bool:
    import re
    return any(re.search(p, model_name) for p in _REASONING_PATTERNS)


def _strip_thinking(text: str) -> str:
    """Remove <think>...</think> blocks from model output."""
    return re.sub(r'<think>.*?</think>\s*', '', text, flags=re.DOTALL).strip()


class ThinkingLM(dspy.LM):
    """Wrapper that strips <think> blocks from reasoning model output.

    DSPy expects clean structured output. Reasoning models prepend
    their chain-of-thought in <think> tags which breaks field parsing.
    This wrapper transparently removes them.
    """

    def __init__(self, base_lm: dspy.LM):
        # Don't call super().__init__ — we delegate everything to base_lm
        self._base = base_lm
        # Copy attributes DSPy checks
        self.model = base_lm.model
        self.model_type = getattr(base_lm, 'model_type', 'chat')
        self.history = base_lm.history
        self.kwargs = base_lm.kwargs

    def __call__(self, *args, **kwargs):
        results = self._base(*args, **kwargs)
        if isinstance(results, list):
            return [_strip_thinking(r) if isinstance(r, str) else r for r in results]
        if isinstance(results, str):
            return _strip_thinking(results)
        return results

    def __getattr__(self, name):
        # Proxy everything else to the base LM
        return getattr(self._base, name)


def _build_lm(resolved: ResolvedModel) -> dspy.LM:
    provider = resolved.provider.lower()
    if provider == "ollama":
        lm = dspy.LM(
            model=f"ollama_chat/{resolved.model_name}",
            api_base=resolved.base_url,
            temperature=resolved.temperature,
            max_tokens=resolved.max_tokens,
        )
    elif provider == "openai":
        lm = dspy.LM(
            model=resolved.model_name,
            api_key=resolved.api_key,
            temperature=resolved.temperature,
            max_tokens=resolved.max_tokens,
        )
    else:
        lm = dspy.LM(
            model=f"{provider}/{resolved.model_name}",
            api_key=resolved.api_key or None,
            api_base=resolved.base_url or None,
            temperature=resolved.temperature,
            max_tokens=resolved.max_tokens,
        )

    # Wrap reasoning models to strip <think> blocks
    # reasoning: -1=auto-detect, 0=never, 1=always
    should_wrap = resolved.reasoning == 1 or (
        resolved.reasoning == -1 and _is_reasoning_model(resolved.model_name)
    )
    if should_wrap:
        logger.info(f"  Wrapping {resolved.model_name} with ThinkingLM (strips <think> tags)")
        lm = ThinkingLM(lm)

    return lm


def configure(llm_config: LLMConfig):
    """Initialize all models. Idempotent."""
    global _configured
    if _configured:
        return
    default = llm_config.resolve("default")
    default_lm = _build_lm(default)
    _registry["default"] = default_lm

    for role in llm_config.role_models:
        if role == "default":
            continue
        resolved = llm_config.resolve(role)
        if resolved.model_name == default.model_name:
            _registry[role] = default_lm
        else:
            _registry[role] = _build_lm(resolved)
            logger.info(f"  {role} → {resolved.model_name}")

    dspy.configure(lm=default_lm)
    logger.info(f"LLM ready: {default.provider}/{default.model_name}")
    _configured = True


def get_lm(role: str = "default") -> Optional[dspy.LM]:
    return _registry.get(role) or _registry.get("default")


@contextlib.contextmanager
def use_lm(role: str = "default"):
    """Temporarily switch the active DSPy LM for a role."""
    lm = get_lm(role)
    if lm is None:
        yield
        return
    old = dspy.settings.lm
    try:
        dspy.settings.lm = lm
        yield
    finally:
        dspy.settings.lm = old
