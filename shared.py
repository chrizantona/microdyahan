"""Общая библиотека. Файлы и индекс хранятся отдельно от личных плейлистов."""

import asyncio
import hashlib
import json
import re
import sqlite3
import subprocess
import tempfile
import unicodedata
from pathlib import Path

from music import Problem, Track

SHARED = "Библиотека"
MAX_BYTES = 20 * 1024 * 1024
FORMATS = "mp3,mov,flac,wav,ogg,aac"


def norm(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return " ".join(re.findall(r"[^\W_]+", text))


def clean(text):
    return " ".join(
        "".join(ch for ch in (text or "") if ch.isprintable() or ch.isspace()).split()
    )[:160]


def inspect_file(path, info):
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                FORMATS,
                "-show_entries",
                "stream=codec_type,duration:stream_disposition=attached_pic:stream_tags=artist,title:format=duration:format_tags=artist,title",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            check=True,
            timeout=15,
        )
        parsed = json.loads(result.stdout)
        streams = parsed["streams"]
        if any(
            s.get("codec_type") == "video"
            and not s.get("disposition", {}).get("attached_pic")
            for s in streams
        ):
            raise Problem("Отправь аудиофайл без видео.")
        stream = next(s for s in streams if s.get("codec_type") == "audio")
        fmt = parsed.get("format", {})
        duration = float(fmt.get("duration") or stream.get("duration") or 0)
        if not 0 < duration < 86400:
            raise ValueError
    except FileNotFoundError as e:
        raise Problem("На компьютере бота нужен ffprobe из комплекта FFmpeg.") from e
    except (subprocess.SubprocessError, ValueError, KeyError, StopIteration) as e:
        raise Problem(
            "Не удалось прочитать музыку. Пришли MP3, M4A, FLAC, WAV, AAC, OGG или Opus."
        ) from e
    tags = {
        k.casefold(): v for obj in (stream, fmt) for k, v in obj.get("tags", {}).items()
    }
    filename = Path(info.get("file_name") or "").stem
    parts = re.split(r"\s+[-–—]\s+", filename, maxsplit=1)
    artist = (
        clean(info.get("performer"))
        or clean(tags.get("artist"))
        or (clean(parts[0]) if len(parts) == 2 else "")
    )
    title = (
        clean(info.get("title"))
        or clean(tags.get("title"))
        or clean(parts[-1])
        or "Без названия"
    )
    return title, artist, max(1, round(duration))


class Shelf:
    def __init__(self, folder):
        self.folder = Path(folder).resolve()
        self.folder.mkdir(mode=0o700, exist_ok=True, parents=True)
        self.db = sqlite3.connect(self.folder / "index.sqlite3")
        self.db.execute("""CREATE TABLE IF NOT EXISTS songs(
          guild INTEGER, ident TEXT PRIMARY KEY, title TEXT, artist TEXT,
          seconds INTEGER, words TEXT)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS by_server ON songs(guild)")
        self.lock = asyncio.Lock()

    def close(self):
        self.db.close()

    async def store(self, guild, info, data):
        if not data or len(data) > MAX_BYTES:
            raise Problem("Нужен непустой аудиофайл до 20 МБ.")
        async with self.lock:
            key = f"{int(guild)}-{hashlib.sha256(data).hexdigest()}"
            path = self.folder / key
            row = self.db.execute(
                "SELECT title,artist,seconds FROM songs WHERE ident=?", (key,)
            ).fetchone()
            if row and path.is_file():
                return Track(SHARED, key, *row), False

            def write():
                with tempfile.NamedTemporaryFile(dir=self.folder, delete=False) as tmp:
                    try:
                        tmp.write(data)
                    except OSError:
                        Path(tmp.name).unlink(missing_ok=True)
                        raise
                try:
                    metadata = inspect_file(tmp.name, info)
                    Path(tmp.name).replace(path)
                    return metadata
                finally:
                    Path(tmp.name).unlink(missing_ok=True)

            title, artist, seconds = await asyncio.to_thread(write)
            with self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO songs VALUES (?,?,?,?,?,?)",
                    (guild, key, title, artist, seconds, norm(artist + " " + title)),
                )
            return Track(SHARED, key, title, artist, seconds), True

    def find(self, guild, query, limit=10, offset=0):
        words = norm(query).split()
        if query.strip() and not words:
            return []
        if len(words) > 60:
            raise Problem("Сократи поисковую фразу.")
        filters = " AND instr(words,?)>0" * len(words)
        rows = self.db.execute(
            "SELECT ident,title,artist,seconds FROM songs WHERE guild=?"
            + filters
            + " ORDER BY rowid DESC LIMIT ? OFFSET ?",
            (guild, *words, limit, offset),
        )
        return [Track(SHARED, *row) for row in rows]

    def by_key(self, guild, key):
        row = (
            self.db.execute(
                "SELECT ident,title,artist,seconds FROM songs WHERE guild=? AND ident=?",
                (guild, key),
            ).fetchone()
            if isinstance(key, str)
            else None
        )
        if not row:
            raise Problem("Записи нет в библиотеке сервера.")
        return Track(SHARED, *row)

    def resolve(self, guild, key):
        row = self.db.execute(
            "SELECT 1 FROM songs WHERE guild=? AND ident=?", (guild, key)
        ).fetchone()
        if not row:
            raise Problem("Эту запись можно слушать только на исходном сервере.")
        path = self.folder / key
        if path.is_symlink() or path.parent != self.folder or not path.is_file():
            raise Problem("Файл больше не доступен.")
        return str(path)
