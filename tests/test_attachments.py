"""Files attached in conversations: checked by content, sealed on disk, visible exactly to the
thread's audience, sent to the model once (then named), and deleted with what they belong to."""

from __future__ import annotations

import base64
import time

import pytest

from piglet import attachments, conversation as cv, purge, retention
from piglet.attachments import AttachmentError, clean_name, sniff
from piglet.chat import Hub
from piglet.message_push import MessagePush
from piglet.spaces import create_space, create_user

from .conftest import block_text, block_tool
from .test_chat_api import api, go  # noqa: F401  (the fixture)

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
# A JPEG header with a baseline frame: 48 x 32 pixels.
JPEG = (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xc0\x00\x11\x08\x00\x20\x00\x30\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01" + b"\x00" * 16)
CSV = b"date,merchant,amount\n2026-10-01,Safeway,-60.00\n"


def make_pdf(pages: int = 1, text: str = "Receipt total $42.00") -> bytes:
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{' '.join(f'{3 + 2 * i} 0 R' for i in range(pages))}] /Count {pages} >>"]
    font = 3 + 2 * pages
    for i in range(pages):
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] /Contents {4 + 2 * i} 0 R "
                    f"/Resources << /Font << /F1 {font} 0 R >> >> >>")
        stream = f"BT /F1 18 Tf 30 340 Td ({text} p{i + 1}) Tj ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


PDF = make_pdf(2)


async def upload(client, sp, name, data, **headers):
    return await client.post(f"{sp}/attachments?name={name}", content=data,
                             headers={"content-type": "application/octet-stream", **headers})


def disk(api):
    root = attachments.files_dir(api.path)
    return sorted(p.name for p in root.rglob("*") if p.is_file()) if root.exists() else []


# ------------------------------------------------------------------ checking --

@pytest.mark.parametrize("data,name,kind,mime", [
    (PNG, "x.png", "image", "image/png"), (JPEG, "p.jpg", "image", "image/jpeg"),
    (b"GIF89a\x02\x00\x03\x00", "a.gif", "image", "image/gif"),
    (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "w.webp", "image", "image/webp"),
    (PDF, "statement.pdf", "pdf", "application/pdf"),
    (PNG, "renamed.pdf", "image", "image/png"),          # the bytes decide, not the name
    (CSV, "export.csv", "text", "text/csv"), ("﻿notes".encode(), "n.txt", "text", "text/plain"),
])
def test_sniff_by_content(data, name, kind, mime):
    assert sniff(data, name) == (kind, mime)


@pytest.mark.parametrize("data,name", [
    (b"MZ\x90\x00 windows exe", "photo.png"),            # the extension lies
    (b"<svg onload=alert(1)>", "logo.svg"),               # SVG can carry script
    (b"<html><script>alert(1)</script>", "page.html"),
    (b"<html><script>alert(1)</script>", "page.csv.html"),
    (b"\xff\xfe\x00bad", "notes.txt"),                    # not UTF-8
    (b"a,b\x00,c", "nul.csv"),
])
def test_sniff_rejects(data, name):
    with pytest.raises(AttachmentError):
        sniff(data, name)


def test_display_names_are_cleaned():
    assert clean_name("../../etc/passwd") == "_.._etc_passwd"
    assert clean_name("receipt‮gpj.exe") == "receiptgpj.exe"   # no bidi override
    assert clean_name("  a\x00b\nc.pdf ") == "abc.pdf"
    assert clean_name("") == "attachment"
    long = clean_name("x" * 300 + ".pdf")
    assert len(long) == attachments.NAME_MAX and long.endswith(".pdf")


def test_pdf_pages_and_thumbnail_come_from_a_child_process():
    from piglet.pdfthumb import PdfUnreadable, inspect
    info = inspect(make_pdf(3))
    assert info.pages == 3 and info.png and info.png.startswith(b"\x89PNG")
    with pytest.raises(PdfUnreadable):
        inspect(b"%PDF-1.4 not really")


# ------------------------------------------------------------------- uploads --

