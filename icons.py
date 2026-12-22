"""White player icons uploaded once as application emojis. Unicode is the fallback."""

import logging
import re
from io import BytesIO

import discord
from PIL import Image, ImageDraw

VERSION = "1"  # bump after changing a drawing so Discord gets the new one
PREFIX = "md"
S = 512  # drawn large, downscaled for smooth edges
W = (255, 255, 255, 255)
EMOJI = {}

FALLBACK = {
    "shuffle": "🔀",
    "previous": "⏮️",
    "play": "▶️",
    "pause": "⏸️",
    "next": "⏭️",
    "repeat": "🔁",
    "repeat_one": "🔂",
    "more": "⋯",
    "search": "🔍",
    "queue": "🎧",
    "artist": "🎙️",
    "back": "◀️",
    "forward": "▶️",
    "library": "🎵",
    "all": "🎵",
}


def triangle(d, x, y, w, h):
    d.polygon([(x, y), (x + w, y + h / 2), (x, y + h)], fill=W)


def bar(d, x, y, w, h):
    d.rounded_rectangle((x, y, x + w, y + h), radius=w / 2.5, fill=W)


def arrowhead(d, tip, direction, size=70):
    x, y = tip
    if direction == "right":
        pts = [(x, y), (x - size, y - size * 0.75), (x - size, y + size * 0.75)]
    elif direction == "left":
        pts = [(x, y), (x + size, y - size * 0.75), (x + size, y + size * 0.75)]
    d.polygon(pts, fill=W)


def draw_play(d):
    triangle(d, 150, 96, 250, 320)


def draw_pause(d):
    bar(d, 130, 100, 84, 312)
    bar(d, 298, 100, 84, 312)


def draw_next(d):
    triangle(d, 110, 116, 220, 280)
    bar(d, 340, 116, 56, 280)


def draw_previous(d):
    d.polygon([(402, 116), (182, 256), (402, 396)], fill=W)
    bar(d, 116, 116, 56, 280)


def draw_shuffle(d):
    w = 40
    d.line([(70, 150), (170, 150), (330, 362), (400, 362)], fill=W, width=w, joint="curve")
    d.line([(70, 362), (170, 362), (330, 150), (400, 150)], fill=W, width=w, joint="curve")
    arrowhead(d, (460, 150), "right")
    arrowhead(d, (460, 362), "right")


def draw_repeat(d, one=False):
    w = 40
    d.rounded_rectangle((80, 140, 432, 380), radius=90, outline=W, width=w)
    # gap in the top edge for the arrow
    d.rectangle((250, 110, 330, 170), fill=(0, 0, 0, 0))
    arrowhead(d, (330, 160), "right", 64)
    if one:
        d.rectangle((236, 200, 276, 320), fill=W)
        d.polygon([(236, 200), (276, 200), (276, 236), (206, 250), (206, 222)], fill=W)


def draw_more(d):
    for x in (120, 256, 392):
        d.ellipse((x - 42, 214, x + 42, 298), fill=W)


def draw_search(d):
    d.ellipse((80, 80, 340, 340), outline=W, width=44)
    d.line([(310, 310), (430, 430)], fill=W, width=56)
    d.ellipse((402, 402, 458, 458), fill=W)


def draw_queue(d):
    for y in (120, 220, 320):
        d.rounded_rectangle((70, y, 300, y + 44), radius=22, fill=W)
    triangle(d, 350, 230, 120, 160)


def draw_artist(d):
    d.ellipse((176, 70, 336, 230), fill=W)
    d.pieslice((96, 260, 416, 580), 180, 360, fill=W)


def draw_back(d):
    d.line([(320, 100), (170, 256), (320, 412)], fill=W, width=56, joint="curve")


def draw_forward(d):
    d.line([(192, 100), (342, 256), (192, 412)], fill=W, width=56, joint="curve")


def draw_library(d):
    bar(d, 100, 90, 60, 330)
    bar(d, 210, 90, 60, 330)
    d.polygon([(320, 110), (378, 94), (452, 400), (394, 416)], fill=W)


DRAW = {
    "shuffle": draw_shuffle,
    "previous": draw_previous,
    "play": draw_play,
    "pause": draw_pause,
    "next": draw_next,
    "repeat": draw_repeat,
    "repeat_one": lambda d: draw_repeat(d, one=True),
    "more": draw_more,
    "search": draw_search,
    "queue": draw_queue,
    "artist": draw_artist,
    "back": draw_back,
    "forward": draw_forward,
    "library": draw_library,
}


def png(name):
    image = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    DRAW[name](ImageDraw.Draw(image))
    out = BytesIO()
    image.resize((128, 128), Image.LANCZOS).save(out, "PNG")
    return out.getvalue()


def icon(name):
    """Emoji for a button: the uploaded white icon or the Unicode fallback."""
    return EMOJI.get(name) or FALLBACK[name]


async def sync(client):
    """Reuse uploaded icons, upload missing ones, drop older versions of ours."""
    try:
        existing = {e.name: e for e in await client.fetch_application_emojis()}
        for name in DRAW:
            key = f"{PREFIX}{VERSION}_{name}"
            emoji = existing.get(key)
            if emoji is None:
                emoji = await client.create_application_emoji(name=key, image=png(name))
            EMOJI[name] = emoji
        for key, emoji in existing.items():
            ours = re.fullmatch(PREFIX + r"(\d+)_[a-z_]+", key)
            if ours and ours[1] != VERSION:
                await emoji.delete()
    except (discord.HTTPException, ValueError) as exc:
        logging.getLogger(__name__).warning(
            "Иконки плеера недоступны (%s). Использую обычные эмодзи.",
            type(exc).__name__,
        )
