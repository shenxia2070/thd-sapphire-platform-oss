from pathlib import Path

from PIL import Image, ImageDraw

SIZE = 256
SCALE = 4
DEST = Path("assets")


def icon():
    canvas = Image.new("RGBA", (SIZE * SCALE, SIZE * SCALE))
    draw = ImageDraw.Draw(canvas)

    def box(coords):
        return tuple(round(value * SCALE) for value in coords)

    draw.rounded_rectangle(box((8, 8, 248, 248)), radius=53 * SCALE, fill="#080b14", outline="#263249", width=2 * SCALE)
    draw.rounded_rectangle(box((11, 11, 245, 245)), radius=51 * SCALE, outline="#131d30", width=SCALE)

    ring = box((37, 37, 219, 219))
    draw.arc(ring, 33, 146, fill="#8996ad", width=7 * SCALE)
    draw.arc(ring, 153, 202, fill="#4fa0fa", width=10 * SCALE)
    draw.arc(ring, 211, 310, fill="#edf5ff", width=7 * SCALE)
    draw.arc(ring, 318, 333, fill="#70bfff", width=7 * SCALE)

    def position(x, y):
        return ((x - 0.15 * (y - 125)) * SCALE, y * SCALE)

    def polygon(points, color):
        draw.polygon([position(x, y) for x, y in points], fill=color)

    white = "#f7faff"
    polygon([(43, 96), (94, 96), (94, 108), (75, 108), (75, 158), (62, 158), (62, 108), (43, 108)], white)
    polygon([(102, 96), (115, 96), (115, 120), (137, 120), (137, 96), (150, 96), (150, 158),
             (137, 158), (137, 132), (115, 132), (115, 158), (102, 158)], white)
    polygon([(160, 96), (189, 96), (201, 102), (210, 114), (210, 140), (201, 152), (189, 158), (160, 158)], white)
    polygon([(173, 108), (185, 108), (193, 112), (197, 119), (197, 135), (193, 142), (185, 146), (173, 146)], "#080b14")

    return canvas.resize((SIZE, SIZE), Image.Resampling.LANCZOS)


result = icon()
result.save(DEST / "thd-icon.png")
result.save(DEST / "thd-icon.ico", sizes=[(i, i) for i in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)])
