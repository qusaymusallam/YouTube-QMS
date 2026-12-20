#!/usr/bin/env python3
"""Regenerate the QMS branding assets (dev-only; needs Pillow).

The generated PNG/XML files are committed next to this script, so build.py
itself stays standard-library only. Run this only when changing the artwork:

    python3 branding/generate_branding.py

Layout follows the Morphe patch options:
  icon/mipmap-<dpi>/morphe_adaptive_{background,foreground}_custom.png
  icon/drawable-<dpi>/morphe_notification_icon_custom.png
  icon/drawable/morphe_adaptive_monochrome_custom.xml
  header/drawable-<dpi>/morphe_header_custom_{light,dark}.png
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
]
RED = (230, 33, 23, 255)
DARK = (16, 16, 18, 255)
WHITE = (255, 255, 255, 255)
BLACK = (10, 10, 10, 255)


def font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def draw_play(draw: ImageDraw.ImageDraw, box, fill=RED, triangle=WHITE):
    """Original rounded play-button mark inside box=(x0,y0,x1,y1)."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    draw.rounded_rectangle(box, radius=h * 0.28, fill=fill)
    cx, cy = x0 + w / 2, y0 + h / 2
    tw, th = w * 0.34, h * 0.52
    draw.polygon(
        [(cx - tw / 2, cy - th / 2), (cx - tw / 2, cy + th / 2),
         (cx + tw / 2, cy)],
        fill=triangle,
    )


def icon_background(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), DARK)
    # Subtle red glow in the lower half, kept behind the foreground mark.
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(glow)
    for i in range(size):
        t = i / size
        if t > 0.55:
            a = int(70 * (t - 0.55) / 0.45)
            draw.line([(0, i), (size, i)], fill=(230, 33, 23, a))
    return Image.alpha_composite(img, glow)


def user_icon() -> Image.Image | None:
    """Qusayy's own QM artwork (branding/user-icon.png), if present."""
    path = ROOT / "user-icon.png"
    if path.is_file():
        return Image.open(path).convert("RGBA")
    return None


