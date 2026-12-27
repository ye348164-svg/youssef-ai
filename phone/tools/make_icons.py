"""Turn one picture into every launcher icon Android asks for.

He will send a profile picture, at whatever size and shape TikTok or a phone
camera produced. This script is the one step between that file and the APK:

* an **adaptive** icon (API 26+): the artwork on a 108dp canvas with the visible
  part inside the 72dp safe zone, so a circular, squircle or rounded-square mask
  never cuts a face in half;
* **legacy** square and round bitmaps for launchers older than that;
* a **background colour** taken from the picture's own edges, so the icon does not
  sit on a white card;
* every density, with **no upscaling**: a small source is used at its own size
  instead of being blown up into a blur;
* a **preview at launcher size** under the three masks, so the result is looked at
  before it ships instead of being trusted from a file listing.

    python3 phone/tools/make_icons.py --source profile.jpg --res phone/app/res \
        --preview /tmp/icon-preview.png
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

DENSITIES = {
    "mdpi": 1.0,
    "hdpi": 1.5,
    "xhdpi": 2.0,
    "xxhdpi": 3.0,
    "xxxhdpi": 4.0,
}

ADAPTIVE_CANVAS_DP = 108
SAFE_ZONE_DP = 72
LEGACY_DP = 48


def subject_centre(image: Image.Image) -> tuple:
    """Where the picture's busy, saturated part is: a face, usually.

    A blind centre-crop puts an off-centre face against the edge, and then the
    circular launcher mask cuts it in half. This weights every pixel by how much
    it differs from its neighbours and how saturated it is, and returns the
    centroid of that, so the crop follows the subject instead of the frame.
    """
    small = image.convert("RGB").resize((64, 64), Image.LANCZOS)
    # What the picture's own border looks like: that is the background, so the
    # subject is whatever is furthest from it in colour.
    border = [small.getpixel((x, 0)) for x in range(64)] + \
             [small.getpixel((x, 63)) for x in range(64)] + \
             [small.getpixel((0, y)) for y in range(64)] + \
             [small.getpixel((63, y)) for y in range(64)]
    base = tuple(sorted(pixel[channel] for pixel in border)[len(border) // 2] for channel in range(3))
    total = 0.0
    sum_x = 0.0
    sum_y = 0.0
    for y in range(64):
        for x in range(64):
            pixel = small.getpixel((x, y))
            distance = sum((pixel[channel] - base[channel]) ** 2 for channel in range(3)) ** 0.5 / 441.0
            weight = distance ** 2
            if weight <= 0.02:
                continue
            total += weight
            sum_x += weight * x
            sum_y += weight * y
    if total <= 0:
        return (image.width / 2.0, image.height / 2.0)
    return (sum_x / total / 64.0 * image.width, sum_y / total / 64.0 * image.height)


def load_square(source: Path) -> Image.Image:
    """A square crop around the subject. Never stretched: a face is not a rectangle."""
    image = source if isinstance(source, Image.Image) else Image.open(source)
    image = image.convert("RGBA")
    side = min(image.size)
    centre_x, centre_y = subject_centre(image)
    left = int(round(centre_x - side / 2))
    top = int(round(centre_y - side / 2))
    left = max(0, min(left, image.width - side))
    top = max(0, min(top, image.height - side))
    return image.crop((left, top, left + side, top + side))


def background_colour(image: Image.Image) -> tuple:
    """The average of the picture's border: a tone that belongs to the picture."""
    small = image.resize((32, 32), Image.LANCZOS)
    pixels = []
    for x in range(32):
        pixels.append(small.getpixel((x, 0)))
        pixels.append(small.getpixel((x, 31)))
    for y in range(32):
        pixels.append(small.getpixel((0, y)))
        pixels.append(small.getpixel((31, y)))
    count = len(pixels)
    red = sum(p[0] for p in pixels) // count
    green = sum(p[1] for p in pixels) // count
    blue = sum(p[2] for p in pixels) // count
    # Keep it dark enough that a light foreground still reads on it.
    if (red + green + blue) > 480:
        red, green, blue = int(red * 0.55), int(green * 0.55), int(blue * 0.55)
    return (red, green, blue, 255)


