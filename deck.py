"""Feed player. Use an unmodified case photograph and render the live LCD on macOS."""

import asyncio
import base64
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from music import SEARCHING, cover_url

ROOT = Path(__file__).resolve().parent
RENDERER = ROOT / ".venv" / "deck-render"
SKIN = ROOT / "art" / "player.jpg"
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


class Deck:
    def __init__(self, session, renderer=RENDERER):
        self.session = session
        self.renderer = renderer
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
        if not self.renderer.is_file() or not SKIN.is_file():
            raise OSError("Renderer missing")
        waiting = t.source == SEARCHING or bool(p.opening)
        if t.cover != self.last_url:
            self.close()
            self.last_url = t.cover
            if t.cover and not p.cover_file:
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
        fields = {
            "title": t.title,
            "artist": t.artist or t.source,
            "status": status,
            "time": clock(elapsed),
            "duration": clock(t.seconds) if t.seconds else "–:––",
            "fraction": elapsed / t.seconds if t.seconds else 0,
            "cover": base64.b64encode(image).decode() if image else None,
        }
        proc = await asyncio.create_subprocess_exec(
            str(self.renderer),
            str(SKIN),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            output, _ = await asyncio.wait_for(
                proc.communicate(json.dumps(fields).encode()), timeout=4
            )
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
        if proc.returncode or not output.startswith(b"\x89PNG\r\n\x1a\n"):
            raise OSError("Could not render player")
        filename = "player-" + hashlib.sha256(output).hexdigest()[:16] + ".png"
        self.last = stamp
        self.frame = (
            filename,
            output,
            f"{t.label} · {fields['time']} / {fields['duration']} {status}".strip()[
                :900
            ],
        )
        return self.frame
