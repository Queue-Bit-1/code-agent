"""
Domain registry: selects the best adapter for a given task.

Adapters register themselves at import time. The registry scores
each adapter against the task and picks the highest confidence.
"""
import logging
from typing import List, Type

from agent.domains.base import DomainAdapter, NullDomain

logger = logging.getLogger(__name__)

_adapters: List[DomainAdapter] = []


def register(adapter: DomainAdapter):
    """Register a domain adapter instance."""
    _adapters.append(adapter)
    logger.debug(f"Registered domain adapter: {adapter.name}")


def detect(task: str) -> DomainAdapter:
    """Pick the best adapter for a task. Falls back to NullDomain."""
    if not _adapters:
        _load_builtin()

    best, best_score = NullDomain(), 0.0
    for adapter in _adapters:
        try:
            score = adapter.detect(task)
            if score > best_score:
                best, best_score = adapter, score
        except Exception as e:
            logger.warning(f"Adapter {adapter.name} detect() failed: {e}")

    logger.info(f"Domain: {best.name} (confidence={best_score:.2f})")
    return best


def _load_builtin():
    """Import built-in domain adapters so they auto-register."""
    try:
        from agent.domains.minecraft import adapter  # noqa: F401
    except ImportError:
        pass