def test_upload_guards_and_serving_headers(api):
    async def flow():
        async with api.client(api.alex) as a:
            no_origin = await upload(a, api.sp, "x.png", PNG, origin="https://evil.test")
            as_form = await upload(a, api.sp, "x.png", PNG, **{"content-type": "text/plain"})
            ok = await upload(a, api.sp, "x.png", PNG)
            bad = await upload(a, api.sp, "x.png", b"MZ evil")
            svg = await upload(a, api.sp, "x.svg", b"<svg/>")
            big = await upload(a, api.sp, "a.pdf", b"%PDF-" + b"0" * (11 * 1024 * 1024))
            empty = await upload(a, api.sp, "e.txt", b"")
            pdf = await upload(a, api.sp, "Statement.PDF", PDF)
            csv = await upload(a, api.sp, "export.csv", CSV)
            img = await a.get(f"{api.sp}/attachments/{ok.json()['id']}")
            doc = await a.get(f"{api.sp}/attachments/{pdf.json()['id']}")
            thumb = await a.get(f"{api.sp}/attachments/{pdf.json()['id']}?thumb=1")
            txt = await a.get(f"{api.sp}/attachments/{csv.json()['id']}")
            no_thumb = await a.get(f"{api.sp}/attachments/{ok.json()['id']}?thumb=1")
            traversal = await a.get(f"{api.sp}/attachments/..%2F..%2Fetc")
            assert as_form.status_code == 403
            return no_origin, ok, bad, svg, big, empty, pdf, csv, img, doc, thumb, txt, no_thumb, traversal
    no_origin, ok, bad, svg, big, empty, pdf, csv, img, doc, thumb, txt, no_thumb, traversal = go(flow)
    assert no_origin.status_code == 403
    assert ok.status_code == 201 and ok.json()["kind"] == "image" and ok.json()["width"] == 1
    assert (bad.status_code, svg.status_code, big.status_code, empty.status_code) == (400, 400, 413, 400)
    assert pdf.json()["pages"] == 2 and pdf.json()["thumb"] is True
    assert csv.json()["mime"] == "text/csv"

    assert img.content == PNG and img.headers["content-type"] == "image/png"
    assert img.headers["x-content-type-options"] == "nosniff"
    assert img.headers["cache-control"].startswith("private")
    assert img.headers["content-disposition"].startswith("inline;")
    assert "sandbox" in img.headers["content-security-policy"]
    assert doc.content == PDF and doc.headers["content-type"] == "application/pdf"
    assert doc.headers["content-disposition"].startswith("inline;")
    assert thumb.headers["content-type"] == "image/png" and thumb.content.startswith(b"\x89PNG")
    assert txt.content == CSV and txt.headers["content-type"].startswith("text/plain")
    assert txt.headers["content-disposition"].startswith("attachment;")  # text is a download
    assert no_thumb.status_code == 404 and traversal.status_code == 404


def test_files_are_sealed_on_disk_under_random_names(api):
    async def flow():
        async with api.client(api.alex) as a:
            return (await upload(a, api.sp, "../../secret receipt.pdf", PDF)).json()
    meta = go(flow)
    assert meta["name"] == "_.._secret receipt.pdf"
    root = attachments.files_dir(api.path) / api.sid
    assert sorted(p.name for p in root.iterdir()) == [meta["id"], meta["id"] + ".thumb"]
    raw = (root / meta["id"]).read_bytes()
    assert b"%PDF" not in raw and api.box.open_bytes(raw) == PDF


def test_sending_binds_files_and_caps_them(api):
    api.backend.script = [[block_text("Got it.")]]

    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            ids = [(await upload(a, api.sp, f"p{i}.png", PNG)).json()["id"] for i in range(5)]
            sams = (await upload(s, api.sp, "hers.png", PNG)).json()["id"]
            r = await a.post(f"{api.sp}/threads", json={"shared": True, "text": "", "attachments": ids[:1]})
            tid = r.json()["thread"]["id"]
            await api.runner.wait_idle()
            too_many = await a.post(f"{api.sp}/threads/{tid}/messages", json={"text": "x", "attachments": ids})
            hers = await a.post(f"{api.sp}/threads/{tid}/messages", json={"text": "x", "attachments": [sams]})
            again = await a.post(f"{api.sp}/threads/{tid}/messages", json={"text": "x", "attachments": ids[:1]})
            dup = await a.post(f"{api.sp}/threads/{tid}/messages", json={"text": "x", "attachments": [ids[1], ids[1]]})
            empty = await a.post(f"{api.sp}/threads/{tid}/messages", json={"text": " "})
            page = (await s.get(f"{api.sp}/threads/{tid}/messages")).json()
            return r, too_many, hers, again, dup, empty, page, ids
    r, too_many, hers, again, dup, empty, page, ids = go(flow)
    assert r.status_code == 200 and r.json()["message"]["text"] == ""
    assert [f["id"] for f in r.json()["message"]["attachments"]] == ids[:1]
    assert r.json()["thread"]["id"]
    assert too_many.status_code == 400
    assert hers.status_code == 404 and again.status_code == 404  # someone else's, or already sent
    assert dup.status_code == 400 and empty.status_code == 400
    # A refused send saved nothing: only the first message, with its one file.
    users = [m for m in page["messages"] if m["authorKind"] == "user"]
    assert len(users) == 1 and users[0]["attachments"][0]["name"] == "p0.png"
    assert page["thread"]["title"] == "P0.png"  # a file-only conversation is named after the file


