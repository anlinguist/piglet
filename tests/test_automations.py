"""Automations: proposed by Piglet, accepted by a member, run on schedule as a read-only log
turn for the audience of the conversation they were made in."""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import anyio
import pytest

from piglet import automations, proposals
from piglet import conversation as cv
from piglet.agent import Agent
from piglet.chat import Hub
from piglet.proactive import Proactive, automations_due

from .conftest import FakeBackend, block_text
from .test_agent_tools import tools_for

TZ = ZoneInfo("America/Denver")
FRIDAY_6PM = datetime(2026, 10, 16, 18, 5, tzinfo=TZ).timestamp()
EVERY_FRIDAY = {"title": "Eating out this week", "instruction": "How much we spent eating out in the last 7 days.",
                "cadence": "weekly", "weekday": "Friday", "day_of_month": 0, "hour": 18}


def propose_and_accept(home, thread, who, args=EVERY_FRIDAY):
    out = tools_for(home, thread).dispatch("propose_automation", args)
    return out, proposals.decide(home.db, out["proposal_id"], who.id, accept=True)


def test_an_accepted_automation_runs_on_schedule_once(home):
    shared = cv.create_thread(home.db, home.sid, home.alex.id, shared=True)
    out, decided = propose_and_accept(home, shared, home.sam)
    assert out["summary"] == ("Every Friday at 6 PM, Piglet posts “Eating out this week” in the log, for everyone in "
                              "the space: How much we spent eating out in the last 7 days.")
    assert decided["status"] == "accepted"
    [auto] = tools_for(home, shared).dispatch("automations", {})["automations"]
    assert (auto["when"], auto["shared"]) == ("Every Friday at 6 PM", True)

    assert automations_due(home.db, datetime(2026, 10, 15, 18, 5, tzinfo=TZ).timestamp()) == []  # Thursday
    assert automations_due(home.db, datetime(2026, 10, 16, 17, 55, tzinfo=TZ).timestamp()) == []  # too early
    backend = FakeBackend([block_text("**$84 eating out this week.**")])
    p = Proactive(home.path, Hub(), agent=Agent(home.path, backend, clock=lambda: FRIDAY_6PM), clock=lambda: FRIDAY_6PM)
    anyio.run(p.tick)
    row = home.db.execute("SELECT * FROM log_entries WHERE label = 'automation' AND kind = 'summary'").fetchone()
    assert row["audience"] == "shared" and row["text"] == "**$84 eating out this week.**"
    assert json.loads(row["payload_json"])["title"] == "Eating out this week"
    assert "propose_automation" not in {t["name"] for t in backend.calls[0]["tools"]}  # read-only
    anyio.run(p.tick)  # once per Friday
    assert home.db.execute("SELECT count(*) FROM log_entries WHERE label = 'automation' AND kind = 'summary'").fetchone()[0] == 1


def test_a_private_automation_stays_private_and_can_be_removed(home):
    mine = cv.create_thread(home.db, home.sid, home.alex.id, shared=False)
    out, _ = propose_and_accept(home, mine, home.alex, {**EVERY_FRIDAY, "title": "My golf spending"})
    assert out["summary"].endswith("just for you: How much we spent eating out in the last 7 days.")
    notes = home.db.execute("SELECT audience, audience_user_id FROM log_entries WHERE kind = 'piglet_note' "
                                 "AND label IS NOT 'welcome'").fetchall()
    assert [tuple(n) for n in notes] == [("private", home.alex.id)]  # its note doesn't reach Sam
    sams = cv.create_thread(home.db, home.sid, home.sam.id, shared=True)
    assert tools_for(home, sams).dispatch("automations", {})["automations"] == []
    [auto] = tools_for(home, mine).dispatch("automations", {})["automations"]
    rm = tools_for(home, mine).dispatch("propose_remove_automation", {"automation_id": auto["id"]})
    assert proposals.decide(home.db, rm["proposal_id"], home.alex.id, accept=True)["status"] == "accepted"
    assert tools_for(home, mine).dispatch("automations", {})["automations"] == []
    notes = home.db.execute("SELECT audience, audience_user_id FROM log_entries WHERE kind = 'piglet_note' "
                            "AND label IS NOT 'welcome'").fetchall()
    assert [tuple(n) for n in notes] == [("private", home.alex.id)] * 2  # nor does its removal's


def test_stopping_a_shared_automation_in_a_private_thread_tells_the_space(home):
    """The post stops for everyone, and the note only repeats the automation's own title and schedule."""
    shared = cv.create_thread(home.db, home.sid, home.alex.id, shared=True)
    propose_and_accept(home, shared, home.alex)
    mine = cv.create_thread(home.db, home.sid, home.sam.id, shared=False)
    [auto] = tools_for(home, mine).dispatch("automations", {})["automations"]
    rm = tools_for(home, mine).dispatch("propose_remove_automation", {"automation_id": auto["id"]})
    proposals.decide(home.db, rm["proposal_id"], home.sam.id, accept=True)
    alex_sees = [e["text"] for e in cv.log(home.db, home.sid, home.alex.id) if e["kind"] == "piglet_note"]
    assert "Sam accepted: Stop “Eating out this week” (every friday at 6 pm)" in alex_sees


@pytest.mark.parametrize("bad, error", [
    ({"cadence": "hourly"}, "cadence"), ({"weekday": "Fri"}, "weekday"), ({"hour": 24}, "hour"),
    ({"title": ""}, "title"), ({"cadence": "monthly", "day_of_month": 31}, "day_of_month"),
])
def test_bad_schedules_are_refused(bad, error):
    with pytest.raises(automations.AutomationError, match=error):
        automations.clean({**EVERY_FRIDAY, **bad})
