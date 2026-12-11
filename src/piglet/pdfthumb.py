"""A PDF's page count and a PNG of its first page, for attachment thumbnails.

PDFium (pypdfium2) parses untrusted files, so it never runs in the server process: ``inspect``
starts ``python -I -m piglet.pdfthumb`` with the PDF on stdin, a time limit, and the child caps
its own CPU time and memory before it loads PDFium. A crash, a hang or a memory blow-up there
costs one upload, not the server. The child writes a 4-byte page count and then the PNG (none
if the page didn't render); exit code 3 means the PDF is password-protected, 2 that it couldn't
be read at all.

The PNG is written here with zlib rather than an imaging library, to keep dependencies small.
"""

from __future__ import annotations

import struct
import subprocess
import sys
import zlib
from dataclasses import dataclass

TIMEOUT = 20          # seconds, wall clock, for the whole child
CPU_SECONDS = 10
MEMORY_BYTES = 768 * 1024 * 1024
THUMB_WIDTH = 480     # pixels: a 240pt-wide tile on a 2x screen
THUMB_HEIGHT = 720


class PdfUnreadable(Exception):
    """The message is safe to show."""


@dataclass
class PdfInfo:
    pages: int
    png: bytes | None   # the first page, or None if it didn't render


def inspect(data: bytes) -> PdfInfo:
    """Page count and first-page thumbnail, from a sandboxed child process."""
    try:
        out = subprocess.run([sys.executable, "-I", "-m", "piglet.pdfthumb"], input=data,
                             capture_output=True, timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise PdfUnreadable("That PDF took too long to open.") from None
    if out.returncode == 3:
        raise PdfUnreadable("That PDF is password-protected. Send one without a password.")
    if out.returncode != 0 or len(out.stdout) < 4:
        raise PdfUnreadable("That PDF couldn't be opened.")
    pages = struct.unpack(">I", out.stdout[:4])[0]
    png = out.stdout[4:] or None
    if png is not None and not png.startswith(b"\x89PNG\r\n\x1a\n"):
        png = None
    return PdfInfo(pages, png)


def encode_png(width: int, height: int, rgb_rows: list[bytes]) -> bytes:
    """An 8-bit RGB PNG from rows of packed RGB pixels."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    raw = b"".join(b"\x00" + row for row in rgb_rows)  # filter type 0 on every row
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def _limit_self() -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
        if sys.platform.startswith("linux"):  # macOS doesn't enforce RLIMIT_AS
            resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    except (ImportError, ValueError, OSError):
        pass


def _child() -> int:
    _limit_self()
    data = sys.stdin.buffer.read()
    import pypdfium2 as pdfium
    try:
        doc = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as e:
        return 3 if "password" in str(e).lower() else 2
    pages = len(doc)
    png = b""
    if pages:
        try:
            page = doc[0]
            w, h = page.get_size()
            scale = max(0.05, min(THUMB_WIDTH / max(w, 1), THUMB_HEIGHT / max(h, 1), 4.0))
            bitmap = page.render(scale=scale, rev_byteorder=True, fill_color=(255, 255, 255, 255))
            bw, bh, stride, n = bitmap.width, bitmap.height, bitmap.stride, bitmap.n_channels
            buf = bytes(bitmap.buffer)
            rows = []
            for y in range(bh):
                row = buf[y * stride: y * stride + bw * n]
                if n == 4:  # RGBx: drop the unused byte
                    row = b"".join(row[i:i + 3] for i in range(0, len(row), 4))
                elif n == 1:  # grayscale
                    row = bytes(v for v in row for _ in range(3))
                rows.append(row)
            png = encode_png(bw, bh, rows)
        except Exception:
            png = b""
    sys.stdout.buffer.write(struct.pack(">I", pages) + png)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(_child())
