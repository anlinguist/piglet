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
