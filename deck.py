"""Feed player card: full-bleed cover, title, artist and progress, drawn with Pillow."""

import asyncio
import hashlib
import re
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from PIL import Image, ImageDraw, ImageFont, ImageOps

from music import SEARCHING, cover_url

W, H = 720, 760
PAD = 52
FONTS = {
    "bold": [
        ("/usr/share/fonts/opentype/inter/Inter-Bold.otf", 0),
        ("/usr/share/fonts/truetype/inter/Inter-Bold.ttf", 0),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
        ("/System/Library/Fonts/HelveticaNeue.ttc", 1),
        ("/Library/Fonts/Arial Bold.ttf", 0),
    ],
    "regular": [
        ("/usr/share/fonts/opentype/inter/Inter-Medium.otf", 0),
        ("/usr/share/fonts/opentype/inter/Inter-Regular.otf", 0),
        ("/usr/share/fonts/truetype/inter/Inter-Regular.ttf", 0),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0),
        ("/System/Library/Fonts/HelveticaNeue.ttc", 0),
        ("/Library/Fonts/Arial.ttf", 0),
    ],
}
_fonts = {}
HOSTS = (
    "googleusercontent.com",
    "ytimg.com",
    "audius.co",
    "audius.network",
    "sndcdn.com",
    "userapi.com",
    "vk.com",
    "vk-cdn.net",
)


async def fetch_art(session, value):
    url = cover_url(value)
    host = urlsplit(url).hostname or ""
    if not any(host == domain or host.endswith("." + domain) for domain in HOSTS):
        return None
    large = (
        re.sub(r"=w\d+-h\d+(?=-|$)", "=w800-h800", url)
        if host.endswith(".googleusercontent.com")
        else url
    )
    for target in dict.fromkeys((large, url)):
        try:
            async with session.get(target, allow_redirects=False, timeout=5) as r:
                if r.status != 200 or r.content_type not in {
                    "image/jpeg",
                    "image/png",
                    "image/webp",
                    "image/avif",
                }:
                    continue
                body = bytearray()
                async for chunk in r.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body) > 4 * 1024 * 1024:
                        return None
                if body:
                    return bytes(body), r.content_type
        except (aiohttp.ClientError, TimeoutError, ValueError):
            continue
    return None


def clock(seconds):
    m, s = divmod(int(seconds), 60)
    return f"{m // 60}:{m % 60:02}:{s:02}" if m >= 60 else f"{m}:{s:02}"


def font(kind, size):
    key = kind, size
    if key not in _fonts:
        for path, index in FONTS[kind]:
            if Path(path).is_file():
                _fonts[key] = ImageFont.truetype(path, size, index=index)
                break
        else:
            _fonts[key] = ImageFont.load_default(size)
    return _fonts[key]


def fit(draw, text, face, width):
    text = " ".join(text.split())
    if draw.textlength(text, font=face) <= width:
        return text
    while text and draw.textlength(text + "…", font=face) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def accent(cover):
    """Dominant, slightly brightened colour of the artwork for the card stripe."""
    small = cover.convert("RGB").resize((24, 24), Image.BILINEAR)
    colors = sorted(small.getcolors(24 * 24), reverse=True)
    best = max(
        colors[:40],
        key=lambda c: c[0] * (0.3 + max(c[1]) - min(c[1])) / 255,
    )[1]
    peak = max(best) or 1
    scale = min(1.0, 235 / peak) if peak > 120 else 160 / peak
    return tuple(min(255, int(v * scale)) for v in best)


def placeholder():
    image = Image.new("RGB", (W, H))
    top, bottom = (58, 52, 84), (18, 18, 22)
    draw = ImageDraw.Draw(image)
    for y in range(H):
        t = y / H
        draw.line(
            [(0, y), (W, y)],
            fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)),
        )
    note = (255, 255, 255, 70)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = W // 2, int(H * 0.36)
    d.ellipse((cx - 110, cy + 40, cx - 10, cy + 120), fill=note)
    d.ellipse((cx + 50, cy + 10, cx + 150, cy + 90), fill=note)
    d.rectangle((cx - 30, cy - 120, cx - 10, cy + 80), fill=note)
    d.rectangle((cx + 130, cy - 150, cx + 150, cy + 50), fill=note)
    d.polygon(
        [(cx - 30, cy - 120), (cx + 150, cy - 150), (cx + 150, cy - 100), (cx - 30, cy - 70)],
        fill=note,
    )
    image.paste(layer, (0, 0), layer)
    return image


