"""Поиск в YouTube Music и открытие потока для одного голосового канала."""

import asyncio
import os
import re
import sys
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

import requests
from ytmusicapi import YTMusic

from music import Problem, Track, cover_url

YOUTUBE = "YouTube Music"
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


class BoundedSession(requests.Session):
    def request(self, *args, **kwargs):
        kwargs["timeout"] = (4, 7)
        return super().request(*args, **kwargs)


def find_songs(query, videos=False):
    with BoundedSession() as session, YTMusic(requests_session=session) as client:
        rows = client.search(query, filter="videos" if videos else "songs", limit=10)
    tracks = []
    seen = set()
    for row in rows:
        if videos and row.get("videoType") != "MUSIC_VIDEO_TYPE_OMV":
            continue
        key = row.get("videoId")
        artists = row.get("artists")
        title = row.get("title")
        if not (
            key
            and VIDEO_ID.fullmatch(key)
            and key not in seen
            and artists
            and title
            and artists[0].get("name")
        ):
            continue
        if row.get("isAvailable") is False:
            continue
        seconds = row.get("duration_seconds")
        if not isinstance(seconds, int) or seconds <= 0:
            continue
        if videos:
            title = re.sub(
                r"\s*[\[(](?:official (?:music )?(?:video|audio)|official visualizer)[\])]\s*$",
                "",
                title,
                flags=re.IGNORECASE,
            )
        art = [img for img in (row.get("thumbnails") or []) if isinstance(img, dict)]
        art.sort(
            key=lambda img: img["width"] if isinstance(img.get("width"), int) else 0,
            reverse=True,
        )
        seen.add(key)
        tracks.append(
            Track(
                YOUTUBE,
                key,
                title,
                artists[0]["name"],
                seconds,
                "https://music.youtube.com/watch?v=" + key,
                cover_url(*(img.get("url") for img in art)),
            )
        )
    return tracks[:10]


class YouTubeMusic:
    def __init__(
        self, *, account_guild=None, session_file=Path("data/youtube.cookies.txt")
    ):
        self.account_guild = account_guild
        self.session_file = session_file
        self.retry_after = {}
        self.slots = asyncio.Semaphore(3)

    async def search(self, query, *, videos=False):
        async with self.slots:
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(find_songs, query, videos), timeout=12
                )
            except Exception as exc:
                raise Problem("Поиск YouTube Music недоступен.") from exc

    def uses_account(self, guild_id):
        return bool(self.account_guild and guild_id == self.account_guild)

    def limited(self, guild_id):
        return time.monotonic() < self.retry_after.get(self.uses_account(guild_id), 0)

    def account_args(self, guild_id):
        if not self.uses_account(guild_id):
            return []
        path = self.session_file
        if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
            raise Problem(
                "Для общего аккаунта YouTube нужен отдельный файл сессии на компьютере владельца."
            )
        info = path.stat()
        if info.st_mode & 0o077 or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise Problem(
                "Сессия YouTube должна принадлежать владельцу процесса с правами 600."
            )
        return ["--cookies", str(path)]

    async def stream(self, key, *, guild_id=None):
        if not VIDEO_ID.fullmatch(key):
            raise Problem("Некорректный трек YouTube Music.")
        if self.limited(guild_id):
            raise Problem("Доступ к потоку YouTube Music временно ограничен.")
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "yt_dlp",
            "--ignore-config",
            "--no-playlist",
            *self.account_args(guild_id),
            "--no-cache-dir",
            "--no-js-runtimes",
            "--no-progress",
            "--socket-timeout",
            "8",
            "--retries",
            "0",
            "--extractor-retries",
            "0",
            "--format",
            "bestaudio[protocol=https]/best[protocol=https]",
            "--get-url",
            "https://music.youtube.com/watch?v=" + key,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=20)
        except TimeoutError as exc:
            raise Problem("YouTube Music не ответил вовремя.") from exc
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        if proc.returncode:
            if (
                b"sign in to confirm" in stderr.lower()
                or b"http error 429" in stderr.lower()
            ):
                self.retry_after[self.uses_account(guild_id)] = time.monotonic() + 300
                raise Problem(
                    "YouTube запросил вход или ограничил запросы. На 5 минут переключаюсь на другие источники."
                )
            raise Problem("YouTube Music не отдал открытый аудиопоток для этой записи.")
        url = stdout.decode("utf-8", "replace").strip()
        address = urlsplit(url)
        if (
            address.scheme != "https"
            or not (address.hostname or "").endswith(".googlevideo.com")
            or address.username is not None
            or address.port not in (443, None)
            or any(c.isspace() for c in url)
        ):
            raise Problem("YouTube Music вернул неподходящий адрес потока.")
        return url
