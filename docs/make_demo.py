"""用 Scene 離線產生 README 的示範動畫（不會動到真正的滑鼠）。"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from effects import Scene, ease_in_out  # noqa: E402

W, H, FPS = 800, 450, 25
# (時間, x, y)：各時間點的游標位置，中間以緩動補間
PATH = [(0, 90, 360), (0.3, 90, 360), (0.8, 300, 130), (1.6, 300, 130), (2.1, 620, 250), (2.9, 620, 250),
        (3.3, 200, 260), (3.5, 200, 260), (4.3, 560, 150), (5.0, 560, 150), (6.6, 560, 150)]
EVENTS = [(0.85, "click", "left"), (2.15, "click", "right"), (3.45, "press", True), (4.35, "press", False),
          (4.36, "click", "left"), (5.0, "keys", ("Ctrl", "Shift", "S")), (5.2, "scroll", 1)]


def position(t):
    for (t0, x0, y0), (t1, x1, y1) in zip(PATH, PATH[1:]):
        if t <= t1:
            e = ease_in_out((t - t0) / (t1 - t0))
            return round(x0 + (x1 - x0) * e), round(y0 + (y1 - y0) * e)
    return PATH[-1][1:]


def background():
    img = Image.new("RGB", (W, H), (226, 229, 232))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((60, 40, W - 60, H - 90), radius=8, fill=(255, 255, 255), outline=(200, 203, 206))
    d.line((60, 72, W - 60, 72), fill=(228, 230, 232))
    for y, w in ((110, 300), (140, 520), (170, 470), (200, 540), (250, 260), (280, 500), (310, 430)):
        d.rounded_rectangle((100, y, 100 + w, y + 9), radius=4, fill=(232, 234, 236))
    return img.convert("RGBA")


scene, bg, frames, pending = Scene(), background(), [], list(EVENTS)
for n in range(int(PATH[-1][0] * FPS)):
    # 以 4 倍取樣讓拖尾平滑
    for sub in range(4):
        t = (n + sub / 4) / FPS
        x, y = position(t)
        if scene.pos and scene.pos != (x, y):
            scene.touch(t)
        scene.cursor(t, x, y)
    while pending and pending[0][0] <= t:
        _, kind, arg = pending.pop(0)
        if kind == "click":
            scene.click(t, x, y, arg)
        elif kind == "press":
            scene.pressed = arg
        elif kind == "keys":
            scene.keys(t, arg)
        else:
            scene.scroll(t, 0, arg)
    frame = bg.copy()
    layer = Image.new("RGBA", (W + 600, H + 600))
    for part in (scene.render_cursor(t), scene.render_hud(t, W // 2, H - 20)):
        if part:
            layer.alpha_composite(part[0], (part[1] + 300, part[2] + 300))
    frame.alpha_composite(layer.crop((300, 300, 300 + W, 300 + H)))
    ImageDraw.Draw(frame).polygon([(x, y), (x, y + 17), (x + 4, y + 13), (x + 7, y + 19), (x + 10, y + 18),
                                   (x + 7, y + 12), (x + 12, y + 12)], fill="white", outline="black")
    frames.append(frame.convert("RGB"))

palette = Image.new("RGB", (W, H * 6))
for i, k in enumerate((16, 23, 55, 95, 112, 132)):
    palette.paste(frames[k], (0, H * i))
palette = palette.quantize(255)
out = Path(__file__).with_name("demo.gif")
gif = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
gif[0].save(out, save_all=True, append_images=gif[1:], duration=1000 // FPS, loop=0, optimize=False)
print(out, len(frames), f"{out.stat().st_size / 1024:.0f} KB")
if len(sys.argv) > 1:
    sheet = Image.new("RGB", (W * 2, H * 4))
    for i, k in enumerate((16, 23, 50, 57, 97, 112, 129, 133)):
        sheet.paste(frames[k], (W * (i % 2), H * (i // 2)))
    sheet.save(sys.argv[1])