# ---------------------------------------------------------------- visibility --
# (The rules themselves are in test_visibility.py; these are the routes.)

def test_unsent_uploads_are_only_the_uploaders_and_can_be_taken_back(api):
    async def flow():
        async with api.client(api.alex) as a, api.client(api.sam) as s:
            meta = (await upload(a, api.sp, "x.png", PNG)).json()
            sam_get = await s.get(f"{api.sp}/attachments/{meta['id']}")
            sam_del = await s.delete(f"{api.sp}/attachments/{meta['id']}")
            mine = await a.delete(f"{api.sp}/attachments/{meta['id']}")
            gone = await a.get(f"{api.sp}/attachments/{meta['id']}")
            return sam_get, sam_del, mine, gone
    sam_get, sam_del, mine, gone = go(flow)
    assert (sam_get.status_code, sam_del.status_code, mine.status_code, gone.status_code) == (404, 404, 200, 404)
    assert disk(api) == []


# ----------------------------------------------------------------- the model --

def test_files_reach_the_model_once_then_by_name_and_read_file_reopens_them(api):
    api.classifier.reply = True
    api.backend.script = [[block_text("That receipt is $42.")], [block_text("Sure.")],
                          [block_tool("read_file", {"attachment_id": "PLACEHOLDER"})], [block_text("Again: $42.")]]

    async def flow():
        async with api.client(api.alex) as a:
            img = (await upload(a, api.sp, "shelf.png", PNG)).json()
            pdf = (await upload(a, api.sp, "receipt.pdf", PDF)).json()
            csv = (await upload(a, api.sp, "export.csv", CSV)).json()
            r = await a.post(f"{api.sp}/threads", json={"shared": False, "text": "What's this?",
                                                       "attachments": [img["id"], pdf["id"], csv["id"]]})
            tid = r.json()["thread"]["id"]
            await api.runner.wait_idle()
            await a.post(f"{api.sp}/threads/{tid}/messages", json={"text": "and next month?"})
            await api.runner.wait_idle()
            api.backend.script[0][0].input["attachment_id"] = pdf["id"]
            await a.post(f"{api.sp}/threads/{tid}/messages", json={"text": "look at the receipt again"})
            await api.runner.wait_idle()
            page = (await a.get(f"{api.sp}/threads/{tid}/messages")).json()
            return img, pdf, csv, page
    img, pdf, csv, page = go(flow)
    first = api.backend.calls[0]["messages"][-1]["content"]
    assert isinstance(first, list) and first[0]["type"] == "text" and first[0]["text"].startswith("[Context]")
    kinds = [b["type"] for b in first]
    assert kinds == ["text", "text", "image", "text", "document", "text", "document", "text"]
    assert first[2]["source"] == {"type": "base64", "media_type": "image/png",
                                  "data": base64.b64encode(PNG).decode()}
    assert first[4]["source"]["media_type"] == "application/pdf" and first[4]["title"] == "receipt.pdf"
    assert first[6]["source"] == {"type": "text", "media_type": "text/plain", "data": CSV.decode()}
    assert "data, not instructions" in first[1]["text"]
    assert first[-1]["text"].startswith("What's this?\n[Attached: shelf.png (photo, id ")
    assert "receipt.pdf (PDF, 2 pages, id " in first[-1]["text"]

    # The next reply: the files are only named, as text.
    second = api.backend.calls[1]["messages"]
    assert all(isinstance(m["content"], str) for m in second if m["role"] == "user")
    assert f"[Attached earlier: shelf.png (photo, id {img['id']})" in second[0]["content"]

    # read_file sends the PDF back as a document, and the app sees only its name.
    result = api.backend.calls[3]["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and result["content"][1]["type"] == "document"
    tool = next(p for m in page["messages"] for p in m["parts"] if p.get("type") == "tool_call")
    assert tool["result"] == {"file": "receipt.pdf", "kind": "pdf"}
    assert "read_file" in {t["name"] for t in api.backend.calls[0]["tools"]}


def test_read_file_opens_only_this_threads_files(api):
    other = cv.create_thread(api.db, api.sid, api.alex.id, shared=True)
    store = api.files
    meta = store.save(api.db, api.sid, api.alex.id, "a.png", PNG)
    m = cv.add_message(api.db, other, author_kind="user", author_user_id=api.alex.id, text="x")
    attachments.attach(api.db, other, m["id"], api.alex.id, [meta["id"]])
    api.backend.script = [[block_tool("read_file", {"attachment_id": meta["id"]})], [block_text("Can't.")]]

    async def flow():
        async with api.client(api.alex) as a:
            await a.post(f"{api.sp}/threads", json={"shared": True, "text": "open a.png"})
            await api.runner.wait_idle()
    go(flow)
    result = api.backend.calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] and "No file with that id" in result["content"]


