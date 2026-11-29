"""AI provider abstraction (Phase 13).

Core operations never depend on a model provider: every AI feature has a deterministic,
rule-based path that works with no provider at all. A provider may only *assist* - today
the single assisted task is mapping a free-text analytics question to one of the APPROVED
intents (``app/ai/questions.py``); its output is validated against the catalogue and
discarded if invalid (fallback to the rule parser).

Providers:
* ``RulesOnlyProvider`` (default): no model; ``name='rules'``.
* ``MockProvider``: deterministic test double (automated tests, evaluation harness).
* A live provider (e.g. an LLM API) is NOT implemented or enabled. Adding one requires
  owner approval, a data-processing review, credentials in the host secret store
  (never in source or the frontend bundle) and ``COURIER_AI_PROVIDER=<name>``. It must
  implement :class:`AIProvider`, receive only the question text plus the intent
  catalogue (no tenant records), and is subject to the same validation and audit.
"""
from __future__ import annotations

import os
from typing import Any, Optional, Protocol


class ProviderUnavailable(Exception):
    pass


class AIProvider(Protocol):
    name: str
    model_version: str

    def classify_question(self, question: str, intents: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
        """Return {"intent": <id>, "period": <id>} or None. Must not see tenant data."""


class RulesOnlyProvider:
    name = "rules"
    model_version = "rules-v1"

    def classify_question(self, question: str, intents: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
        return None


class MockProvider:
    """Deterministic double. ``responses`` maps a lower-cased question to an output (or an Exception)."""
    name = "mock"
    model_version = "mock-1"

    def __init__(self, responses: Optional[dict[str, Any]] = None) -> None:
        self.responses = responses or {}
        self.calls: list[str] = []

    def classify_question(self, question: str, intents: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
        self.calls.append(question)
        out = self.responses.get(question.strip().lower())
        if isinstance(out, Exception):
            raise out
        return out


def build_provider() -> AIProvider:
    name = (os.getenv("COURIER_AI_PROVIDER") or "rules").strip().lower()
    if name == "rules":
        return RulesOnlyProvider()
    raise RuntimeError(f"AI provider '{name}' is not available: no live provider has been approved or implemented")
