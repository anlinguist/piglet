"""Should Piglet reply to this message in a shared thread?

Only shared threads ask. Piglet always answers in private threads, answers the first
message of any thread, and answers an @piglet mention or a "Piglet, jump in" tap
without asking. Otherwise a small structured-output call reads the recent
conversation and decides.

The classifier sees only message text (names and words, never bank data) and has no
tools, so it can't change what a turn may read. Decisions are logged without
message text; overrides ("jump in") are the eval set for tuning the threshold.

Its tokens count toward the poster's daily budget (``Decision.tokens``, added by
chat_routes), and someone over budget isn't classified: Piglet stays quiet.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Protocol

from .agent import usage_tokens
from .logs import log_event

logger = logging.getLogger(__name__)

THRESHOLD = 0.6
RECENT = 10
MENTION = re.compile(r"(?<![\w@])@?piglet\b", re.I)

PROMPT = """You decide whether Piglet, a money assistant in a group chat, should reply \
to the newest message. The chat includes the people in a shared space (named in brackets) and Piglet.

Reply = true when the newest message asks Piglet something, asks about money/spending/budgets/ \
accounts in a way Piglet can answer, or follows up on what Piglet just said.
Reply = false when people are talking to each other (logistics, jokes, reactions, "ok", "thanks" to \
each other) and Piglet adding something would be unwelcome.

Give your confidence that replying is right (0 to 1)."""

SCHEMA = {
    "type": "object",
    "properties": {"reply": {"type": "boolean"}, "confidence": {"type": "number"}},
    "required": ["reply", "confidence"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Decision:
    reply: bool
    reason: str          # mention | forced | private | first_message | classifier | classifier_error | over_budget
    confidence: float | None = None
    tokens: int = 0      # the classifier call's, for the poster's daily usage


class ClassifierBackend(Protocol):
    async def classify(self, transcript: str) -> dict[str, Any]: ...  # {reply, confidence, tokens?}


class ClassifierError(RuntimeError):
    def __init__(self, message: str, tokens: int) -> None:
        super().__init__(message)
        self.tokens = tokens  # spent anyway


class AnthropicClassifier:
    def __init__(self, client: Any, model: str, *, effort: str = "low") -> None:
        self._client = client
        self.model = model
        self._effort = effort

    async def classify(self, transcript: str) -> dict[str, Any]:
        resp = await self._client.messages.create(
            model=self.model, max_tokens=1024, system=PROMPT,
            output_config={"effort": self._effort, "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": transcript}],
        )
        tin, tout, _ = usage_tokens(getattr(resp, "usage", None))
        if resp.stop_reason in ("refusal", "max_tokens"):
            raise ClassifierError(f"classifier stopped: {resp.stop_reason}", tin + tout)
        try:
            out = json.loads(next(b.text for b in resp.content if getattr(b, "type", None) == "text"))
            return {"reply": out.get("reply"), "confidence": out.get("confidence", 0), "tokens": tin + tout}
        except (StopIteration, ValueError, AttributeError) as e:
            raise ClassifierError("classifier output unreadable", tin + tout) from e


def mentions_piglet(text: str) -> bool:
    return bool(MENTION.search(text))


async def should_reply(backend: ClassifierBackend | None, *, shared: bool, first_message: bool, forced: bool,
                       new_text: str, recent: list[tuple[str, str]], over_budget: bool = False) -> Decision:
    """``recent``: (speaker, text) pairs before the new message, oldest first; speaker is a
    member's name or "Piglet". The new message's speaker is the last element's author."""
    if not shared:
        return Decision(True, "private")
    if forced:
        return Decision(True, "forced")
    if first_message:
        return Decision(True, "first_message")
    if mentions_piglet(new_text):
        return Decision(True, "mention")
    if over_budget:  # the poster has used today's tokens: no classifier call
        return Decision(False, "over_budget")
    if backend is None:
        return Decision(False, "classifier_error")
    lines = [f"[{who}]: {text[:500]}" for who, text in recent[-RECENT:]]
    transcript = "Conversation so far:\n" + ("\n".join(lines[:-1]) or "(none)") + \
                 f"\n\nNewest message:\n{lines[-1] if lines else new_text[:500]}"
    try:
        out = await backend.classify(transcript)
        reply, conf = bool(out.get("reply")), float(out.get("confidence", 0))
    except Exception as e:  # never block the chat on the classifier
        log_event(logger, logging.WARNING, "reply_classifier_error", exc=type(e).__name__)
        return Decision(False, "classifier_error", tokens=int(getattr(e, "tokens", 0) or 0))
    decision = Decision(reply and conf >= THRESHOLD, "classifier", conf, int(out.get("tokens") or 0))
    log_event(logger, logging.INFO, "reply_decision", reply=decision.reply, confidence=round(conf, 2))
    return decision
