from __future__ import annotations

import anyio

from piglet.classifier import mentions_piglet, should_reply


class Fake:
    def __init__(self, out=None, exc=None):
        self.out, self.exc, self.seen = out, exc, []

    async def classify(self, transcript):
        self.seen.append(transcript)
        if self.exc:
            raise self.exc
        return self.out


def decide(backend, **kw):
    args = dict(shared=True, first_message=False, forced=False, new_text="see you at 6",
                recent=[("Alex", "dinner?"), ("Sam", "see you at 6")])
    args.update(kw)
    return anyio.run(lambda: should_reply(backend, **args))


def test_shortcuts_skip_the_classifier():
    f = Fake({"reply": False, "confidence": 1})
    assert decide(f, shared=False).reason == "private"
    assert decide(f, forced=True).reason == "forced"
    assert decide(f, first_message=True).reason == "first_message"
    assert decide(f, new_text="@piglet how much on dining?").reason == "mention"
    assert f.seen == []


def test_classifier_and_threshold():
    assert decide(Fake({"reply": True, "confidence": 0.9})).reply is True
    assert decide(Fake({"reply": True, "confidence": 0.4})).reply is False
    assert decide(Fake({"reply": False, "confidence": 0.9})).reply is False
    f = Fake({"reply": False, "confidence": 0.9})
    decide(f)
    assert "[Sam]: see you at 6" in f.seen[0] and "[Alex]: dinner?" in f.seen[0]


def test_classifier_failure_means_quiet():
    d = decide(Fake(exc=RuntimeError("x")))
    assert (d.reply, d.reason) == (False, "classifier_error")
    assert decide(None).reply is False


def test_mentions():
    assert mentions_piglet("hey Piglet, what's left?") and mentions_piglet("@piglet")
    assert not mentions_piglet("piglets are cute") and not mentions_piglet("email me@piglet.com")


def test_over_budget_skips_the_classifier():
    f = Fake({"reply": True, "confidence": 0.9, "tokens": 50})
    d = decide(f, over_budget=True)
    assert (d.reply, d.reason, d.tokens) == (False, "over_budget", 0) and f.seen == []
    # A mention still starts a turn, which answers with today's limit itself (agent.py).
    assert decide(f, over_budget=True, new_text="@piglet dining?").reason == "mention"
    assert decide(f).tokens == 50


def test_anthropic_classifier_reports_its_tokens_even_when_it_fails():
    from types import SimpleNamespace as NS

    from piglet.classifier import AnthropicClassifier

    class Client:
        def __init__(self, resp):
            self.messages = NS(create=self.create)
            self.resp = resp

        async def create(self, **kw):
            return self.resp
    usage = NS(input_tokens=400, output_tokens=12, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    ok = NS(stop_reason="end_turn", usage=usage, content=[NS(type="text", text='{"reply": true, "confidence": 0.8}')])
    d = decide(AnthropicClassifier(Client(ok), "m"))
    assert (d.reply, d.tokens) == (True, 412)
    for bad in (NS(stop_reason="max_tokens", usage=usage, content=[]),
                NS(stop_reason="end_turn", usage=usage, content=[NS(type="text", text="not json")])):
        d = decide(AnthropicClassifier(Client(bad), "m"))
        assert (d.reply, d.reason, d.tokens) == (False, "classifier_error", 412)