def fit(image: Image.Image, box: int) -> Image.Image:
    """The picture at exactly box x box, never upscaled past its own size."""
    side = min(min(image.size), box)
    resized = image.resize((side, side), Image.LANCZOS)
    if side == box:
        return resized
    canvas = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    offset = (box - side) // 2
    canvas.paste(resized, (offset, offset), resized)
    return canvas


def rounded_mask(size: int, radius_ratio: float) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    radius = int(size * radius_ratio)
    draw.rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return mask


def circle_mask(size: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((0, 0, size - 1, size - 1), fill=255)
    return mask


def ink_only(image: Image.Image, background: tuple) -> Image.Image:
    """The logo's ink with the background keyed out.

    A logo is not a photo: the background is part of the design, so it belongs on
    the background layer, and the foreground must be transparent where it is. That
    is also what stops a seam showing when a launcher tints or animates the two
    layers separately.
    """
    source = image.convert("RGB")
    out = Image.new("RGBA", source.size, (0, 0, 0, 0))
    pixels = source.load()
    target = out.load()
    base = background[:3]
    for y in range(source.height):
        for x in range(source.width):
            pixel = pixels[x, y]
            distance = max(abs(pixel[channel] - base[channel]) for channel in range(3))
            # A JPEG background is not one exact colour: it is #000000 plus noise.
            # A floor keeps that noise from turning the whole frame into foreground,
            # and the ramp above it keeps the letters' anti-aliased edge.
            if distance <= 32:
                continue
            alpha = min(255, (distance - 32) * 4)
            target[x, y] = (pixel[0], pixel[1], pixel[2], alpha)
    return out


def ink_bbox(image: Image.Image) -> tuple:
    box = image.getbbox()
    return box if box else (0, 0, image.width, image.height)


def write_logo(res: Path, ink: Image.Image, colour: tuple, fill: float = 0.94) -> None:
    """The whole lockup, as large as the safe zone allows, never cropped."""
    box = ink_bbox(ink)
    lockup = ink.crop(box)
    for name, scale in DENSITIES.items():
        canvas = int(ADAPTIVE_CANVAS_DP * scale)
        safe = int(SAFE_ZONE_DP * scale)
        room = int(safe * fill)
        # Fit the lockup by its longer side, so a wide wordmark uses the full
        # width of the safe zone and the dot is never the thing that gets cut.
        ratio = min(room / lockup.width, room / lockup.height)
        width = max(1, int(lockup.width * ratio))
        height = max(1, int(lockup.height * ratio))
        art = lockup.resize((width, height), Image.LANCZOS)
        layer = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
        layer.paste(art, ((canvas - width) // 2, (canvas - height) // 2), art)
        folder = res / f"mipmap-{name}"
        folder.mkdir(parents=True, exist_ok=True)
        layer.save(folder / "ic_launcher_foreground.png")

    anydpi = res / "mipmap-anydpi-v26"
    anydpi.mkdir(parents=True, exist_ok=True)
    for name in ("ic_launcher", "ic_launcher_round"):
        (anydpi / f"{name}.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
            '    <background android:drawable="@color/ic_launcher_background" />\n'
            '    <foreground android:drawable="@mipmap/ic_launcher_foreground" />\n'
            '</adaptive-icon>\n',
            encoding="utf-8",
        )
    values = res / "values"
    values.mkdir(parents=True, exist_ok=True)
    (values / "colors.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
        f'    <color name="ic_launcher_background">#{colour[0]:02X}{colour[1]:02X}{colour[2]:02X}</color>\n'
        '</resources>\n',
        encoding="utf-8",
    )

    # Legacy icons are the same design flattened onto the background.
    for name, scale in DENSITIES.items():
        size = int(LEGACY_DP * scale)
        folder = res / f"mipmap-{name}"
        folder.mkdir(parents=True, exist_ok=True)
        room = int(size * 0.86)
        ratio = min(room / lockup.width, room / lockup.height)
        width = max(1, int(lockup.width * ratio))
        height = max(1, int(lockup.height * ratio))
        art = lockup.resize((width, height), Image.LANCZOS)
        square = Image.new("RGBA", (size, size), colour)
        square.paste(art, ((size - width) // 2, (size - height) // 2), art)
        square.convert("RGB").save(folder / "ic_launcher.png")
        round_icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        round_icon.paste(square, (0, 0))
        round_icon.putalpha(circle_mask(size))
        round_icon.save(folder / "ic_launcher_round.png")


def write_logo_preview(path: Path, ink: Image.Image, colour: tuple) -> None:
    """The icon as a launcher draws it, at launcher size and at store size.

    An adaptive icon is a 108dp canvas, and the launcher masks the whole canvas:
    the visible part is the middle ~72dp. So the preview has to render the canvas
    and mask *that*, not draw the logo onto a full icon, or it flatters the result.
    """
    box = ink_bbox(ink)
    lockup = ink.crop(box)
    scale = 3  # xxhdpi

    def adaptive_canvas(px_per_dp: int) -> Image.Image:
        canvas = ADAPTIVE_CANVAS_DP * px_per_dp
        safe = int(SAFE_ZONE_DP * px_per_dp * 0.94)
        ratio = min(safe / lockup.width, safe / lockup.height)
        width = max(1, int(lockup.width * ratio))
        height = max(1, int(lockup.height * ratio))
        art = lockup.resize((width, height), Image.LANCZOS)
        icon = Image.new("RGBA", (canvas, canvas), colour)
        icon.paste(art, ((canvas - width) // 2, (canvas - height) // 2), art)
        return icon

    def masked(icon: Image.Image, kind: str) -> Image.Image:
        size = icon.size[0]
        out = icon.copy()
        if kind == "circle":
            out.putalpha(circle_mask(size))
        elif kind == "squircle":
            out.putalpha(rounded_mask(size, 0.28))
        return out

    def full_bleed(size: int) -> Image.Image:
        """The store icon: the design edge to edge, no mask, logo bigger."""
        room = int(size * 0.78)
        ratio = min(room / lockup.width, room / lockup.height)
        width = max(1, int(lockup.width * ratio))
        height = max(1, int(lockup.height * ratio))
        art = lockup.resize((width, height), Image.LANCZOS)
        icon = Image.new("RGBA", (size, size), colour)
        icon.paste(art, ((size - width) // 2, (size - height) // 2), art)
        return icon

    launcher_px = 48 * scale           # what the launcher draws at xxhdpi
    mdpi_px = 48                       # the worst case: a 48px icon
    store_px = 512

    panel = launcher_px * 3 + 40
    canvas = Image.new("RGB", (panel + store_px + 60, max(store_px, launcher_px * 2) + 90),
                       (24, 26, 30))
    draw = ImageDraw.Draw(canvas)

    base = adaptive_canvas(scale)
    x = 20
    for kind in ("circle", "squircle", "square"):
        icon = masked(base, kind).resize((launcher_px, launcher_px), Image.LANCZOS)
        canvas.paste(icon, (x, 20), icon)
        draw.text((x, 20 + launcher_px + 6), f"48dp {kind}", fill=(180, 186, 196))
        x += launcher_px + 10

    # The 48px worst case, magnified with nearest neighbour: legible or not is
    # decided here, not in the pretty 144px version.
    tiny = masked(adaptive_canvas(1), "circle").resize((mdpi_px, mdpi_px), Image.LANCZOS)
    tiny_big = tiny.resize((mdpi_px * 3, mdpi_px * 3), Image.NEAREST)
    canvas.paste(tiny_big, (20, launcher_px + 50), tiny_big)
    draw.text((20, launcher_px + 50 + mdpi_px * 3 + 6), "48px (mdpi) x3", fill=(180, 186, 196))

    store = full_bleed(store_px)
    canvas.paste(store, (panel + 40, 20), store)
    draw.text((panel + 40, 20 + store_px + 6), f"{store_px}px store", fill=(180, 186, 196))
    canvas.save(path)


def write_adaptive(res: Path, image: Image.Image, colour: tuple) -> None:
    for name, scale in DENSITIES.items():
        canvas = int(ADAPTIVE_CANVAS_DP * scale)
        safe = int(SAFE_ZONE_DP * scale)
        layer = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
        art = fit(image, safe)
        offset = (canvas - safe) // 2
        layer.paste(art, (offset, offset), art)
        folder = res / f"mipmap-{name}"
        folder.mkdir(parents=True, exist_ok=True)
        layer.save(folder / "ic_launcher_foreground.png")

    anydpi = res / "mipmap-anydpi-v26"
    anydpi.mkdir(parents=True, exist_ok=True)
    for name in ("ic_launcher", "ic_launcher_round"):
        (anydpi / f"{name}.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
            '    <background android:drawable="@color/ic_launcher_background" />\n'
            '    <foreground android:drawable="@mipmap/ic_launcher_foreground" />\n'
            '</adaptive-icon>\n',
            encoding="utf-8",
        )
    values = res / "values"
    values.mkdir(parents=True, exist_ok=True)
    (values / "colors.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
        f'    <color name="ic_launcher_background">#{colour[0]:02X}{colour[1]:02X}{colour[2]:02X}</color>\n'
        '</resources>\n',
        encoding="utf-8",
    )


def write_legacy(res: Path, image: Image.Image, colour: tuple) -> None:
    for name, scale in DENSITIES.items():
        size = int(LEGACY_DP * scale)
        folder = res / f"mipmap-{name}"
        folder.mkdir(parents=True, exist_ok=True)

        square = Image.new("RGBA", (size, size), colour)
        art = fit(image, size)
        square.paste(art, (0, 0), art)
        square.save(folder / "ic_launcher.png")

        round_icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        round_icon.paste(square, (0, 0))
        round_icon.putalpha(circle_mask(size))
        round_icon.save(folder / "ic_launcher_round.png")


def write_preview(path: Path, image: Image.Image, colour: tuple, size: int = 144) -> None:
    """What the launcher actually shows, under the three masks, at real size."""
    art = fit(image, size)
    canvas = Image.new("RGBA", (size * 3 + 96, size + 64), (24, 26, 30, 255))
    draw = ImageDraw.Draw(canvas)

    square = Image.new("RGBA", (size, size), colour)
    square.paste(art, (0, 0), art)

    circle = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    circle.paste(square, (0, 0))
    circle.putalpha(circle_mask(size))

    squircle = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    squircle.paste(square, (0, 0))
    squircle.putalpha(rounded_mask(size, 0.28))

    for index, icon in enumerate((circle, squircle, square)):
        x = 24 + index * (size + 24)
        canvas.paste(icon, (x, 32), icon)
        draw.text((x, size + 40), ("circle", "squircle", "square")[index], fill=(180, 186, 196, 255))
    canvas.convert("RGB").save(path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--res", required=True)
    parser.add_argument("--preview", default="")
    parser.add_argument("--mode", choices=("photo", "logo"), default="photo")
    parser.add_argument("--background", default="", help="logo mode: hex colour of the background, e.g. 000000")
    args = parser.parse_args()

    source = Path(args.source)
    res = Path(args.res)

    if args.mode == "logo":
        raw = Image.open(source).convert("RGB")
        if args.background:
            value = args.background.lstrip("#")
            colour = (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16), 255)
        else:
            colour = background_colour(raw.convert("RGBA"))
        ink = ink_only(raw, colour)
        box = ink_bbox(ink)
        write_logo(res, ink, colour)
        print(f"logo {source.name} {raw.size[0]}x{raw.size[1]}, background "
              f"#{colour[0]:02X}{colour[1]:02X}{colour[2]:02X} kept as the background layer")
        print(f"lockup {box[2] - box[0]}x{box[3] - box[1]} fitted whole inside the "
              f"{SAFE_ZONE_DP}dp safe zone of a {ADAPTIVE_CANVAS_DP}dp canvas, never cropped")
        if args.preview:
            write_logo_preview(Path(args.preview), ink, colour)
            print("preview:", args.preview)
        return 0

    image = load_square(source)
    colour = background_colour(image)
    write_adaptive(res, image, colour)
    write_legacy(res, image, colour)
    print(f"source {source.name} {image.size[0]}x{image.size[1]}, background #{colour[0]:02X}{colour[1]:02X}{colour[2]:02X}")
    print(f"adaptive foreground: {ADAPTIVE_CANVAS_DP}dp canvas, {SAFE_ZONE_DP}dp safe zone, "
          f"{len(DENSITIES)} densities; legacy square + round at {LEGACY_DP}dp, {len(DENSITIES)} densities")
    if args.preview:
        write_preview(Path(args.preview), image, colour)
        print("preview:", args.preview)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
