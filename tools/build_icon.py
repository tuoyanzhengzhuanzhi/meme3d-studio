"""Generate the 180px raster storefront icon (companion to assets/icon.svg)."""
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
S = 4  # supersample
W = 180 * S
im = Image.new("RGBA", (W, W), (0, 0, 0, 0))
d = ImageDraw.Draw(im)
# diagonal orange -> pink -> indigo gradient
px = im.load()
for y in range(W):
    for x in range(W):
        t = (x + y) / (2 * W)
        if t < 0.5:
            u = t / 0.5
            c = (int(255 + (255 - 255) * u), int(154 + (77 - 154) * u), int(60 + (125 - 60) * u))
        else:
            u = (t - 0.5) / 0.5
            c = (int(255 + (91 - 255) * u), int(77 + (91 - 77) * u), int(125 + (255 - 125) * u))
        px[x, y] = c + (255,)
# rounded mask
mask = Image.new("L", (W, W), 0)
ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, W - 1), radius=int(40 * S), fill=255)
out = Image.new("RGBA", (W, W), (0, 0, 0, 0)); out.paste(im, (0, 0), mask)
d = ImageDraw.Draw(out)
def R(x0, y0, x1, y1, **kw):
    d.rounded_rectangle((int(x0 * S), int(y0 * S), int(x1 * S), int(y1 * S)), **kw)
R(32, 46, 148, 145, radius=18 * S, fill=(30, 35, 67, 255))
R(32, 46, 148, 145, radius=18 * S, outline=(255, 255, 255, 50), width=2 * S)
for x0, y0, x1, y1 in ((59, 72, 75, 88), (105, 72, 121, 88), (65, 107, 77, 119), (77, 117, 90, 127),
                        (90, 119, 105, 129), (105, 117, 118, 127), (118, 107, 130, 119)):
    R(x0, y0, x1, y1, radius=2 * S, fill=(255, 255, 255, 255))
R(44, 96, 52, 104, radius=2 * S, fill=(255, 209, 102, 255))
R(128, 96, 136, 104, radius=2 * S, fill=(255, 209, 102, 255))
R(72, 24, 108, 31, radius=3 * S, fill=(255, 255, 255, 235))
R(80, 15, 100, 22, radius=3 * S, fill=(255, 255, 255, 170))
out = out.resize((180, 180), Image.LANCZOS)
out.save(ROOT / "assets" / "icon-180.png")
print("wrote", ROOT / "assets" / "icon-180.png", out.size)
