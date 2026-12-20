"""Discord Activity. Serve only the player and its authenticated controls."""

import asyncio
import logging
import secrets
import time
from collections import deque
from pathlib import Path

import aiohttp
from aiohttp import web

from deck import fetch_art
from music import LIKES, SEARCHING, Problem
from transfer import spotify_ref

ROOT = Path(__file__).with_name("activity")
API = "https://discord.com/api/v10"
ASSETS = ("index.html", "player.css", "player.js", "sdk.js", "icons.svg")
log = logging.getLogger(__name__)


def summary(track):
    return {"title": track.title, "artist": track.artist, "seconds": track.seconds}


@web.middleware
async def errors(request, handler):
    try:
        response = await handler(request)
    except Problem as exc:
        response = web.json_response({"error": str(exc)}, status=409)
    except (TimeoutError, aiohttp.ClientError):
        response = web.json_response(
            {"error": "Сервис не ответил. Попробуй ещё раз."}, status=502
        )
    except web.HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — не раскрываем токены через ошибки API
        log.warning("Activity · %s", type(exc).__name__)
        response = web.json_response(
            {"error": "Не удалось выполнить действие."}, status=500
        )
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


class Activity:
    def __init__(self, bot, guild_id, secret, enqueue_link):
        self.bot = bot
        self.guild_id = guild_id
        self.secret = secret
        self.enqueue_link = enqueue_link
        self.sessions = {}
        self.attempts = deque()
        self.image_lock = asyncio.Lock()
        self.cached = None
        self.runner = None
        self.app = web.Application(client_max_size=4096, middlewares=[errors])
        self.app.router.add_get("/", self.asset)
        for file in ASSETS:
            self.app.router.add_get("/" + file, self.asset)
        self.app.router.add_get("/player.jpg", self.skin)
        self.app.router.add_get("/config", self.config)
        self.app.router.add_post("/api/{action}", self.api)

    async def start(self):
        for name in ASSETS:
            if not (ROOT / name).is_file():
                raise OSError("Не хватает файлов Activity")
        self.runner = web.AppRunner(self.app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", 8790).start()

    async def close(self):
        if self.runner:
            await self.runner.cleanup()
        self.sessions.clear()

    async def asset(self, request):
        name = request.path.strip("/") or "index.html"
        if name not in ASSETS:
            raise web.HTTPNotFound()
        return web.FileResponse(ROOT / name)

    async def skin(self, request):
        return web.FileResponse(ROOT.parent / "art" / "player.jpg")

    async def config(self, request):
        return web.json_response(
            {"client": str(self.bot.application_id), "guild": str(self.guild_id)}
        )

    def membership(self, uid, channel, *, launching=False):
        if not self.bot.is_ready():
            raise Problem("Бот переподключается к Discord.")
        guild = self.bot.get_guild(self.guild_id)
        member = guild.get_member(uid) if guild else None
        voice = member.voice.channel if member and member.voice else None
        if not voice:
            raise Problem("Зайди в голосовой канал с ботом.")
        p = self.bot.player(guild)
        from_feed = (
            launching
            and p.voice
            and p.text
            and str(getattr(p.text, "id", "")) == channel
            and p.queue.current
        )
        if str(voice.id) != channel and not from_feed:
            raise Problem(
                "Подключись к голосовому каналу и открой /activity в его чате."
            )
        p.check(voice)
        return p, voice, member

    async def login(self, data):
        now = time.monotonic()
        while self.attempts and self.attempts[0] < now - 60:
            self.attempts.popleft()
        if len(self.attempts) >= 40:
            raise Problem("Слишком много попыток. Подожди минуту.")
        code = data.get("code")
        channel = data.get("channel")
        if (
            not isinstance(code, str)
            or not 1 <= len(code) <= 512
            or not isinstance(channel, str)
            or not channel.isdecimal()
            or data.get("guild") != str(self.guild_id)
        ):
            raise Problem("Открой плеер на сервере бота.")
        self.attempts.append(now)
        async with self.bot.session.post(
            "https://discord.com/api/oauth2/token",
            data={
                "client_id": str(self.bot.application_id),
                "client_secret": self.secret,
                "grant_type": "authorization_code",
                "code": code,
            },
            allow_redirects=False,
        ) as r:
            if r.status != 200:
                raise Problem(
                    "Discord отклонил вход. Проверь Client Secret в Activity.command."
                )
            auth = await r.json()
        token = auth["access_token"]
        async with self.bot.session.get(
            API + "/users/@me",
            headers={"Authorization": "Bearer " + token},
            allow_redirects=False,
        ) as r:
            if r.status != 200:
                raise Problem("Не удалось подтвердить профиль Discord.")
            uid = int((await r.json())["id"])
        _, voice, _ = self.membership(uid, channel, launching=True)
        channel = str(voice.id)
        self.sessions = {
            key: value for key, value in self.sessions.items() if value[2] > now
        }
        session = secrets.token_urlsafe(32)
        self.sessions[session] = (
            uid,
            channel,
            now + min(int(auth.get("expires_in", 3600)), 7200),
            asyncio.Lock(),
        )
        return web.json_response({"session": session, "access_token": token})

    def state(self, p, uid):
        q = p.queue
        t = q.current
        waiting = bool(t and (t.source == SEARCHING or p.opening or not p.audio))
        liked = bool(
            t
            and not waiting
            and any(
                (x.source, x.key) == (t.source, t.key)
                for x in self.bot.lib.tracks(uid, LIKES)
            )
        )
        return web.json_response(
            {
                "seq": p.generation,
                "hasPrevious": bool(p.history),
                "track": summary(t) if t else None,
                "queue": [summary(x) for x in q.pending],
                "repeat": q.repeat,
                "paused": bool(p.voice and p.voice.is_paused()),
                "waiting": waiting,
                "liked": liked,
                "hasArt": bool(t and (p.cover_file or t.cover)),
                "position": p.audio.offset + p.audio.frames / 50 if p.audio else 0,
            }
        )

    async def image(self, p):
        if p.cover_file:
            name, raw = p.cover_file
            return web.Response(
                body=raw,
                content_type="image/jpeg" if name.endswith(".jpg") else "image/png",
            )
        url = p.queue.current.cover
        if p.deck and p.deck.last_url == url and p.deck.photo:
            raw, mime = p.deck.photo
            return web.Response(body=raw, content_type=mime)
        async with self.image_lock:
            if not self.cached or self.cached[0] != url:
                art = await fetch_art(self.bot.session, url)
                if not art:
                    raise web.HTTPNotFound()
                self.cached = (url, *art)
            return web.Response(body=self.cached[1], content_type=self.cached[2])

    async def api(self, request):
        if request.content_type != "application/json":
            raise web.HTTPBadRequest()
        try:
            data = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(data, dict):
            raise web.HTTPBadRequest()
        action = request.match_info["action"]
        if action == "login":
            return await self.login(data)
        key = data.get("session")
        session = self.sessions.get(key) if isinstance(key, str) else None
        if not session or session[2] <= time.monotonic():
            return web.json_response({"error": "Войди в плеер заново."}, status=401)
        uid, channel, _, lock = session
        p, voice, member = self.membership(uid, channel)
        if action == "state":
            return self.state(p, uid)
        if action == "library":
            query = data.get("query", "")
            if not isinstance(query, str) or len(query) > 150:
                raise Problem("Сократи запрос.")
            rows = self.bot.shelf.find(self.guild_id, query, limit=50)
            return web.json_response([dict(summary(t), id=t.key) for t in rows])
        if lock.locked():
            raise Problem("Предыдущее действие ещё выполняется.")
        if action in ("add", "spotify"):
            async with lock:
                if action == "spotify":
                    link = data.get("url")
                    ref = spotify_ref(link) if isinstance(link, str) else None
                    if not ref:
                        raise Problem(
                            "Нужна полная ссылка Spotify на трек или плейлист."
                        )
                    await self.enqueue_link(self.bot, p.guild, member, voice, *ref)
                else:
                    song = self.bot.shelf.by_key(self.guild_id, data.get("id"))
                    await p.enqueue(voice, [song], voice)
                return self.state(p, uid)
        if (
            type(data.get("seq")) is not int
            or data["seq"] != p.generation
            or not p.queue.current
        ):
            raise Problem("Трек уже сменился.")
        if action == "art":
            return await self.image(p)
        async with lock:
            if action == "like":
                if p.opening or not p.audio:
                    raise Problem("Дождись начала трека.")
                self.bot.lib.like(uid, p.queue.current)
            elif action in {"skip", "seek", "pause", "shuffle", "repeat", "previous"}:
                args = []
                if action == "seek":
                    position = data.get("seconds")
                    if (
                        type(position) is not int
                        or not 0 <= position < p.queue.current.seconds
                    ):
                        raise Problem("Позиция за пределами трека.")
                    args = [position]
                await p.control(voice, action, *args, expected=data["seq"])
            else:
                raise web.HTTPNotFound()
            return self.state(p, uid)