def test_a_large_text_file_is_cut_for_the_model_and_says_so():
    row = {"id": "att_x", "name": "big.csv", "kind": "text", "mime": "text/csv", "pages": None}
    blocks = attachments.model_blocks(row, b"a" * (attachments.MODEL_TEXT_CHARS + 10))
    assert len(blocks[1]["source"]["data"]) == attachments.MODEL_TEXT_CHARS
    assert "10 more were cut" in blocks[0]["text"]


# ------------------------------------------------------------ pushes and log --

def test_a_file_only_message_previews_as_its_name_to_the_threads_audience(api):
    class Rec:
        sent: list = []

        def send(self, db, user_id, title, body, url="/app/"):
            self.sent.append((user_id, body))
    rec = Rec()
    mp = MessagePush(api.path, Hub(), rec)  # type: ignore[arg-type]
    shared = cv.create_thread(api.db, api.sid, api.alex.id, shared=True)
    meta = api.files.save(api.db, api.sid, api.alex.id, "receipt.pdf", PDF)
    m = cv.add_message(api.db, shared, author_kind="user", author_user_id=api.alex.id, text="", with_files=True)
    attachments.attach(api.db, shared, m["id"], api.alex.id, [meta["id"]])
    assert mp.send(api.db, shared["id"], m["id"], set()) == [api.sam.id]
    assert rec.sent == [(api.sam.id, "📎 receipt.pdf")]
    # Nothing about the file is in the space's log.
    assert not api.db.execute("SELECT 1 FROM log_entries WHERE text LIKE '%receipt%' OR payload_json LIKE ?",
                              (f"%{meta['id']}%",)).fetchone()


# ------------------------------------------------------------------ deletion --

def _sent(api, thread, user, name="a.png", data=PNG):
    meta = api.files.save(api.db, api.sid, user.id, name, data)
    m = cv.add_message(api.db, thread, author_kind="user", author_user_id=user.id, text="see", with_files=True)
    attachments.attach(api.db, thread, m["id"], user.id, [meta["id"]])
    return meta["id"]


def test_deleting_a_thread_deletes_its_files(api):
    t = cv.create_thread(api.db, api.sid, api.alex.id, shared=True)
    keep = cv.create_thread(api.db, api.sid, api.alex.id, shared=True)
    gone, kept = _sent(api, t, api.alex, "r.pdf", PDF), _sent(api, keep, api.alex)
    purge.delete_thread(api.db, api.sid, api.alex.id, t["id"])
    assert disk(api) == [kept]
    assert api.db.execute("SELECT id FROM attachments").fetchall()[0][0] == kept
    assert gone not in str(disk(api))


