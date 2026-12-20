"""Публичные ссылки, OAuth и подбор треков в доступных каталогах."""

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlencode

import aiohttp
from aiohttp import web
from dotenv import load_dotenv, set_key

from music import SEARCHING, Problem, Track, main_credit

REDIRECT = "http://127.0.0.1:8754/callback"


def extract(rows):
    result = []
    for row in rows:
        t = row.get("item") or row.get("track")
        if t and t.get("type") == "track" and t.get("artists") and t.get("name"):
            result.append([t["artists"][0]["name"], t["name"]])
    return result


def norm(s):
    return re.sub(r"[^\w]+", "", s.casefold())


async def match(catalog, rows):
    if (
        not isinstance(rows, list)
        or not 1 <= len(rows) <= 25
        or any(
            not isinstance(r, list)
            or len(r) != 2
            or not all(isinstance(x, str) and norm(x) and len(x) <= 120 for x in r)
            for r in rows
        )
    ):
        raise Problem("Нужен JSON от transfer.py с 1–25 треками.")
    found, missed = [], []
    for artist, title in rows:
        try:
            options = await catalog.search(artist + " " + title)
        except Problem:
            options = []
        pick = next(
            (
                t
                for t in options
                if norm(t.artist) == norm(artist) and norm(t.title) == norm(title)
            ),
            None,
        )
        if pick:
            found.append(pick)
        else:
            missed.append(artist + " — " + title)
        if len(rows) > 1:
            await asyncio.sleep(0.35)
    return found, missed


def login_url(client, redirect, state, verifier):
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    params = {
        "client_id": client,
        "response_type": "code",
        "redirect_uri": redirect,
        "scope": "playlist-read-private user-read-private",
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    return "https://accounts.spotify.com/authorize?" + urlencode(params)


async def exchange(session, client, redirect, code, verifier):
    async with session.post(
        "https://accounts.spotify.com/api/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect,
            "client_id": client,
            "code_verifier": verifier,
        },
    ) as response:
        response.raise_for_status()
        return await response.json()


async def authorize(session, client):
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(32)
    future = asyncio.get_running_loop().create_future()

    async def callback(request):
        if request.query.get("state") != state or future.done():
            raise web.HTTPBadRequest()
        future.set_result(request.query.get("code"))
        return web.Response(text="Вернись в терминал. Это окно можно закрыть.")

    app = web.Application()
    app.router.add_get("/callback", callback)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 8754).start()
        url = login_url(client, REDIRECT, state, verifier)
        print("Открой в браузере", url)
        webbrowser.open(url)
        code = await asyncio.wait_for(future, 180)
    finally:
        await runner.cleanup()
    if not code:
        raise SystemExit("Вход отменён.")
    return await exchange(session, client, REDIRECT, code, verifier)


async def export():
    load_dotenv(Path(__file__).resolve().with_name(".env"))
    client = os.getenv("SPOTIFY_CLIENT_ID")
    if not client:
        raise SystemExit("Укажи SPOTIFY_CLIENT_ID в .env")
    pid = (
        input("Ссылка на свой плейлист Spotify → ")
        .strip()
        .split("?")[0]
        .rstrip("/")
        .split("/")[-1]
    )
    if not re.fullmatch("[a-zA-Z0-9]{22}", pid):
        raise SystemExit("Проверь ссылку на плейлист.")
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=20)
    ) as session:
        token = (await authorize(session, client))["access_token"]

        async def get(path):
            async with session.get(
                "https://api.spotify.com/v1/" + path,
                headers={"Authorization": "Bearer " + token},
            ) as r:
                r.raise_for_status()
                return await r.json()

        playlist = "playlists/" + pid
        if (await get(playlist))["owner"]["id"] != (await get("me"))["id"]:
            raise SystemExit("Выбери плейлист, который ты создал сам.")
        folder = Path("exports") / secrets.token_hex(4)
        folder.mkdir(parents=True)
        offset = 0
        while True:
            data = await get(playlist + f"/items?limit=25&offset={offset}")
            tracks = extract(data["items"])
            if tracks:
                path = folder / f"tracks-{offset + 1:04d}.json"
                path.write_text(
                    json.dumps(tracks, ensure_ascii=False), encoding="utf-8"
                )
                print("Прикрепи к /spotify →", path)
            if not data.get("next") or not data["items"]:
                break
            offset += len(data["items"])


