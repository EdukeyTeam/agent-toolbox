"""Render text, checklists, pictures and QR codes to 384-dot black and white images."""

import shutil
import subprocess
import tempfile
from pathlib import Path

import segno
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from .protocol import WIDTH

FONT_DIRS = (  # Debian and Ubuntu, Arch, Fedora
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/usr/share/fonts/TTF"),
    Path("/usr/share/fonts/dejavu-sans-fonts"),
)
BROWSERS = ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser")
MAX_HEIGHT = 4000  # about 50 cm of paper
MARGIN = 6


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    name = f"DejaVuSans{'-Bold' if bold else ''}.ttf"
    for folder in FONT_DIRS:
        if (folder / name).exists():
            return ImageFont.truetype(folder / name, size)
    raise ValueError(f"{name} is missing; install the DejaVu fonts")


def _check_height(height: int) -> None:
    if height > MAX_HEIGHT:
        raise ValueError(f"Too long: over {MAX_HEIGHT // 80} cm of paper. Shorten or split it.")


def _fitting(word: str, font: ImageFont.FreeTypeFont, width: int) -> int:
    count = 1
    while count < len(word) and font.getlength(word[: count + 1]) <= width:
        count += 1
    return count


def _wrap(text: str, font: ImageFont.FreeTypeFont, width: int, limit: int = 10_000) -> list[str]:
    lines = []
    for paragraph in text.expandtabs(4).splitlines():
        if len(lines) > limit:
            break
        line = paragraph[: len(paragraph) - len(paragraph.lstrip())]
        for word in paragraph.split():
            candidate = f"{line} {word}" if line.strip() else line + word
            if font.getlength(candidate) <= width:
                line = candidate
                continue
            if line.strip():
                lines.append(line)
            # split long words such as URLs
            while len(lines) <= limit and (cut := _fitting(word, font, width)) < len(word):
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        lines.append(line)
    return lines


