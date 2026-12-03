"""JEV adapter: Thread State → one system_one request → parsed answers."""

import os
import time
from dataclasses import dataclass, field
from functools import lru_cache

from agent.classify.questions import build_questions
from agent.gmail.normalize import ThreadState
from agent.tracing import jev_system_one


@dataclass
class JevAnswers:
    nouls: dict[str, float]
    intent: str
    intent_probs: dict[str, float]
    intent_confidence: float
    urgency_score: float
    urgency_probs: dict[int, float]
    urgency_confidence: float
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    raw: dict = field(default_factory=dict, repr=False)

    @property
    def intent_prob(self) -> float:
        return self.intent_probs.get(self.intent, 0.0)

    @property
    def p_urgent(self) -> float:
        """Probability of the top urgency level (blocked / within hours)."""
        return self.urgency_probs.get(max(self.urgency_probs), 0.0) if self.urgency_probs else 0.0

    def noul(self, key: str, default: float = 0.0) -> float:
        return self.nouls.get(key, default)

    @classmethod
    def from_raw(cls, raw: dict) -> "JevAnswers":
        """Parse the JSON form of a SystemOneResponse (also what we store in jev_results)."""
        answers = raw.get("answers", {})
        nouls = {k: float(a["noul"]) for k, a in answers.items() if a.get("type") == "noul"}
        intent = answers.get("intent", {})
        urgency = answers.get("urgency", {})
        usage = raw.get("usage") or {}
        return cls(
            nouls=nouls,
            intent=intent.get("choice", "other"),
            intent_probs={k: float(v) for k, v in (intent.get("probabilities") or {}).items()},
            intent_confidence=float(intent.get("confidence") or 0.0),
            urgency_score=float(urgency.get("score") or 0.0),
            urgency_probs={int(k): float(v) for k, v in (urgency.get("probabilities") or {}).items()},
            urgency_confidence=float(urgency.get("confidence") or 0.0),
            model=raw.get("model", ""),
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            raw=raw,
        )


@lru_cache
def _client():
    from typesafe_sdk import TypeSafeClient

    return TypeSafeClient(model=os.getenv("JEV_MODEL", "jev-latest").strip() or "jev-latest", timeout=60)


def ask_jev(state: ThreadState) -> tuple[JevAnswers, int]:
    """Returns (answers, latency_ms). Raises on API errors (caller falls back)."""
    started = time.monotonic()
    response = jev_system_one(_client(), state.to_state(), build_questions())
    latency = int((time.monotonic() - started) * 1000)
    return JevAnswers.from_raw(response.model_dump(mode="json")), latency