def spotify_ref(value):
    value = value.strip().removeprefix("<").removesuffix(">")
    m = re.fullmatch(
        r"(?:https://open\.spotify\.com/(?:intl-[a-zA-Z-]+/)?(?:embed/)?(playlist|track)/|spotify:(playlist|track):)([a-zA-Z0-9]{22})/?(?:[?#]\S*)?",
        value,
    )
    return (m[3], m[1] or m[2]) if m else None


def playlist_id(value):
    ref = spotify_ref(value)
    return ref[0] if ref and ref[1] == "playlist" else None


def playlist_queue(tracks, rows):
    index = {}
    alternatives = {}

    def basic(artist, title):
        return norm(main_credit(artist)), norm(main_credit(title))

    for track in tracks:
        reduced = basic(track.artist, track.title)
        if all(reduced):
            alternatives[reduced] = track if reduced not in alternatives else None
        index.setdefault((norm(track.artist), norm(track.title)), track)
    entries = []
    for artist, title in rows:
        key = norm(artist), norm(title)
        track = (
            index.get(key) or alternatives.get(basic(artist, title))
            if all(key)
            else None
        )
        entries.append(
            track or Track(SEARCHING, json.dumps([artist, title]), title, artist, 0)
        )
    return entries


def local_matches(tracks, rows):
    found = [t for t in playlist_queue(tracks, rows) if t.source != SEARCHING]
    return found, len(rows) - len(found)


async def read_playlist(get, pid):
    if not re.fullmatch(r"[a-zA-Z0-9]{22}", pid):
        raise Problem("Проверь ссылку на плейлист.")
    path = "playlists/" + pid
    playlist = await get(path + "?fields=owner(id),public")
    if (
        playlist.get("public") is not True
        or playlist["owner"]["id"] != (await get("me"))["id"]
    ):
        raise Problem(
            "Нужен публичный плейлист, который создал ты или владелец общего аккаунта. Для личного входа открой /spotify."
        )
    rows = []
    offset = 0
    while offset < 500:
        data = await get(path + f"/items?limit={min(50, 500 - offset)}&offset={offset}")
        rows.extend(extract(data["items"]))
        if not data.get("next") or not data["items"]:
            return rows
        offset += len(data["items"])
    raise Problem("В очереди помещается 500 треков. Выбери плейлист покороче.")


CONFIG = Path("data/spotify.json")


def save_auth(path, auth):
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        json.dump(auth, tmp)
    Path(tmp.name).replace(path)


async def connect():
    load_dotenv(Path(__file__).resolve().with_name(".env"))
    print("микродяхан · публичные плейлисты Spotify в очереди сервера")
    print("В Spotify Dashboard добавь Redirect URI", REDIRECT)
    client = (
        os.getenv("SPOTIFY_CLIENT_ID")
        or input("Client ID приложения Spotify → ").strip()
    )
    guild = (
        os.getenv("DISCORD_GUILD_ID") or input("Числовой ID сервера Discord → ").strip()
    )
    if not client or not guild.isdecimal():
        raise SystemExit("Проверь Client ID и ID сервера.")
    print(
        f"Spotify запросит чтение профиля и плейлистов, в том числе закрытых. Участники сервера {guild} увидят в меню только твои публичные плейлисты и смогут добавлять их в очередь. Авторизация сохранится в data/spotify.json."
    )
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=20)
    ) as session:
        tokens = await authorize(session, client)
        save_auth(
            CONFIG,
            {"client": client, "guild": int(guild), "refresh": tokens["refresh_token"]},
        )
    print("Готово. В Discord вставь ссылку на свой публичный плейлист в /play query.")
    print(
        "Для ссылок без команды включи Bot → Message Content Intent в Discord Developer Portal."
    )
    channel = input(
        "ID текстового канала для ссылок или Enter, чтобы оставить настройки → "
    ).strip()
    if channel:
        if not channel.isdecimal():
            raise SystemExit(
                "Spotify подключён. Проверь ID канала в DISCORD_MUSIC_CHANNEL_ID."
            )
        set_key(".env", "DISCORD_MUSIC_CHANNEL_ID", channel)
        print("Перезапусти бота «микродяхан» через Start.command.")