def stack(images: list[Image.Image], gap: int = 8) -> Image.Image:
    height = sum(i.height for i in images) + gap * (len(images) - 1)
    _check_height(height)
    page, y = Image.new("L", (WIDTH, height), 255), 0
    for image in images:
        page.paste(image, ((WIDTH - image.width) // 2, y))
        y += image.height + gap
    return page


def text(content: str, size: int = 26, bold: bool = False, align: str = "left", indent: int = 0) -> Image.Image:
    if not content.strip():
        raise ValueError("There is no text to print")
    if not 12 <= size <= 120:
        raise ValueError("Font size must be 12-120")
    if align not in ("left", "center", "right"):
        raise ValueError("Align must be left, center or right")
    font = _font(size, bold)
    room = WIDTH - 2 * MARGIN - indent
    step = round(size * 1.3)
    content = "\n".join(line.rstrip() for line in content.splitlines()).strip("\n")
    lines = _wrap(content, font, room, MAX_HEIGHT // step)
    _check_height(step * len(lines) + MARGIN)
    page = Image.new("L", (WIDTH, step * len(lines) + MARGIN), 255)
    draw = ImageDraw.Draw(page)
    for row, line in enumerate(lines):
        spare = room - font.getlength(line)
        x = MARGIN + indent + {"left": 0, "center": spare / 2, "right": spare}[align]
        draw.text((x, row * step), line, 0, font=font)
    return page


def checklist(title: str, items: list[str], size: int = 26) -> Image.Image:
    items = [item for item in items if item.strip()]
    if not items:
        raise ValueError("The list is empty")
    parts = [text(title, size + 8, bold=True)] if title.strip() else []
    if parts:
        rule = Image.new("L", (WIDTH, 3), 0)
        parts.append(rule)
    for item in items:
        row = text(item, size, indent=size + 12)
        ImageDraw.Draw(row).rectangle((MARGIN, 4, MARGIN + size - 2, 2 + size), outline=0, width=3)
        parts.append(row)
    return stack(parts)


def tone(grey: Image.Image, gamma: float) -> Image.Image:
    """Brighten midtones, because dots spread on paper, and keep black areas below 85% ink."""
    return grey.point([round(38 + 217 * (value / 255) ** (1 / gamma)) for value in range(256)])


def atkinson(grey: Image.Image) -> Image.Image:
    width, height = grey.size
    stride = width + 4  # spare cells take the error that falls off the edges
    cells = [0.0] * (stride * (height + 3))
    pixels = grey.tobytes()
    for y in range(height):
        for x in range(width):
            cells[y * stride + x + 1] = pixels[y * width + x]
    result = bytearray(width * height)
    for y in range(height):
        for x in range(width):
            at = y * stride + x + 1
            white = cells[at] >= 128
            result[y * width + x] = 255 if white else 0
            error = (cells[at] - (255 if white else 0)) / 8
            for step in (1, 2, stride - 1, stride, stride + 1, 2 * stride):
                cells[at + step] += error
    return Image.frombytes("L", grey.size, bytes(result))


def drawing(grey: Image.Image, sigma: float, strength: int, cut: int) -> Image.Image:
    """Turn a photo into pen strokes (extended difference of Gaussians), without grey dots.

    A higher cut keeps dark areas black; a cut below zero leaves only outlines.
    """
    fine = grey.filter(ImageFilter.GaussianBlur(sigma)).tobytes()
    coarse = grey.filter(ImageFilter.GaussianBlur(sigma * 1.6)).tobytes()
    ink = (255 if (1 + strength) * a - strength * b >= cut else 0 for a, b in zip(fine, coarse, strict=True))
    return Image.frombytes("L", grey.size, bytes(ink))


def remove_specks(image: Image.Image, smallest: int = 14) -> Image.Image:
    """Erase black spots of fewer than `smallest` connected dots."""
    width, height = image.size
    cells = bytearray(image.tobytes())
    seen = bytearray(len(cells))
    for start in range(len(cells)):
        if cells[start] or seen[start]:
            continue
        seen[start] = 1
        spot = [start]
        for at in spot:  # grows while it is read
            x, y = at % width, at // width
            for near_y in range(max(0, y - 1), min(height, y + 2)):
                for near in range(near_y * width + max(0, x - 1), near_y * width + min(width, x + 2)):
                    if not cells[near] and not seen[near]:
                        seen[near] = 1
                        spot.append(near)
        if len(spot) < smallest:
            for at in spot:
                cells[at] = 255
    return Image.frombytes("L", image.size, bytes(cells))


STYLES = {
    "photo": lambda grey: tone(grey, 1.3).convert("1").convert("L"),
    "contrast": lambda grey: atkinson(tone(grey, 1.3)),
    "ink": lambda grey: remove_specks(drawing(grey, 1.0, 20, 60), 6),
    "sketch": lambda grey: remove_specks(drawing(grey, 1.4, 40, -60)),
    "line-art": lambda grey: grey,  # cut to black and white by black_and_white()
}


def web_page(path: Path) -> Image.Image:
    """Lay out a local HTML or SVG file 384 dots wide in headless Chrome."""
    browser = next(filter(None, map(shutil.which, BROWSERS)), None)
    if not browser:
        raise ValueError("HTML and SVG files need Google Chrome or Chromium")
    if not path.is_file():
        raise ValueError(f"No such file: {path}")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        page, shot = Path(folder) / "page.html", Path(folder) / "page.png"
        source = path.resolve().as_uri()
        # No frame: Chrome may take the screenshot before a sandboxed frame is drawn
        head = f"""<!doctype html><meta charset="utf-8"><base href="{source}">
            <meta http-equiv="Content-Security-Policy" content="script-src 'none'; frame-src 'none'; object-src 'none'">"""
        if path.suffix.lower() == ".svg":
            content = f'<body style="margin:0"><img src="{source}" style="display:block;width:100%">'.encode()
        else:
            content = path.read_bytes()
        page.write_bytes(head.encode() + content)
        command = [browser, "--headless=new", f"--user-data-dir={folder}/profile", "--hide-scrollbars"]
        # Send every web request to a closed port: a ticket must not leak what is written on it
        command += ["--proxy-server=127.0.0.1:9", "--proxy-bypass-list=<-loopback>"]
        command += ["--force-device-scale-factor=1", f"--window-size={WIDTH},{2 * MAX_HEIGHT}"]
        try:
            subprocess.run([*command, f"--screenshot={shot}", page.as_uri()], capture_output=True, timeout=60)
        except subprocess.TimeoutExpired as error:
            raise ValueError("The browser took too long to draw the page") from error
        if not shot.exists():
            raise ValueError("The browser could not draw the page")
        with Image.open(shot) as image:
            grey = image.convert("L")
    content = ImageOps.invert(black_and_white(grey).convert("L")).getbbox()  # only dots that print
    if not content:
        raise ValueError("The page has nothing dark enough to print")
    _check_height(content[3])
    return grey.crop((0, 0, WIDTH, content[3]))


def picture(path: str | Path, style: str = "photo") -> Image.Image:
    path = Path(path).expanduser()
    if path.suffix.lower() in (".html", ".htm", ".svg"):
        return refuse_black(web_page(path))
    try:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGBA")
    except Image.DecompressionBombError as error:
        raise ValueError("The picture has too many pixels; make it smaller first") from error
    flat = Image.new("RGBA", image.size, "white")
    flat.alpha_composite(image)
    grey = flat.convert("L")
    height = max(1, round(grey.height * WIDTH / grey.width))
    _check_height(height)
    grey = grey.resize((WIDTH, height), Image.Resampling.LANCZOS)
    if style != "line-art":
        grey = ImageOps.autocontrast(grey, cutoff=1)
    if style in ("photo", "contrast"):
        grey = ImageEnhance.Sharpness(grey).enhance(1.5)
    return refuse_black(STYLES[style](grey))


def refuse_black(page: Image.Image) -> Image.Image:
    black = black_and_white(page).histogram()[0] / (page.width * page.height)
    if black > 0.6:
        raise ValueError(
            f"{black:.0%} of the page would be black. Use ink, sketch or photo for photos, or invert a dark picture"
        )
    return page


def qr(content: str, caption: str = "", scale: int = 0) -> Image.Image:
    if not content.strip():
        raise ValueError("The QR code has no content")
    code = segno.make(content, error="m", micro=False)
    modules = code.symbol_size(border=4)[0]
    scale = scale or min(8, WIDTH // modules)
    if scale < 4:  # DENSO WAVE recommends at least 4 dots per module
        raise ValueError("Too much data for a readable QR code; use a shorter link")
    image = Image.new("L", (modules, modules), 255)
    image.putdata([0 if cell else 255 for row in code.matrix_iter(border=4) for cell in row])
    image = image.resize((modules * scale, modules * scale), Image.Resampling.NEAREST)
    return stack([image, text(caption, 24, align="center")] if caption.strip() else [image])


def black_and_white(image: Image.Image) -> Image.Image:
    # 160, not 128: keeps the grey edges of letters so thin strokes stay visible
    return image.point(lambda value: 255 if value >= 160 else 0).convert("1", dither=Image.Dither.NONE)


def to_raster(image: Image.Image) -> bytes:
    if image.width != WIDTH:
        raise ValueError(f"Image must be {WIDTH} dots wide")
    return bytes(byte ^ 0xFF for byte in black_and_white(image).tobytes())


def test_strip(label: str) -> Image.Image:
    """Lines, text, greys, a QR code and a black bar, to judge settings on real paper."""
    lines = Image.new("L", (WIDTH, 44), 255)
    draw = ImageDraw.Draw(lines)
    for width in range(1, 6):
        left = MARGIN + (width - 1) * 75
        draw.text((left, 0), str(width), 0, font=_font(16))
        for n in range(4):  # equal lines and gaps
            draw.rectangle((left + 16 + n * 2 * width, 0, left + 15 + n * 2 * width + width, 40), fill=0)
    ramp = Image.linear_gradient("L").rotate(90).resize((WIDTH, 40))
    parts = [text(label, 30, bold=True), lines]
    parts += [text(f"{size} Zażółć gęślą ção", size) for size in (16, 20, 24, 28)]
    for name, grey in (
        ("photo 1.0", tone(ramp, 1.0).convert("1").convert("L")),
        ("photo 1.3", STYLES["photo"](ramp)),
        ("contrast 1.3", STYLES["contrast"](ramp)),
    ):
        parts += [text(name, 16), grey]
    parts += [qr("https://example.com/pocket-printer", scale=4), Image.new("L", (WIDTH, 40), 0)]
    return stack(parts)
