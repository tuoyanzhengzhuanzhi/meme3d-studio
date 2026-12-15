"""Build the original synthetic demo art used in the README (no third-party artwork)."""
from pathlib import Path
import sys

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import studio_core as S  # noqa: E402


def build_demo_input() -> Image.Image:
    im = Image.new("RGB", (512, 512), (255, 255, 255))
    d = ImageDraw.Draw(im)
    # speech-bubble plaque
    d.rounded_rectangle((62, 96, 450, 390), radius=64, fill=(255, 176, 68), outline=(42, 46, 78), width=12)
    d.polygon([(150, 380), (122, 458), (222, 388)], fill=(255, 176, 68), outline=(42, 46, 78))
    d.line([(150, 382), (122, 456), (218, 390)], fill=(42, 46, 78), width=11)
    # eyes with dark pupils
    for cx in (192, 322):
        d.ellipse((cx - 44, 160, cx + 44, 248), fill=(255, 255, 255), outline=(42, 46, 78), width=10)
        d.ellipse((cx - 17, 182, cx + 17, 228), fill=(42, 46, 78))
        d.ellipse((cx - 2, 194, cx + 9, 207), fill=(255, 255, 255))
    # teal glasses bridge + arms
    d.line([(236, 204), (278, 204)], fill=(24, 152, 150), width=14)
    d.line([(148, 196), (104, 178)], fill=(24, 152, 150), width=14)
    d.line([(366, 196), (410, 178)], fill=(24, 152, 150), width=14)
    # happy mouth
    d.arc((198, 250, 318, 352), 18, 162, fill=(42, 46, 78), width=14)
    # cheeks
    d.ellipse((112, 270, 156, 300), fill=(255, 96, 128))
    d.ellipse((358, 270, 402, 300), fill=(255, 96, 128))
    # little pixel sparkles
    for x, y, c in ((420, 60, (24, 152, 150)), (78, 48, (42, 46, 78)), (450, 106, (255, 96, 128))):
        d.rectangle((x, y, x + 16, y + 16), fill=c)
    return im


def main():
    out = ROOT / "assets"
    out.mkdir(exist_ok=True)
    img = build_demo_input()
    img.save(out / "demo_input.png")
    cfg = {
        "form": "keychain", "target_w_mm": 55, "nozzle_mm": 0.4, "colors": 4,
        "bg_mode": "remove", "shape": "silhouette", "island_mode": "keep",
        "geometry": "stepped", "base_mm": 2.4, "color_delta_mm": 0.6,
        "printer": "", "magnet": {"enabled": False},
        "tab": {"enabled": True, "side": "top", "pos": 0.5, "shape": "rounded_rect",
                "width_mm": 14, "depth_mm": 8, "radius_mm": 3, "overlap_mm": 2,
                "hole": "round", "hole_d_mm": 4.5},
    }
    res = S.process_image(img.convert("RGBA"), cfg)
    grid = res["grid"]
    labels = S.b64_decode(res["labels_b64"], (grid["H"], grid["W"]))
    cfg2 = dict(cfg, cell_mm=grid["cell_mm"])
    files, warnings = S.export_item(labels, cfg2, res["palette"], name="demo", filament_types=["PLA Basic"] * len(res["palette"]))
    (out / "demo_pattern.png").write_bytes(files["demo_pattern.png"])
    print("demo written:", grid, "palette:", res["palette"], "warnings:", len(warnings))


if __name__ == "__main__":
    main()
