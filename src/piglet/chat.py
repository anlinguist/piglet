"""Detached agent turns and live updates.

A turn runs as its own task, independent of the HTTP request that started it, so a phone
that backgrounds the app still gets the reply saved; clients re-attach with
``events?from=N``. One turn at a time per thread, at most ``max_concurrent`` server-wide.

``Hub`` fans out live events (new messages, turns starting and finishing, log entries,
proposal decisions) to each signed-in client, filtered by audience: a subscriber only
receives events about threads and log entries they can read.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

from .agent import Agent, TurnRequest
from .scope import Audience

KEEP_FINISHED = 300
HEARTBEAT = 15.0
MAX_SUBSCRIBERS = 500  # backstop; MAX_PER_USER is what keeps one person from crowding out others
# Streams per (space, user). It only bounds abuse: EventSource reconnects a stream that's ended,
# so a cap below someone's real tabs and devices would have them end each other in a loop. A new
# one past it ends one of that person's stalled streams (a full queue nobody reads), else the oldest.
MAX_PER_USER = 20
QUEUE_SIZE = 500


class TurnBusy(Exception):
    def __init__(self, turn_id: str) -> None:
        super().__init__(turn_id)
        self.turn_id = turn_id


@dataclass
class Turn:
    id: str
    thread_id: str
    audience: Audience
    created: float
    events: list[dict[str, Any]] = field(default_factory=list)
    done: bool = False
    finished_at: float = 0.0
    result: dict[str, Any] | None = None
    _subs: list[asyncio.Queue] = field(default_factory=list, repr=False)
    _finished: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _task: asyncio.Task | None = field(default=None, repr=False)

    def emit(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        for q in self._subs:
            q.put_nowait(event)

    def close(self) -> None:
        self.done = True
        self.finished_at = time.time()
        self._finished.set()
        for q in self._subs:
            q.put_nowait(None)

    async def wait(self) -> dict[str, Any] | None:
        await self._finished.wait()
        return self.result


class Hub:
    def __init__(self) -> None:
        self._subs: dict[int, tuple[str, str, asyncio.Queue]] = {}
        self._next = 0

    def subscribe(self, space_id: str, user_id: str) -> tuple[int, asyncio.Queue]:
        mine = [k for k, (sid, uid, _) in self._subs.items() if sid == space_id and uid == user_id]
        if len(mine) >= MAX_PER_USER:
            self._end(self._victim(mine))
        if len(self._subs) >= MAX_SUBSCRIBERS:
            # Full overall: a stalled stream if there is one, else one of whoever has the most.
            per: dict[tuple[str, str], list[int]] = {}
            for k, (sid, uid, _) in self._subs.items():
                per.setdefault((sid, uid), []).append(k)
            stalled = [k for k, (_, _, q) in self._subs.items() if q.full()]
            self._end(min(stalled) if stalled else self._victim(max(per.values(), key=len)))
        self._next += 1
        q: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._subs[self._next] = (space_id, user_id, q)
        return self._next, q

    def unsubscribe(self, sub_id: int) -> None:
        self._subs.pop(sub_id, None)

    def _victim(self, sub_ids: list[int]) -> int:
        stalled = [k for k in sub_ids if self._subs[k][2].full()]
        return min(stalled or sub_ids)

    def _end(self, sub_id: int) -> None:
        _, _, q = self._subs.pop(sub_id)
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(None)

    def drop(self, space_id: str, user_id: str | None) -> None:
        """End the streams of someone removed from a space (user_id None: everyone, space deleted)."""
        for sub_id, (sid, uid, q) in list(self._subs.items()):
            if sid == space_id and (user_id is None or uid == user_id):
                self._end(sub_id)

    def live_users(self, space_id: str) -> set[str]:
        """People with the app open in this space right now (a live stream)."""
        return {uid for sid, uid, _ in self._subs.values() if sid == space_id}

    def publish(self, audience: Audience, event: dict[str, Any]) -> None:
        for sid, uid, q in list(self._subs.values()):
            if audience.can_read(sid, uid):
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(event)


class ChatRunner:
    def __init__(self, agent: Agent, hub: Hub, *, max_concurrent: int = 2,
                 on_finished: Callable[[Turn], None] | None = None) -> None:
        self.agent = agent
        self.hub = hub
        self._max = max_concurrent
        self._sem: asyncio.Semaphore | None = None
        self._turns: dict[str, Turn] = {}
        self._active: dict[str, str] = {}  # thread_id -> running turn id
        self._tasks: set[asyncio.Task] = set()
        self._on_finished = on_finished

    def _prune(self) -> None:
        t = time.time()
        for tid, turn in list(self._turns.items()):
            if turn.done and t - turn.finished_at > KEEP_FINISHED:
                del self._turns[tid]

    def active(self, thread_id: str) -> Turn | None:
        tid = self._active.get(thread_id)
        turn = self._turns.get(tid) if tid else None
        return turn if turn is not None and not turn.done else None

    def get(self, turn_id: str) -> Turn | None:
        return self._turns.get(turn_id)

    def start(self, req: TurnRequest, audience: Audience) -> Turn:
        self._prune()
        running = self.active(req.thread_id)
        if running is not None:
            raise TurnBusy(running.id)
        if self._sem is None:
            self._sem = asyncio.Semaphore(self._max)
        turn = Turn("t" + secrets.token_hex(8), req.thread_id, audience, time.time())
        self._turns[turn.id] = turn
        self._active[req.thread_id] = turn.id
        sem = self._sem
        self.hub.publish(audience, {"type": "turn-started", "threadId": req.thread_id, "turnId": turn.id})

        async def go() -> None:
            try:
                async with sem:
                    turn.result = await self.agent.run(req, turn.emit)
            except asyncio.CancelledError:
                pass
            except Exception as e:  # agent.run handles its own errors; this is a backstop
                turn.emit({"type": "result", "response": {"status": "error",
                           "error": f"Internal error ({type(e).__name__})", "steps": 0}})
            finally:
                turn.close()
                if self._active.get(req.thread_id) == turn.id:
                    del self._active[req.thread_id]
                self.hub.publish(audience, {"type": "turn-finished", "threadId": req.thread_id,
                                            "turnId": turn.id,
                                            "messageId": (turn.result or {}).get("message_id")})
                if self._on_finished:
                    self._on_finished(turn)

        task = asyncio.get_running_loop().create_task(go())
        turn._task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return turn

    def cancel(self, turn_id: str) -> bool:
        turn = self._turns.get(turn_id)
        if turn is None or turn.done or turn._task is None:
            return False
        turn._task.cancel()
        return True

    async def stop(self, thread_id: str) -> bool:
        """Cancel the thread's running turn and wait until it has wound down, so nothing of it
        is saved or sent afterwards (deleting a conversation)."""
        turn = self.active(thread_id)
        if turn is None or turn._task is None:
            return False
        turn._task.cancel()
        await asyncio.wait({turn._task})
        return True

    async def events(self, turn: Turn, start: int = 0) -> AsyncIterator[dict[str, Any] | None]:
        """Replay from ``start``, then follow live events. Yields None as a heartbeat."""
        q: asyncio.Queue = asyncio.Queue()
        for e in turn.events[start:]:
            q.put_nowait(e)
        if turn.done:
            q.put_nowait(None)
        else:
            turn._subs.append(q)
        try:
            while True:
                try:
                    e = await asyncio.wait_for(q.get(), timeout=HEARTBEAT)
                except TimeoutError:
                    yield None
                    continue
                if e is None:
                    return
                yield e
        finally:
            with contextlib.suppress(ValueError):
                turn._subs.remove(q)

    async def wait_idle(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
