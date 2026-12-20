import asyncio
import re
import time
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from music import Problem, Track, cover_url, main_credit
from shared import SHARED
from youtube_music import YOUTUBE

AU = "https://api.audius.co/v1"
SC = "https://api.soundcloud.com"


async def fetch(session, url, **kwargs):
    method = "POST" if "data" in kwargs else "GET"
    async with session.request(method, url, **kwargs) as response:
        if response.status == 429:
            raise Problem("Лимит запросов. Попробуй позже.")
        if response.status in (401, 403):
            raise Problem("Сервис отклонил доступ. Проверь права приложения.")
        response.raise_for_status()
        return await response.json(content_type=None)


def media(url, hosts):
    p = urlsplit(url or "")
    if p.scheme == "https" and any(
        p.hostname == h or (p.hostname or "").endswith("." + h) for h in hosts
    ):
        return url
    raise Problem("Нет доступного аудиопотока.")


@dataclass(frozen=True)
class Mix:
    key: str
    name: str
    author: str
    count: int


class Catalog:
    def __init__(self, http, config, shelf=None, *, youtube=None):
        self.shelf = shelf
        self.http = http
        self.config = config
        self.youtube = youtube
        self.providers = {YOUTUBE: youtube.search} if youtube else {}
        self.providers["Audius"] = self.audius
        self.folder = Path(config.get("MUSIC_DIR") or "music").resolve()
        if self.folder.is_dir():
            self.providers["Файлы"] = self.local
        self.lock = asyncio.Lock()
        self.expiry = 0
        if config.get("VK_AUDIO_TOKEN"):
            self.providers["VK"] = self.vk
        if (
            config.get("SC_LICENSED") == "yes"
            and config.get("SC_CLIENT_ID")
            and config.get("SC_CLIENT_SECRET")
        ):
            self.providers["SoundCloud"] = self.soundcloud

    async def search(self, q, source="all", *, guild_id=None):
        q = q.strip()
        if not 1 <= len(q) <= 250:
            raise Problem("Запрос должен содержать от 1 до 250 символов.")
        if "://" in q or q.startswith("spotify:"):
            if "open.spotify.com/" in q or q.startswith("spotify:"):
                raise Problem(
                    "Вставь полную ссылку open.spotify.com/playlist/… в /play. Для поиска трека введи исполнителя и название."
                )
            if re.fullmatch(
                r"https://(?:www[.])?soundcloud[.]com/[^/?#]+/[^/?#]+(?:[?].*)?", q
            ):
                source = "SoundCloud"
            elif re.fullmatch(r"https://audius[.]co/[^/?#]+/[^/?#]+(?:[?].*)?", q):
                source = "Audius"
            elif re.fullmatch(
                r"https://vk[.](com|ru)/audio-?[0-9]+_[0-9]+(?:[?].*)?", q
            ):
                source = "VK"
            else:
                raise Problem(
                    "Пришли название или полную ссылку на трек подключённого каталога."
                )
            q = q.split("?")[0]
        if self.shelf and guild_id and source in ("all", SHARED):
            matches = self.shelf.find(guild_id, q)
            if matches or source == SHARED:
                return matches
        if source != "all" and source not in self.providers:
            raise Problem(
                f"{source} не подключён. Доступно: " + ", ".join(self.providers)
            )
        names = list(self.providers) if source == "all" else [source]
        replies = await asyncio.gather(
            *(self.providers[n](q) for n in names), return_exceptions=True
        )
        valid = [r for r in replies if isinstance(r, list)]
        tracks = [t for batch in zip_longest(*valid) for t in batch if t]
        if not tracks:
            for name, r in zip(names, replies):
                if isinstance(r, Problem):
                    raise Problem(f"{name} · {r}")
                if isinstance(r, Exception):
                    raise Problem(f"{name} не отвечает или изменил формат данных.")
        return tracks[:10]

    async def audius(self, q):
        if q.startswith("https://"):
            result = await self.http(AU + "/resolve", params={"url": q})
            rows = [result["data"]]
        else:
            rows = (
                await self.http(AU + "/tracks/search", params={"query": q, "limit": 10})
            )["data"]
        return self.audius_tracks(rows)

    async def collection_data(self, path, **params):
        try:
            data = (await self.http(AU + path, params=params))["data"]
            return data if isinstance(data, list) else [data]
        except (
            aiohttp.ClientError,
            TimeoutError,
            KeyError,
            ValueError,
            TypeError,
        ) as exc:
            raise Problem(
                "Audius не смог открыть подборку. Повтори чуть позже."
            ) from exc

    async def chart(self):
        rows = await self.collection_data("/tracks/trending", time="week", limit=25)
        return self.audius_tracks(rows)

    @staticmethod
    def audius_tracks(rows):
        return [
            Track(
                "Audius",
                str(t["id"]),
                t["title"],
                t["user"]["name"],
                int(t["duration"]),
                "https://audius.co" + t["permalink"],
                cover_url(
                    *(
                        (t.get("artwork") or {}).get(size)
                        for size in ("480x480", "1000x1000", "150x150")
                    )
                )
                if isinstance(t.get("artwork"), dict)
                else "",
            )
            for t in rows
            if isinstance(t, dict)
            and t.get("id")
            and t.get("title")
            and (t.get("user") or {}).get("name")
            and t.get("duration")
            and t.get("is_available", True)
            and not t.get("is_stream_gated")
            and not t.get("is_delete")
            and t.get("permalink")
        ]

    async def sc(self, path, **params):
        async with self.lock:
            if time.monotonic() >= self.expiry:
                data = await self.http(
                    "https://secure.soundcloud.com/oauth/token",
                    data={"grant_type": "client_credentials"},
                    headers={
                        "Authorization": aiohttp.encode_basic_auth(
                            self.config["SC_CLIENT_ID"], self.config["SC_CLIENT_SECRET"]
                        )
                    },
                )
                self.token = data["access_token"]
                self.expiry = time.monotonic() + int(data["expires_in"]) - 90
        return await self.http(
            SC + path,
            params=params,
            headers={
                "Authorization": "OAuth " + self.token,
                "Accept": "application/json",
            },
        )

    async def soundcloud(self, q):
        if q.startswith("https://"):
            rows = [await self.sc("/resolve", url=q)]
        else:
            data = await self.sc(
                "/tracks", q=q, access="playable", limit=10, linked_partitioning="true"
            )
            rows = data["collection"] if isinstance(data, dict) else data
        return [
            Track(
                "SoundCloud",
                t.get("urn") or str(t["id"]),
                t["title"],
                t["user"]["username"],
                int(t["duration"]) // 1000,
                t["permalink_url"],
                cover_url(t.get("artwork_url")),
            )
            for t in rows
            if t.get("access") == "playable" and t.get("streamable", True)
        ]

    async def stream(self, t, *, guild_id=None):
        if t.source == SHARED and self.shelf:
            return self.shelf.resolve(guild_id, t.key)
        if t.source not in self.providers:
            raise Problem("Источник отключён.")
        if t.source == YOUTUBE and self.youtube:
            return await self.youtube.stream(t.key, guild_id=guild_id)
        if t.source == "Файлы":
            path = (self.folder / t.key).resolve()
            if path.parent == self.folder and path.is_file():
                return str(path)
            raise Problem("Файл удалён.")
        if t.source == "Audius" and re.fullmatch("[a-zA-Z0-9_-]+", t.key):
            return f"{AU}/tracks/{t.key}/stream"
        if t.source == "SoundCloud" and re.fullmatch(
            r"(soundcloud:tracks:)?[0-9]+", t.key
        ):
            data = await self.sc("/tracks/" + t.key + "/streams")
            return media(
                data.get("hls_aac_160_url") or data.get("hls_aac_96_url"),
                ["soundcloud.cloud", "sndcdn.com", "soundcloud.com"],
            )
        if t.source == "VK":
            rows = await self.vk_request("getById", audios=t.key)
            if rows:
                return media(
                    rows[0].get("url"),
                    [
                        "userapi.com",
                        "vkuseraudio.net",
                        "vkuseraudio.com",
                        "vk-cdn.net",
                        "vk.com",
                        "vk.ru",
                        "vkuservideo.net",
                        "vkuser.net",
                    ],
                )
        raise Problem("Источник недоступен.")

    async def vk_request(self, method, **params):
        data = await self.http(
            "https://api.vk.com/method/audio." + method,
            data=dict(
                params,
                access_token=self.config["VK_AUDIO_TOKEN"],
                v=self.config.get("VK_VERSION", "5.199"),
            ),
        )
        if "error" in data:
            raise Problem(
                f"Нет доступа к аудио или ошибка API (код {data['error']['error_code']})."
            )
        result = data["response"]
        return result if isinstance(result, list) else result["items"]

    async def vk(self, q):
        if q.startswith("https://"):
            rows = await self.vk_request("getById", audios=q.split("/audio")[-1])
        else:
            rows = await self.vk_request("search", q=q, count=10)
        out = []
        for t in rows:
            key = f"{int(t['owner_id'])}_{int(t['id'])}"
            if t.get("url"):
                out.append(
                    Track(
                        "VK",
                        key,
                        t["title"],
                        t["artist"],
                        int(t["duration"]),
                        "https://vk.com/audio" + key,
                        cover_url(
                            (t.get("album") or {}).get("thumb", {}).get("photo_300")
                        )
                        if isinstance(t.get("album"), dict)
                        and isinstance(t["album"].get("thumb"), dict)
                        else "",
                    )
                )
        return out

    async def local(self, q):
        def scan():
            result = []
            for path in self.folder.iterdir():
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or path.suffix.lower()
                    not in (".mp3", ".wav", ".flac", ".ogg", ".m4a", ".opus")
                ):
                    continue
                if all(word in path.stem.casefold() for word in q.casefold().split()):
                    artist, _, title = path.stem.rpartition(" — ")
                    result.append(Track("Файлы", path.name, title, artist, 0))
                    if len(result) == 10:
                        break
            return result

        return await asyncio.to_thread(scan)

    async def mixes(self, query=""):
        q = query.strip()
        if len(q) > 250:
            raise Problem("Сократи запрос до 250 символов.")
        if not q:
            rows = await self.collection_data(
                "/playlists/trending", time="week", limit=10
            )
        elif "://" in q:
            if not re.fullmatch(
                r"https://audius[.]co/[^/?#]+/(?:playlist|album)/[^/?#]+(?:[?#].*)?", q
            ):
                raise Problem("Пришли полную ссылку на плейлист Audius или название.")
            rows = await self.collection_data("/resolve", url=re.split("[?#]", q)[0])
        else:
            rows = await self.collection_data("/playlists/search", query=q, limit=10)
        return [
            Mix(
                str(row["id"]),
                row["playlist_name"],
                (row.get("user") or {}).get("name") or "Audius",
                int(row["track_count"]),
            )
            for row in rows
            if isinstance(row, dict)
            and row.get("playlist_name")
            and row.get("track_count")
            and re.fullmatch("[a-zA-Z0-9_-]+", str(row.get("id") or ""))
            and not any(
                row.get(field)
                for field in (
                    "is_private",
                    "is_delete",
                    "is_stream_gated",
                    "is_unlisted",
                )
            )
        ][:10]

    async def mix_tracks(self, mix):
        rows = await self.collection_data(
            "/playlists/" + mix.key + "/tracks", limit=500
        )
        tracks = self.audius_tracks(rows[:500])
        if not tracks:
            raise Problem("В этом плейлисте нет доступных треков. Выбери другой.")
        return tracks

    async def lookup(self, artist, title, *, include_youtube=True, guild_id=None):
        """Сопоставление для очереди. Результат номер один может быть кавером."""

        def canonical(s):
            return re.sub(r"[\W_]+", "", s.casefold().replace("ё", "е"))

        artist, title = main_credit(artist), main_credit(title)
        target = canonical(title)
        by = canonical(artist)
        if not by or not target or "://" in artist + title:
            return None
        query = f"{artist} {title}"[:250]

        async def find(source, videos=False):
            try:
                options = (
                    await self.youtube.search(query, videos=True)
                    if videos
                    else await self.search(query, source)
                )
            except Problem:
                return None
            return next(
                (
                    track
                    for track in options
                    if canonical(main_credit(track.artist)) == by
                    and canonical(main_credit(track.title)) in (target, by + target)
                ),
                None,
            )

        if "Файлы" in self.providers:
            local = await find("Файлы")
            if local:
                return local
        if self.youtube and include_youtube and not self.youtube.limited(guild_id):
            found = await find(YOUTUBE)
            if found:
                return found
            found = await find(YOUTUBE, True)
            if found:
                return found
        sources = [k for k in self.providers if k not in ("Файлы", YOUTUBE)]
        others = await asyncio.gather(*(find(k) for k in sources))
        return next((t for t in others if t), None)