def card(title, artist, elapsed, total, status="", cover=None):
    """Return (jpeg bytes, accent colour) for the Spotify-style player card."""
    art = None
    if cover:
        try:
            art = Image.open(BytesIO(cover))
            art.draft("RGB", (W * 2, H * 2))
            art = ImageOps.exif_transpose(art).convert("RGB")
        except (OSError, ValueError, Image.DecompressionBombError):
            art = None
    if art:
        image = ImageOps.fit(art, (W, H), Image.LANCZOS, centering=(0.5, 0.4))
        color = accent(art)
    else:
        image = placeholder()
        color = (169, 152, 255)
    image = image.convert("RGBA")

    shade = Image.new("L", (1, H))
    start = int(H * 0.42)
    for y in range(H):
        t = max(0.0, (y - start) / (H - start))
        shade.putpixel((0, y), int(255 * min(0.94, 0.12 + 0.95 * t**1.3)))
    shade = shade.resize((W, H))
    black = Image.new("RGBA", (W, H), (8, 8, 10, 255))
    image = Image.composite(black, image, shade)

    ink = Image.new("RGBA", (W, H), (0, 0, 0, 0))  # translucent text and bars
    draw = ImageDraw.Draw(ink)
    width = W - 2 * PAD
    bar_y = H - 120
    big = font("bold", 58)
    name = fit(draw, title, big, width)
    draw.text((PAD, bar_y - 128), name, font=big, fill=(255, 255, 255))
    small = font("regular", 32)
    draw.text(
        (PAD, bar_y - 58),
        fit(draw, artist, small, width),
        font=small,
        fill=(255, 255, 255, 190),
    )

    fraction = min(1.0, elapsed / total) if total else 0.0
    draw.rounded_rectangle(
        (PAD, bar_y, W - PAD, bar_y + 7), radius=4, fill=(255, 255, 255, 80)
    )
    if fraction > 0:
        end = PAD + max(7, int(width * fraction))
        draw.rounded_rectangle((PAD, bar_y, end, bar_y + 7), radius=4, fill="white")
    clock_face = font("regular", 26)
    draw.text(
        (PAD, bar_y + 26), clock(elapsed), font=clock_face, fill=(255, 255, 255, 200)
    )
    right = clock(total) if total else "–:––"
    draw.text(
        (W - PAD, bar_y + 26),
        right,
        font=clock_face,
        fill=(255, 255, 255, 200),
        anchor="ra",
    )

    if status:
        pill = font("bold", 22)
        label_w = draw.textlength(status, font=pill)
        draw.rounded_rectangle(
            (PAD - 4, PAD - 4, PAD + label_w + 36, PAD + 42),
            radius=23,
            fill=(0, 0, 0, 150),
        )
        draw.text((PAD + 16, PAD + 19), status, font=pill, fill="white", anchor="lm")
    image = Image.alpha_composite(image, ink)

    out = BytesIO()
    image.convert("RGB").save(out, "JPEG", quality=88, optimize=True)
    return out.getvalue(), (color[0] << 16) | (color[1] << 8) | color[2]


class Deck:
    def __init__(self, session):
        self.session = session
        self.last_url = None
        self.photo = None
        self.job = None
        self.last = None
        self.frame = None

    def close(self):
        if self.job:
            self.job.cancel()
            self.job = None
        self.last_url = self.photo = self.last = self.frame = None

    async def load(self, p, url):
        result = await fetch_art(self.session, url)
        if not result:
            return
        async with p.lock:
            if (
                not p.queue.current
                or self.last_url != url
                or p.queue.current.cover != url
            ):
                return
            self.photo = result
            if p.message:
                await p.notify(p)

    async def render(self, p):
        t = p.queue.current
        waiting = t.source == SEARCHING or bool(p.opening)
        if t.cover != self.last_url:
            self.close()
            self.last_url = t.cover
            if t.cover and not p.cover_file and self.session:
                self.job = asyncio.create_task(self.load(p, t.cover))
        image = (
            p.cover_file[1] if p.cover_file else self.photo[0] if self.photo else None
        )
        elapsed = int(p.audio.elapsed) if p.audio else 0
        if t.seconds:
            elapsed = min(elapsed, t.seconds)
        status = (
            "ПОИСК" if waiting else "ПАУЗА" if p.voice and p.voice.is_paused() else ""
        )
        stamp = (
            t.source,
            t.key,
            t.title,
            t.artist,
            t.seconds,
            elapsed,
            status,
            id(image),
        )
        if self.last == stamp:
            return self.frame
        output, color = await asyncio.wait_for(
            asyncio.to_thread(
                card, t.title, t.artist or t.source, elapsed, t.seconds, status, image
            ),
            timeout=4,
        )
        filename = "player-" + hashlib.sha256(output).hexdigest()[:16] + ".jpg"
        self.last = stamp
        total = clock(t.seconds) if t.seconds else "–:––"
        self.frame = (
            filename,
            output,
            f"{t.label} · {clock(elapsed)} / {total} {status}".strip()[:900],
            color,
        )
        return self.frame