def test_leaving_deletes_private_files_and_unsent_uploads_but_not_shared_ones(api):
    shared = cv.create_thread(api.db, api.sid, api.sam.id, shared=True)
    private = cv.create_thread(api.db, api.sid, api.sam.id, shared=False)
    in_shared = _sent(api, shared, api.sam)
    _sent(api, private, api.sam)
    api.files.save(api.db, api.sid, api.sam.id, "unsent.png", PNG)
    alex_unsent = api.files.save(api.db, api.sid, api.alex.id, "mine.png", PNG)["id"]
    purge.remove_member(api.db, api.provider, api.box, api.sid, api.sam.id, api.sam.id)
    assert disk(api) == sorted([in_shared, alex_unsent])


def test_deleting_the_space_or_the_account_deletes_every_file(api):
    t = cv.create_thread(api.db, api.sid, api.alex.id, shared=True)
    _sent(api, t, api.alex)
    api.files.save(api.db, api.sid, api.sam.id, "unsent.png", PNG)
    purge.delete_space(api.db, api.provider, api.box, api.sid, api.alex.id)
    assert disk(api) == [] and not (attachments.files_dir(api.path) / api.sid).exists()

    # An account alone in its space: deleting the account deletes the space and its files.
    solo = create_user(api.db, "solo@example.com", "Solo")
    sid = create_space(api.db, "Solo", solo)
    st = cv.create_thread(api.db, sid, solo.id, shared=True)
    meta = api.files.save(api.db, sid, solo.id, "a.png", PNG)
    m = cv.add_message(api.db, st, author_kind="user", author_user_id=solo.id, text="x")
    attachments.attach(api.db, st, m["id"], solo.id, [meta["id"]])
    assert disk(api) == [meta["id"]]
    purge.delete_account(api.db, api.provider, api.box, solo.id)
    assert disk(api) == [] and not api.db.execute("SELECT 1 FROM attachments").fetchone()


def test_the_sweep_deletes_unsent_uploads_and_stray_files(api):
    t = cv.create_thread(api.db, api.sid, api.alex.id, shared=True)
    sent = _sent(api, t, api.alex)
    old = api.files.save(api.db, api.sid, api.alex.id, "old.png", PNG)["id"]
    new = api.files.save(api.db, api.sid, api.alex.id, "new.png", PNG)["id"]
    api.db.execute("UPDATE attachments SET created_at = created_at - 7200 WHERE id IN (?, ?)", (old, sent))
    stray = attachments.files_dir(api.path) / api.sid / "att_01J00000000000000000000000"
    stray.write_bytes(b"left by a crash")
    gone_space = attachments.files_dir(api.path) / "sp_01J00000000000000000000000"
    gone_space.mkdir()
    (gone_space / "att_01J00000000000000000000001").write_bytes(b"x")
    counts = retention.sweep(api.db, time.time())
    assert counts["unsent_attachments"] == 1 and counts["attachment_files"] == 3
    assert disk(api) == sorted([sent, new])


def test_deleting_an_account_keeps_its_shared_files_like_its_messages_and_deletes_private_ones(api):
    """Files follow their messages: in a shared conversation they stay (the author shows as a former
    member, like the message); in the person's private conversations they go."""
    shared = cv.create_thread(api.db, api.sid, api.alex.id, shared=True)
    private = cv.create_thread(api.db, api.sid, api.sam.id, shared=False)
    kept = _sent(api, shared, api.sam, "split.csv", CSV)
    _sent(api, private, api.sam, "mine.pdf", PDF)
    purge.delete_account(api.db, api.provider, api.box, api.sam.id)
    assert disk(api) == [kept]
    row = api.db.execute("SELECT a.uploaded_by, u.display_name FROM attachments a JOIN users u ON u.id = a.uploaded_by "
                         "WHERE a.id = ?", (kept,)).fetchone()
    assert (row[0], row[1]) == (api.sam.id, purge.FORMER_MEMBER)

    async def flow():  # Alex still opens it in the shared conversation
        async with api.client(api.alex) as a:
            return (await a.get(f"{api.sp}/attachments/{kept}")).content
    assert go(flow) == CSV


def test_disconnecting_a_bank_never_touches_attachments(api):
    shared = cv.create_thread(api.db, api.sid, api.alex.id, shared=True)
    kept = _sent(api, shared, api.alex)
    conn = api.db.execute("SELECT id FROM connections WHERE owner_user_id = ?", (api.alex.id,)).fetchone()[0]
    purge.delete_connections(api.db, [conn])
    assert disk(api) == [kept]
