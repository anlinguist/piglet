"""Piglet's mark, defined once: a piggy-bank face (ears, coin slot, eyes, snout).

Writes brand/piglet.svg (masked, currentColor, for the app), the PWA icons in
web/public/icons, and brand/piglet-1024.png (cream on the brand tile, 1024x1024, the logo
Plaid's Dashboard asks for). Icons are drawn layer by layer in the tile color, since
ImageMagick's SVG renderer ignores masks. web/src/components/PigletLogo.tsx mirrors LAYERS;
keep them in sync. Run: python3 brand/render.py  (needs ImageMagick 7)."""
import subprocess, tempfile, pathlib

# In paint order: "fg" is the mark, "cut" shows the background through it.
LAYERS = [
    ("fg", '<path d="M15.5 25 C13 19.5 13 15 15.5 13.2 C18.5 11.6 23.5 14 27.5 18.5 Z"/>'),   # ears
    ("fg", '<path d="M48.5 25 C51 19.5 51 15 48.5 13.2 C45.5 11.6 40.5 14 36.5 18.5 Z"/>'),
    ("fg", '<circle cx="32" cy="35" r="21"/>'),                                                # head
    ("cut", '<rect x="25.5" y="17.5" width="13" height="3.2" rx="1.6"/>'),                    # coin slot
    ("cut", '<circle cx="23.5" cy="31" r="2.4"/>'),                                           # eyes
    ("cut", '<circle cx="40.5" cy="31" r="2.4"/>'),
    ("cut", '<rect x="20.5" y="34" width="23" height="16.3" rx="8.15"/>'),                    # snout rim
    ("fg", '<rect x="23" y="36.5" width="18" height="11.3" rx="5.65"/>'),                     # snout
    ("cut", '<ellipse cx="28" cy="42.15" rx="1.9" ry="3"/>'),                                 # nostrils
    ("cut", '<ellipse cx="36" cy="42.15" rx="1.9" ry="3"/>'),
]


def paint(fg: str, bg: str) -> str:
    return "".join(s.replace("/>", f' fill="{fg if kind == "fg" else bg}" stroke="none"/>') for kind, s in LAYERS)


root = pathlib.Path(__file__).resolve().parent
# Masked version: the mark is the union of the fg shapes, and the mask (white = keep) replays
# the layers in order, so the snout drawn after its rim shows again.
mask = '<mask id="piglet-cut"><rect width="64" height="64" fill="#fff"/>' + paint("#fff", "#000") + '</mask>'
shapes = "".join(s for kind, s in LAYERS if kind == "fg")
(root / "piglet.svg").write_text(
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><defs>{mask}</defs>'
    f'<g fill="currentColor" mask="url(#piglet-cut)">{shapes}</g></svg>\n')
icons = root.parent / "web" / "public" / "icons"
icons.mkdir(parents=True, exist_ok=True)
(icons / "piglet.svg").write_text((root / "piglet.svg").read_text().replace("currentColor", "#7a2e45"))

FG, BG = "#f5f0e8", "#7a2e45"
with tempfile.TemporaryDirectory() as tmp:
    for name, pad in (("tile", 10), ("maskable", 22)):
        v = 64 + 2 * pad
        p = pathlib.Path(tmp) / f"{name}.svg"
        p.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-pad} {-pad} {v} {v}" width="1024" '
                     f'height="1024">{paint(FG, BG)}</svg>')
    out = [("tile", 192, icons / "icon-192.png"), ("tile", 512, icons / "icon-512.png"),
           ("maskable", 512, icons / "icon-maskable-512.png"), ("tile", 180, icons / "apple-touch-icon.png"),
           ("tile", 1024, root / "piglet-1024.png")]
    for name, size, dest in out:
        subprocess.run(["magick", "-background", BG, "-density", "1200", f"{tmp}/{name}.svg", "-flatten",
                        "-resize", f"{size}x{size}", "-depth", "8", str(dest)], check=True)
print("wrote brand/piglet.svg and", ", ".join(o[2].name for o in out))