class Spotify:
    """Перенос порядка песен. Получаем только метаданные списка владельца."""

    def __init__(self, session, path=CONFIG):
        self.session = session
        self.path = path
        self.lock = asyncio.Lock()
        self.until = 0
        self.mtime = None
        self.accounts = {}

    def personal(self, guild, user):
        key = (int(guild), int(user))
        if key not in self.accounts:
            path = self.path.parent / "spotify-users" / f"{key[0]}-{key[1]}.json"
            self.accounts[key] = Spotify(self.session, path)
        return self.accounts[key]

    async def token(self, auth):
        if self.mtime == self.path.stat().st_mtime_ns and time.monotonic() < self.until:
            return self.access
        async with self.session.post(
            "https://accounts.spotify.com/api/token",
            data={
                "grant_type": "refresh_token",
                "client_id": auth["client"],
                "refresh_token": auth["refresh"],
            },
        ) as r:
            r.raise_for_status()
            data = await r.json()
        if not self.path.is_file() or json.loads(self.path.read_text()) != auth:
            raise Problem("Привязка изменилась. Открой /spotify.")
        if data.get("refresh_token"):
            auth["refresh"] = data["refresh_token"]
            save_auth(self.path, auth)
        self.mtime = self.path.stat().st_mtime_ns
        self.until = time.monotonic() + max(0, int(data.get("expires_in", 3600)) - 90)
        self.access = data["access_token"]
        return self.access

    async def rows(self, guild_id, pid, user_id=None):
        if not re.fullmatch(r"[a-zA-Z0-9]{22}", pid):
            raise Problem("Проверь ссылку на плейлист.")
        if user_id:
            personal = self.personal(guild_id, user_id)
            if personal.path.is_file():
                try:
                    return await personal.request(guild_id, pid)
                except Problem as exc:
                    if not self.path.is_file():
                        raise
                    try:
                        return await self.request(guild_id, pid)
                    except Problem:
                        raise exc from None
        return await self.request(guild_id, pid)

    async def resolve_link(self, guild_id, pid, user_id=None, kind="playlist"):
        if kind not in ("playlist", "track") or not re.fullmatch(
            r"[a-zA-Z0-9]{22}", pid
        ):
            raise Problem("Проверь ссылку Spotify.")
        if kind == "playlist" and (
            self.path.is_file()
            or (user_id and self.personal(guild_id, user_id).path.is_file())
        ):
            try:
                return (
                    "Плейлист Spotify",
                    await self.rows(guild_id, pid, user_id),
                    False,
                )
            except Problem:
                pass
        try:
            async with self.session.get(
                f"https://open.spotify.com/embed/{kind}/{pid}", allow_redirects=False
            ) as response:
                if response.status == 429:
                    raise Problem("Spotify ограничил частоту запросов. Попробуй позже.")
                if response.status != 200:
                    raise Problem(
                        "Spotify не открыл ссылку. Проверь публичную ссылку и доступность в своём регионе."
                    )
                page = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    page.extend(chunk)
                    if len(page) > 2_000_000:
                        raise Problem("Слишком большой ответ Spotify.")
            data = re.search(
                rb"""<script\b[^>]*\bid=["']__NEXT_DATA__["'][^>]*>(.*?)</script>""",
                page,
                re.DOTALL,
            )
            if not data:
                raise ValueError
            entity = json.loads(data[1])["props"]["pageProps"]["state"]["data"][
                "entity"
            ]
            if entity["type"] != kind or entity["id"] != pid:
                raise ValueError
            if kind == "track":
                artist = entity["artists"][0]["name"]
                title = entity["title"]
                if not all(isinstance(v, str) and v.strip() for v in (artist, title)):
                    raise ValueError
                return f"{artist} — {title}", [[artist, title]], False
            tracks = entity["trackList"]
            rows = []
            for item in tracks:
                if not isinstance(item, dict) or item.get("entityType") != "track":
                    continue
                artist = item.get("subtitle")
                title = item.get("title")
                if isinstance(artist, str) and isinstance(title, str):
                    artist = artist.split(",\u00a0")[0].strip()
                    if artist and title.strip():
                        rows.append([artist, title.strip()])
            name = entity.get("title")
            return (
                name if isinstance(name, str) and name.strip() else "Плейлист Spotify",
                rows,
                len(tracks) >= 100,
            )
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise Problem("Не удалось связаться со Spotify. Попробуй позже.") from exc
        except (IndexError, KeyError, ValueError, TypeError, RecursionError) as exc:
            raise Problem(
                "Публичный плеер Spotify не показал список песен. Проверь ссылку."
            ) from exc

    async def playlists(self, guild_id, user_id):
        account = self.personal(guild_id, user_id)
        if not account.path.is_file():
            account = self
        return await account.request(guild_id, None)

    async def request(self, guild_id, pid):
        if not self.path.is_file():
            raise Problem(
                "Подключи аккаунт через /spotify или попроси владельца настроить Spotify.command."
            )
        try:
            async with self.lock:
                auth = json.loads(self.path.read_text())
                if auth["guild"] != guild_id:
                    raise Problem("На этом сервере Spotify не подключён.")
                token = await self.token(auth)

            async def get(path):
                async with self.session.get(
                    "https://api.spotify.com/v1/" + path,
                    headers={"Authorization": "Bearer " + token},
                ) as response:
                    response.raise_for_status()
                    return await response.json()

            if pid is not None:
                return await read_playlist(get, pid)
            owner = (await get("me"))["id"]
            items = []
            offset = 0
            while True:
                data = await get(f"me/playlists?limit=50&offset={offset}")
                for row in data["items"]:
                    if (
                        row
                        and row.get("public") is True
                        and row.get("owner", {}).get("id") == owner
                        and row.get("name")
                    ):
                        items.append((row["name"], row["id"]))
                if not data.get("next") or not data["items"]:
                    break
                offset += len(data["items"])
            return items
        except aiohttp.ClientResponseError as exc:
            if exc.status == 429:
                raise Problem("Лимит запросов Spotify. Попробуй позже.") from exc
            if exc.status == 403 and pid is None:
                raise Problem(
                    "Нет доступа к списку. Владелец общего аккаунта может повторить Spotify.command, а личный аккаунт можно переподключить в /spotify. Проверь User Management и Premium владельца приложения."
                ) from exc
            if exc.status == 404:
                raise Problem(
                    "Плейлист не найден. Нужна ссылка на свой публичный плейлист."
                ) from exc
            self.until = 0
            raise Problem(
                "Spotify отклонил запрос. Проверь User Management и подключи аккаунт заново."
            ) from exc
        except (aiohttp.ClientError, OSError, KeyError, ValueError, TypeError) as exc:
            raise Problem(
                "Не удалось получить список песен Spotify. Проверь сеть и подключение."
            ) from exc


if __name__ == "__main__":
    try:
        asyncio.run(connect() if "--connect" in sys.argv else export())
    except (aiohttp.ClientError, TimeoutError) as e:
        raise SystemExit(
            f"Проверь доступ Spotify и Redirect URI ({getattr(e, 'status', 'тайм-аут')})."
        )