def icon_foreground(size: int) -> Image.Image:
    art = user_icon()
    if art is not None:
        # His rounded-square artwork centred in the adaptive safe zone,
        # over the dark background layer.
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        inner = int(size * 0.82)
        img.alpha_composite(
            art.resize((inner, inner), Image.LANCZOS),
            ((size - inner) // 2, (size - inner) // 2))
        return img
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    s = size
    # Content stays inside the adaptive-icon safe zone (centre ~66%).
    # Launcher lettering is a big, clear "QM" (Qusayy's request); the
    # app name/branding elsewhere stays QMS.
    draw_play(draw, (s * 0.30, s * 0.15, s * 0.70, s * 0.42))
    f = font(int(s * 0.27))
    draw.text((s / 2, s * 0.51), "QM", font=f, fill=WHITE, anchor="ma",
              stroke_width=max(1, int(s * 0.008)), stroke_fill=WHITE)
    return img


def notification_icon(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    s = size
    draw.rounded_rectangle((s * 0.04, s * 0.18, s * 0.96, s * 0.82),
                           radius=s * 0.20, outline=WHITE,
                           width=max(1, int(s * 0.08)))
    draw.polygon([(s * 0.40, s * 0.34), (s * 0.40, s * 0.66),
                  (s * 0.68, s * 0.50)], fill=WHITE)
    return img


GOLD = (245, 180, 49, 255)


def header(width: int, height: int, text_fill) -> Image.Image:
    """'▶ YouTube / QM Premium' header logo (Qusayy's request).

    Two lines next to the play button so the full name stays legible
    in the stock header canvas (~2.6:1): "YouTube" bold on top,
    "QM Premium" in gold below. Font sizes shrink to fit the width.
    """
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    h = height
    draw_play(draw, (h * 0.03, h * 0.20, h * 0.90, h * 0.80))
    tx = h * 1.02
    avail = width - tx - h * 0.03

    def fit(text: str, size: int):
        while size > 8:
            f = font(size)
            if draw.textlength(text, font=f) <= avail:
                return f
            size -= 2
        return font(size)

    f1 = fit("YouTube", int(h * 0.42))
    draw.text((tx, h * 0.30), "YouTube", font=f1, fill=text_fill,
              anchor="lm", stroke_width=max(1, int(h * 0.008)),
              stroke_fill=text_fill)
    f2 = fit("QM Premium", int(h * 0.30))
    draw.text((tx + h * 0.02, h * 0.70), "QM Premium", font=f2,
              fill=GOLD, anchor="lm",
              stroke_width=max(1, int(h * 0.006)), stroke_fill=GOLD)
    return img


def save(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    print(path.relative_to(ROOT), img.size)


def main() -> None:
    for dpi, size in [("mdpi", 108), ("hdpi", 162), ("xhdpi", 216),
                      ("xxhdpi", 324), ("xxxhdpi", 432)]:
        folder = ROOT / "icon" / f"mipmap-{dpi}"
        save(icon_background(size),
             folder / "morphe_adaptive_background_custom.png")
        save(icon_foreground(size),
             folder / "morphe_adaptive_foreground_custom.png")
    # Legacy (pre-adaptive) launcher PNGs: full composite at 48dp.
    for dpi, size in [("mdpi", 48), ("hdpi", 72), ("xhdpi", 96),
                      ("xxhdpi", 144), ("xxxhdpi", 192)]:
        art = user_icon()
        legacy = art if art is not None else Image.alpha_composite(
            icon_background(432), icon_foreground(432))
        save(legacy.resize((size, size), Image.LANCZOS),
             ROOT / "icon" / f"mipmap-{dpi}" / "qm_launcher_legacy.png")
    for dpi, size in [("mdpi", 24), ("hdpi", 36), ("xhdpi", 48),
                      ("xxhdpi", 72), ("xxxhdpi", 96)]:
        save(notification_icon(size),
             ROOT / "icon" / f"drawable-{dpi}"
             / "morphe_notification_icon_custom.png")
    for dpi, (w, h) in [("hdpi", (194, 72)), ("xhdpi", (258, 96)),
                        ("xxhdpi", (387, 144)), ("xxxhdpi", (516, 192))]:
        folder = ROOT / "header" / f"drawable-{dpi}"
        # *_light is shown on light themes (dark text), *_dark on dark ones.
        save(header(w, h, BLACK), folder / "morphe_header_custom_light.png")
        save(header(w, h, WHITE), folder / "morphe_header_custom_dark.png")

    monochrome = ROOT / "icon" / "drawable" / \
        "morphe_adaptive_monochrome_custom.xml"
    monochrome.parent.mkdir(parents=True, exist_ok=True)
    monochrome.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<vector xmlns:android="http://schemas.android.com/apk/res/android"\n'
        '    android:width="108dp"\n'
        '    android:height="108dp"\n'
        '    android:viewportWidth="108"\n'
        '    android:viewportHeight="108">\n'
        # Themed-icon layer: big QM lettering drawn as strokes.
        '    <path\n'
        '        android:strokeColor="#FF000000"\n'
        '        android:strokeWidth="9"\n'
        '        android:strokeLineCap="round"\n'
        '        android:strokeLineJoin="round"\n'
        '        android:pathData="M38,30 a17,17 0 1,0 0.1,0 '
        'M46,58 L56,70 '
        'M66,72 L66,36 L79,56 L92,36 L92,72"/>\n'
        '</vector>\n',
        encoding="utf-8")
    print(monochrome.relative_to(ROOT))

    # Stock wordmark header files (DEFAULT/REGULAR/PREMIUM entries):
    # same artwork at the exact stock canvas sizes, PNG and WebP.
    # build.py maps the obfuscated APK entry names to these assets.
    stock_sizes = [(122, 48), (183, 72), (184, 72), (244, 96), (366, 144),
                   (488, 192), (129, 48), (194, 72), (258, 96),
                   (387, 144), (516, 192)]
    for w, h in stock_sizes:
        for theme, fill in (("dark", WHITE), ("light", BLACK)):
            art = header(w, h, fill)
            folder = ROOT / "header" / "stock"
            folder.mkdir(parents=True, exist_ok=True)
            art.save(folder / f"header_{theme}_{w}x{h}.png")
            art.save(folder / f"header_{theme}_{w}x{h}.webp",
                     lossless=True)
    print("header/stock:", len(stock_sizes) * 2, "sizes x png/webp")

    preview = Image.alpha_composite(icon_background(432),
                                    icon_foreground(432))
    save(preview, ROOT / "qms-icon-preview.png")
    # Header preview on a dark bar, as it appears in the app.
    bar = Image.new("RGBA", (1032, 260), (0, 0, 0, 255))
    bar.alpha_composite(header(1032, 384, WHITE).resize((696, 260),
                                                         Image.LANCZOS),
                        (320, 0))
    save(bar, ROOT / "qms-header-preview.png")


if __name__ == "__main__":
    main()
