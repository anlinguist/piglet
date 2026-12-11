"""App API for the space log, threads, messages, turns, proposals and memory.

Same rules as every /app/api route (see server.py): Host check, the user from the session
only, Origin + JSON on mutations, a body cap, generic 500s. Database work runs on a
worker thread with its own connection; starting a turn happens back on the event loop.

All under /app/api/spaces/{space}; membership of that space is checked on every request,
and an object id from another space is "not found".

    GET    /log?before=                   the space log as this user sees it, a page at a time (newest
                                          first): {entries, more (older ones exist), earlier (some
                                          predate your joining by invite; conversation.log_page)}
    GET    /threads                       threads this user can read
    GET    /attention                     {proposals: [{threadId, threadTitle, shared, createdAt, proposal}]}:
                                          the proposals this user can decide (home's attention sheet)
    POST   /threads                       {shared, title?, seedLogEntryId?, text?, attachments?}
    PATCH  /threads/{id}                  {title?, archived?}
    DELETE /threads/{id}                  delete it (yours, or any shared one if you're an owner)
    GET    /threads/{id}/messages?before=  (or ?from=start&limit=N: how it opened, for the peek)
    POST   /threads/{id}/messages         {text, attachments?, jumpIn?}: post, then maybe start a Piglet
                                          turn. attachments: ids of your own unsent uploads (up to 4);
                                          text may be empty when there are some
    POST   /attachments?name=             raw file body (up to 10 MB): an upload only you can open until
                                          you send it -> 201 {id, name, kind, mime, size, width, height,
                                          pages, thumb} (attachments.py checks it by content)
    GET    /attachments/{id}?thumb=1      the file (or a PDF's first-page PNG), to whoever can read its
                                          thread (its uploader, before it's sent); else 404
    DELETE /attachments/{id}              take back an unsent upload
    POST   /threads/{id}/jump-in          ask Piglet to reply now (shared threads)
    GET    /turns/{id}/events?from=       NDJSON stream of a running or recent turn
    POST   /turns/{id}/cancel
    POST   /proposals/{id}/accept | /decline
    GET    /memories                      what Piglet remembers that this user can see
    DELETE /memories/{id}
    GET    /events                        Server-Sent Events: live updates in this space for this user
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from . import attachments, conversation, demo, proposals, purge
from .agent import TurnRequest
from .chat import TurnBusy
from .classifier import should_reply
from .ids import valid_id
from .passkeys import Locked
from .spaces import AccessError, is_demo, members, role
from .logs import log_event
from .scope import Audience
from .views import entry_view, message_view, proposals_for, thread_view
from .webauth import BodyTooLarge, read_body
from .db import transaction

logger = logging.getLogger(__name__)

MAX_BODY = 16 * 1024
SSE_HEARTBEAT = 20.0
MESSAGES_PER_MINUTE = 20  # per person, across their spaces: well above typing, a bound on scripted posting


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Who:
    user_id: str
    space_id: str


def _err(status: int, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": message, **extra}, status_code=status)


def build_chat_routes(svc: Any, db_open: Callable[[], sqlite3.Connection],
                      host_ok: Callable[[Request], bool]) -> list[Route]:
    runner = svc.runner  # None when no Anthropic key is configured
    hub = svc.hub
    posted: dict[str, deque[float]] = {}  # user id -> when their recent messages were posted

    def too_fast(user_id: str) -> bool:
        t = time.monotonic()
        recent = posted.setdefault(user_id, deque())
        while recent and t - recent[0] >= 60:
            recent.popleft()
        if len(recent) >= MESSAGES_PER_MINUTE:
            return True
        recent.append(t)
        return False

    async def prelude(request: Request, *, mutating: bool,
                      upload: bool = False) -> tuple[Who | None, dict[str, Any], Response | None]:
        if not host_ok(request):
            return None, {}, _err(400, "bad host")
        if upload:
            # A file is sent as application/octet-stream, which (like JSON) a page on another
            # origin can't send without a CORS preflight that we never answer.
            ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
            if request.headers.get("origin", "") != svc.settings.public_base_url or ctype != "application/octet-stream":
                return None, {}, _err(403, "bad origin")
        elif mutating and not svc.auth.check_origin(request):
            return None, {}, _err(403, "bad origin")
        body: dict[str, Any] = {}
        if upload:  # a file: raw bytes (the same guards, a larger cap, no JSON)
            try:
                body = {"data": await read_body(request, attachments.MAX_UPLOAD)}
            except BodyTooLarge:
                return None, {}, _err(413, "That file is too large (up to 10 MB).")
        elif mutating:
            try:
                raw = await read_body(request, MAX_BODY)
            except BodyTooLarge:
                return None, {}, _err(413, "request too large")
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                return None, {}, _err(400, "invalid JSON")
            if not isinstance(body, dict):
                return None, {}, _err(400, "expected a JSON object")

        def who() -> Who | Locked | None:
            db = db_open()
            try:
                uid = svc.auth.user_for(db, request)
                if uid is None:
                    return None
                if svc.passkeys is not None:  # the app lock (passkeys.py)
                    try:
                        svc.passkeys.require_unlocked(db, uid, svc.auth.session_hash(request))
                    except Locked as e:
                        return e
                sid = request.path_params.get("space", "")
                if not (valid_id(sid, "sp") and role(db, sid, uid)):
                    return Who(uid, "")
                demo.touch(db, sid, uid)  # a demo in use isn't swept (retention.sweep)
                return Who(uid, sid)
            finally:
                db.close()
        w = await anyio.to_thread.run_sync(who)
        if w is None:
            return None, {}, _err(401, "sign in required")
        if isinstance(w, Locked):
            return None, {}, _err(403, str(w), code="locked", hasPasskey=w.has_passkey)
        if not w.space_id:
            return None, {}, _err(404, "space not found")
        return w, body, None

    def same_space(db: sqlite3.Connection, w: Who, table: str, object_id: Any, what: str) -> None:
        """Objects are addressed under their space's path; one from another space is 'not found'."""
        row = db.execute(f"SELECT space_id FROM {table} WHERE id = ?", (str(object_id),)).fetchone()
        if row is None or row["space_id"] != w.space_id:
            raise ApiError(404, f"{what} not found")

    async def in_db(fn: Callable[[sqlite3.Connection], Any]) -> Any:
        def run() -> Any:
            db = db_open()
            try:
                return fn(db)
            finally:
                db.close()
        return await anyio.to_thread.run_sync(run)

    def endpoint(handler: Callable[[Request, Who, dict[str, Any]], Any], *, mutating: bool, upload: bool = False):
        async def ep(request: Request) -> Response:
            w, body, early = await prelude(request, mutating=mutating, upload=upload)
            if early is not None:
                return early
            try:
                out = await handler(request, w, body)
                return out if isinstance(out, Response) else JSONResponse(out)
            except ApiError as e:
                return _err(e.status, str(e))
            except (conversation.ConversationError, proposals.ProposalError) as e:
                return _err(404 if "not found" in str(e) else 400, str(e))
            except AccessError as e:
                return _err(403, str(e))
            except attachments.AttachmentNotFound as e:
                return _err(404, str(e))
            except ValueError as e:  # attachments.AttachmentError too
                return _err(400, str(e))
            except Exception as e:
                log_event(logger, logging.ERROR, "api_error", path=request.url.path, exc=type(e).__name__)
                return _err(500, "internal error")
        return ep

    # --------------------------------------------------------------- turns --
    async def maybe_reply(w: Who, thread: dict[str, Any], message_id: str | None, text: str, *,
                          forced: bool) -> dict[str, Any]:
        """Decide whether Piglet answers, and start the turn if so."""
        if runner is None:
            return {"reply": False, "reason": "agent_disabled", "turnId": None}
        shared = thread["audience"] == "shared"

        def recent(db: sqlite3.Connection) -> tuple[list[tuple[str, str]], int, int, bool, bool]:
            names = {m.id: m.display_name for m in members(db, thread["space_id"])}
            msgs = conversation.messages(db, thread["id"], limit=10)
            files = attachments.for_messages(db, [m["id"] for m in msgs])
            pairs = [(names.get(m["author_user_id"], "Member") if m["author_kind"] == "user" else "Piglet",
                      " ".join(x for x in (m["text"], attachments.summary(files.get(m["id"], []))) if x))
                     for m in msgs]
            over = runner.agent.over_budget(db, w.user_id, thread["space_id"])
            return pairs, len(msgs), len(names), is_demo(db, thread["space_id"]), over
        pairs, count, people, demo, over = await in_db(recent)
        # Demo spaces decide on the demo model (DEMO_AGENT_MODEL), like their turns.
        classifier = (getattr(svc, "demo_classifier", None) or svc.classifier) if demo else svc.classifier
        # In a space of one, nobody else is in the conversation: always answer, like a private thread.
        decision = await should_reply(classifier, shared=shared and people > 1, first_message=count <= 1,
                                      forced=forced, new_text=text, recent=pairs, over_budget=over)
        if decision.tokens:  # the classifier's call counts toward the poster's daily budget
            await in_db(lambda db: runner.agent.count_tokens(db, w.user_id, thread["space_id"], decision.tokens))
        if not decision.reply:
            return {"reply": False, "reason": decision.reason, "turnId": None}
        aud = Audience(thread["space_id"]) if shared else Audience(thread["space_id"],
                                                                        thread["audience_user_id"])
        try:
            turn = runner.start(TurnRequest(thread["id"], w.user_id, message_id), aud)
        except TurnBusy as e:
            return {"reply": True, "reason": "busy", "turnId": e.turn_id}
        return {"reply": True, "reason": decision.reason, "turnId": turn.id}

    def publish_message(thread: dict[str, Any], msg: dict[str, Any]) -> None:
        aud = (Audience(thread["space_id"]) if thread["audience"] == "shared"
               else Audience(thread["space_id"], thread["audience_user_id"]))
        hub.publish(aud, {"type": "message", "threadId": thread["id"], "message": msg})  # files' names: same audience
        if thread["audience"] == "shared" and getattr(svc, "messages", None) is not None:
            svc.messages.notify(thread["space_id"], thread["id"], msg["id"])  # the others get a push

    # ------------------------------------------------------------ handlers --
    async def get_log(request: Request, w: Who, body: dict[str, Any]) -> Any:
        before = request.query_params.get("before") or None
        rows, more, earlier = await in_db(lambda db: conversation.log_page(db, w.space_id, w.user_id, before=before))
        return {"entries": [entry_view(r) for r in rows], "more": more, "earlier": earlier}

    async def list_threads(request: Request, w: Who, body: dict[str, Any]) -> Any:
        archived = request.query_params.get("archived") == "1"
        rows, pending = await in_db(lambda db: (
            conversation.list_threads(db, w.space_id, w.user_id, include_archived=archived),
            conversation.pending_proposals(db, w.space_id, w.user_id)))
        return {"threads": [thread_view(r, runner.active(r["id"]).id if runner and runner.active(r["id"]) else None,
                                        pending.get(r["id"], 0))
                            for r in rows]}

    async def get_attention(request: Request, w: Who, body: dict[str, Any]) -> Any:
        # Home's attention sheet: the proposals this person can decide, each with its conversation.
        # "Which piggy bank?" questions and banks to reconnect the app already has (the log, /me).
        rows = await in_db(lambda db: conversation.attention_proposals(db, w.space_id, w.user_id))
        return {"proposals": rows}

    async def create_thread(request: Request, w: Who, body: dict[str, Any]) -> Any:
        shared = body.get("shared", True)
        if not isinstance(shared, bool):
            raise ValueError("shared must be true or false")
        title = body.get("title") or ""
        text = body.get("text")
        files = body.get("attachments") or []
        if not isinstance(title, str) or (text is not None and not isinstance(text, str)):
            raise ValueError("title and text must be strings")
        if text is not None and len(text) > conversation.MESSAGE_MAX:
            raise ValueError(f"messages are limited to {conversation.MESSAGE_MAX} characters")
        if too_fast(w.user_id):  # a new conversation counts like a message
            raise ApiError(429, "You're sending messages very quickly. Try again in a minute.")

        def run(db: sqlite3.Connection) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
            with transaction(db):  # a refused file leaves no thread behind
                t = conversation.create_thread(db, w.space_id, w.user_id, shared=shared, title=title,
                                               seed_log_entry_id=body.get("seedLogEntryId"))
                card = db.execute("SELECT * FROM log_entries WHERE thread_id = ? AND kind = 'thread_card'",
                                  (t["id"],)).fetchone()
                msg = None
                if (text and text.strip()) or files:
                    m = conversation.add_message(db, t, author_kind="user", author_user_id=w.user_id,
                                                 text=text or "", with_files=bool(files))
                    attachments.attach(db, t, m["id"], w.user_id, files)
                    msg = message_view(m, files=attachments.for_messages(db, [m["id"]]))
            return dict(t), msg, entry_view(card) if card else None
        thread, msg, card = await in_db(run)
        aud = Audience(w.space_id) if thread["audience"] == "shared" else Audience(w.space_id, w.user_id)
        if card:
            hub.publish(aud, {"type": "log", "entry": card})
        reply = None
        if msg:
            publish_message(thread, msg)
            said = (text or "").strip() or attachments.summary(msg["attachments"])
            reply = await maybe_reply(w, thread, msg["id"], said, forced=False)
        return {"thread": thread_view(thread), "message": msg, "reply": reply}

    async def patch_thread(request: Request, w: Who, body: dict[str, Any]) -> Any:
        title, archived = body.get("title"), body.get("archived")
        if (title is not None and not isinstance(title, str)) or (archived is not None and not isinstance(archived, bool)):
            raise ValueError("title must be a string and archived a boolean")
        def run(db: sqlite3.Connection) -> Any:
            same_space(db, w, "threads", request.path_params["id"], "thread")
            return conversation.update_thread(db, request.path_params["id"], w.user_id, title=title, archived=archived)
        row = await in_db(run)
        return {"thread": thread_view(row)}

    async def delete_thread(request: Request, w: Who, body: dict[str, Any]) -> Any:
        tid = request.path_params["id"]

        def check(delete: bool) -> Any:
            def run(db: sqlite3.Connection) -> Any:
                same_space(db, w, "threads", tid, "thread")
                try:
                    return (purge.delete_thread if delete else purge.deletable_thread)(db, w.space_id, w.user_id, tid)
                except AccessError as e:  # someone else's private conversation doesn't exist for you
                    raise ApiError(404 if "not found" in str(e) else 403, str(e)) from None
            return run
        # Permission first, so a refused delete can't cut off a reply in someone else's
        # conversation; then Piglet stops replying (and is done saving) before the thread goes.
        await in_db(check(delete=False))
        if runner is not None:
            await runner.stop(tid)
        row = await in_db(check(delete=True))
        aud = Audience(w.space_id) if row["audience"] == "shared" else Audience(w.space_id, row["audience_user_id"])
        hub.publish(aud, {"type": "thread-deleted", "threadId": tid})
        return {"ok": True}

    async def get_messages(request: Request, w: Who, body: dict[str, Any]) -> Any:
        before = request.query_params.get("before") or None
        from_start = request.query_params.get("from") == "start"
        limit = request.query_params.get("limit") or "50"
        if not limit.isdigit():
            raise ValueError("limit must be a number")

        def run(db: sqlite3.Connection) -> Any:
            same_space(db, w, "threads", request.path_params["id"], "thread")
            t = conversation.get_thread(db, request.path_params["id"], w.user_id)
            rows = conversation.messages(db, t["id"], before=before, limit=int(limit), from_start=from_start)
            props = proposals_for(db, rows)
            files = attachments.for_messages(db, [r["id"] for r in rows])
            return t, [message_view(r, props, files) for r in rows]
        t, msgs = await in_db(run)
        active = runner.active(t["id"]) if runner else None
        return {"thread": thread_view(t, active.id if active else None), "messages": msgs}

    async def post_message(request: Request, w: Who, body: dict[str, Any]) -> Any:
        text = body.get("text", "")
        files = body.get("attachments") or []
        if not isinstance(text, str) or not (text.strip() or files):
            raise ValueError("text is required")
        if len(text) > conversation.MESSAGE_MAX:
            raise ValueError(f"messages are limited to {conversation.MESSAGE_MAX} characters")
        if too_fast(w.user_id):
            raise ApiError(429, "You're sending messages very quickly. Try again in a minute.")

        def run(db: sqlite3.Connection) -> Any:
            same_space(db, w, "threads", request.path_params["id"], "thread")
            t = conversation.get_thread(db, request.path_params["id"], w.user_id)
            if t["archived"]:
                raise ApiError(400, "this thread is archived")
            with transaction(db):  # the files are bound to the message, or neither is saved
                m = conversation.add_message(db, t, author_kind="user", author_user_id=w.user_id, text=text,
                                             with_files=bool(files))
                attachments.attach(db, t, m["id"], w.user_id, files)
                # Writing again moves past the suggestions still waiting above.
                passed = proposals.supersede(db, t["id"], w.user_id)
            return dict(t), message_view(m, files=attachments.for_messages(db, [m["id"]])), passed
        thread, msg, passed = await in_db(run)
        aud = Audience(thread["space_id"]) if thread["audience"] == "shared" else Audience(thread["space_id"], thread["audience_user_id"])
        for p in passed:
            hub.publish(aud, {"type": "proposal", "threadId": thread["id"], "proposal": p})
        publish_message(thread, msg)
        said = text.strip() or attachments.summary(msg["attachments"])
        reply = await maybe_reply(w, thread, msg["id"], said, forced=body.get("jumpIn") is True)
        return {"message": msg, "reply": reply}

    async def jump_in(request: Request, w: Who, body: dict[str, Any]) -> Any:
        def run(db: sqlite3.Connection) -> Any:
            same_space(db, w, "threads", request.path_params["id"], "thread")
            return dict(conversation.get_thread(db, request.path_params["id"], w.user_id))
        thread = await in_db(run)
        log_event(logger, logging.INFO, "reply_override", thread_id=thread["id"])
        return {"reply": await maybe_reply(w, thread, None, "", forced=True)}

    async def readable_turn(request: Request, w: Who):
        if runner is None:
            raise ApiError(404, "turn not found")
        turn = runner.get(request.path_params["id"])
        if turn is None or not turn.audience.can_read(w.space_id, w.user_id):
            raise ApiError(404, "turn not found")
        return turn

    async def turn_events(request: Request, w: Who, body: dict[str, Any]) -> Any:
        turn = await readable_turn(request, w)
        try:
            start = max(0, int(request.query_params.get("from", "0")))
        except ValueError:
            start = 0

        async def gen() -> AsyncIterator[bytes]:
            async for e in runner.events(turn, start):
                yield b"\n" if e is None else (json.dumps(e) + "\n").encode()
        return StreamingResponse(gen(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def turn_cancel(request: Request, w: Who, body: dict[str, Any]) -> Any:
        turn = await readable_turn(request, w)
        return {"cancelled": runner.cancel(turn.id)}

    def decide(accept: bool):
        async def h(request: Request, w: Who, body: dict[str, Any]) -> Any:
            def run(db: sqlite3.Connection) -> Any:
                same_space(db, w, "proposals", request.path_params["id"], "proposal")
                out, note_id = proposals.decide_with_note(db, request.path_params["id"], w.user_id, accept=accept)
                row = db.execute("SELECT p.thread_id, t.space_id, t.audience, t.audience_user_id FROM proposals p "
                                 "JOIN threads t ON t.id = p.thread_id WHERE p.id = ?", (out["id"],)).fetchone()
                note = db.execute("SELECT * FROM log_entries WHERE id = ?", (note_id,)).fetchone() if note_id else None
                return out, dict(row), (Audience.of_row(note), entry_view(note)) if note else None
            out, t, note = await in_db(run)
            aud = Audience(t["space_id"]) if t["audience"] == "shared" else Audience(t["space_id"], t["audience_user_id"])
            hub.publish(aud, {"type": "proposal", "threadId": t["thread_id"], "proposal": out})
            if note:  # to the note's own audience (proposals._note_audience), never assumed
                hub.publish(note[0], {"type": "log", "entry": note[1]})
            return {"proposal": out}
        return h

    async def get_memories(request: Request, w: Who, body: dict[str, Any]) -> Any:
        rows = await in_db(lambda db: db.execute(
            "SELECT * FROM memories WHERE space_id = ? AND (audience = 'shared' OR audience_user_id = ?) "
            "ORDER BY id", (w.space_id, w.user_id)).fetchall())
        return {"memories": [{"id": r["id"], "text": r["text"], "shared": r["audience"] == "shared",
                              "createdAt": r["created_at"]} for r in rows]}

    async def delete_memory(request: Request, w: Who, body: dict[str, Any]) -> Any:
        def run(db: sqlite3.Connection) -> None:
            same_space(db, w, "memories", request.path_params["id"], "memory")
            conversation.forget(db, request.path_params["id"], w.user_id)
        await in_db(run)
        return {"ok": True}

    def file_store() -> attachments.Store:
        store = getattr(svc, "files", None)
        if store is None:
            raise ApiError(503, "Attachments aren't set up on this server.")
        return store

    async def upload(request: Request, w: Who, body: dict[str, Any]) -> Any:
        store = file_store()
        name = request.query_params.get("name", "")
        meta = await in_db(lambda db: store.save(db, w.space_id, w.user_id, name, body["data"]))
        log_event(logger, logging.INFO, "attachment_uploaded", kind=meta["kind"], size=meta["size"])
        return JSONResponse(meta, status_code=201)

    async def get_attachment(request: Request, w: Who, body: dict[str, Any]) -> Any:
        store = file_store()
        thumb = request.query_params.get("thumb") == "1"

        def run(db: sqlite3.Connection) -> tuple[sqlite3.Row, bytes | None]:
            row = attachments.readable(db, w.space_id, request.path_params["id"], w.user_id)
            if thumb and not row["thumb"]:
                raise attachments.AttachmentNotFound("attachment not found")
            return row, store.read(row, thumb=thumb)
        row, data = await in_db(run)
        if data is None:
            raise ApiError(404, "attachment not found")
        # The type is the sniffed one (never the client's), and the browser may not guess another.
        # Text is always a download; photos and PDFs open in place; nothing is ever HTML or SVG.
        mime = "image/png" if thumb else row["mime"] if row["kind"] != "text" else "text/plain; charset=utf-8"
        headers = {"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
                   "Content-Disposition": attachments.content_disposition(row, thumb=thumb),
                   "Cross-Origin-Resource-Policy": "same-origin"}
        if row["kind"] != "pdf" or thumb:  # a PDF needs the browser's viewer, which a sandbox blocks
            headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return Response(data, media_type=mime, headers=headers)

    async def delete_attachment(request: Request, w: Who, body: dict[str, Any]) -> Any:
        await in_db(lambda db: attachments.delete_unsent(db, w.space_id, w.user_id, request.path_params["id"]))
        return {"ok": True}

    async def events(request: Request, w: Who, body: dict[str, Any]) -> Any:
        sub_id, q = hub.subscribe(w.space_id, w.user_id)
        session = svc.auth.session_hash(request)

        def still_unlocked() -> bool:
            """The stream doesn't keep the app unlocked; it ends once the session locks."""
            if svc.passkeys is None or not svc.passkeys.required:
                return True
            db = db_open()
            try:  # someone only in demos is never locked (passkeys.applies)
                return not svc.passkeys.applies(db, w.user_id) or svc.passkeys.unlocked(db, session)
            finally:
                db.close()

        async def gen() -> AsyncIterator[bytes]:
            try:
                yield b": connected\n\n"
                while True:
                    try:
                        e = await asyncio.wait_for(q.get(), timeout=SSE_HEARTBEAT)
                    except TimeoutError:
                        if not await anyio.to_thread.run_sync(still_unlocked):
                            return
                        yield b": ping\n\n"
                        continue
                    if e is None or not await anyio.to_thread.run_sync(still_unlocked):
                        return
                    yield f"data: {json.dumps(e)}\n\n".encode()
            finally:
                hub.unsubscribe(sub_id)
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    r, m = (lambda h: endpoint(h, mutating=False)), (lambda h: endpoint(h, mutating=True))
    S = "/app/api/spaces/{space}"
    return [
        Route(S + "/log", r(get_log), methods=["GET"]),
        Route(S + "/threads", r(list_threads), methods=["GET"]),
        Route(S + "/attention", r(get_attention), methods=["GET"]),
        Route(S + "/threads", m(create_thread), methods=["POST"]),
        Route(S + "/threads/{id}", m(patch_thread), methods=["PATCH"]),
        Route(S + "/threads/{id}", m(delete_thread), methods=["DELETE"]),
        Route(S + "/threads/{id}/messages", r(get_messages), methods=["GET"]),
        Route(S + "/threads/{id}/messages", m(post_message), methods=["POST"]),
        Route(S + "/threads/{id}/jump-in", m(jump_in), methods=["POST"]),
        Route(S + "/turns/{id}/events", r(turn_events), methods=["GET"]),
        Route(S + "/turns/{id}/cancel", m(turn_cancel), methods=["POST"]),
        Route(S + "/proposals/{id}/accept", m(decide(True)), methods=["POST"]),
        Route(S + "/proposals/{id}/decline", m(decide(False)), methods=["POST"]),
        Route(S + "/attachments", endpoint(upload, mutating=True, upload=True), methods=["POST"]),
        Route(S + "/attachments/{id}", r(get_attachment), methods=["GET"]),
        Route(S + "/attachments/{id}", m(delete_attachment), methods=["DELETE"]),
        Route(S + "/memories", r(get_memories), methods=["GET"]),
        Route(S + "/memories/{id}", m(delete_memory), methods=["DELETE"]),
        Route(S + "/events", r(events), methods=["GET"]),
    ]
