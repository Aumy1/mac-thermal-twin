"""Draws AppIcon.icns. Needs Pillow; the finished icon is already in the project."""
import math
import sys

from PIL import Image, ImageDraw

STOPS = [(0, (34, 22, 62)), (.18, (88, 21, 108)), (.38, (156, 42, 98)), (.58, (218, 78, 60)), (.77, (248, 145, 34)), (1, (255, 232, 150))]


def ramp(f):
    for (a, ca), (b, cb) in zip(STOPS, STOPS[1:]):
        if f <= b:
            k = (f - a) / (b - a)
            return tuple(round(x + (y - x) * k) for x, y in zip(ca, cb))
    return STOPS[-1][1]


N, M = 1024, 100                       # Apple's icon grid: an 824 px plate on a 1024 px canvas
small = Image.new("RGB", (256, 256))
px = small.load()
for y in range(256):
    for x in range(256):
        d = math.hypot((x - 128) / 1.12, y - 128) / 128
        px[x, y] = ramp(max(0.0, min(1.0, .1 + .72 * math.exp(-(d / .52) ** 2))))
heat = small.resize((N - 2 * M,) * 2, Image.LANCZOS)
S = 4
mask = Image.new("L", ((N - 2 * M) * S // 2,) * 2)
ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), 185 * S // 2, fill=255)
mask = mask.resize(heat.size, Image.LANCZOS)
icon = Image.new("RGBA", (N, N))
icon.paste(heat, (M, M), mask)
# Solid, overlapping, semi-transparent shapes: the system adds its own light and shadow.
for half, radius, alpha in ((236, 92, 60), (168, 66, 110), (100, 40, 255)):
    layer = Image.new("RGBA", (N * 2, N * 2), (255, 255, 255, 0))
    ImageDraw.Draw(layer).rounded_rectangle((N - 2 * half, N - 2 * half, N + 2 * half, N + 2 * half), 2 * radius, fill=(255, 255, 255, alpha))
    icon.alpha_composite(layer.resize((N, N), Image.LANCZOS))
icon.save(sys.argv[1])
