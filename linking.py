"""Личный вход Spotify для /spotify. Код подтверждения действует только внутри исходной привязки."""

import asyncio
import secrets
import time
from urllib.parse import urlsplit

from aiohttp import ClientError, web

from music import Problem
from transfer import exchange, login_url, save_auth


class Links:
    def __init__(self, service, client, redirect):
        self.service = service
        self.client = client
        self.redirect = redirect
        self.logins = {}
        self.runner = None

    @property
    def configured(self):
        try:
            u = urlsplit(self.redirect)
            return bool(
                self.client
                and u.scheme == "https"
                and u.hostname
                and not u.username
                and not u.password
                and u.path == "/spotify/callback"
                and not u.query
                and not u.fragment
            )
        except ValueError:
            return False

    async def start(self):
        if not self.redirect:
            return
        if not self.configured:
            raise Problem(
                "Проверь SPOTIFY_CLIENT_ID и HTTPS-адрес SPOTIFY_REDIRECT_URI с путём /spotify/callback."
            )
        app = web.Application()
        app.router.add_get("/spotify/callback", self.handle, allow_head=False)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 8755).start()
        except OSError as exc:
            await runner.cleanup()
            raise Problem("Порт 8755 для Spotify недоступен.") from exc
        self.runner = runner

    async def stop(self):
        self.logins.clear()
        if self.runner:
            await self.runner.cleanup()
            self.runner = None

    async def handle(self, request):
        try:
            pin = await self.callback(
                request.query.get("state"), request.query.get("code")
            )
            msg = f"Код подтверждения    {pin}\n\nВернись в Discord и нажми «Ввести код» в меню /spotify. Никому не отправляй код. Если вход начал не ты, закрой страницу."
            status = 200
        except Problem as exc:
            msg = str(exc)
            status = 400
        except (ClientError, TimeoutError, KeyError, ValueError, TypeError):
            msg = "Не удалось проверить аккаунт Spotify. Повтори вход через /spotify."
            status = 502
        return web.Response(
            text="микродяхан · Spotify\n\n" + msg,
            status=status,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    def expire(self, key, until):
        if self.logins.get(key, {}).get("until") == until:
            del self.logins[key]

    def begin(self, guild, user):
        if not self.configured:
            raise Problem(
                "Личный вход не настроен. Владелец может настроить Spotify по инструкции в README."
            )
        now = time.monotonic()
        self.logins = {k: v for k, v in self.logins.items() if v["until"] > now}
        key = (guild, user)
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        self.logins[key] = {"state": state, "verifier": verifier, "until": now + 300}
        asyncio.get_running_loop().call_later(300, self.expire, key, now + 300)
        return login_url(self.client, self.redirect, state, verifier)

    async def callback(self, state, code):
        if not state or not code:
            raise Problem("Вход отменён. Вернись в Discord.")
        pair = next(
            ((k, v) for k, v in self.logins.items() if v.get("state") == state), None
        )
        if not pair or pair[1]["until"] <= time.monotonic():
            raise Problem("Ссылка истекла. Открой /spotify заново.")
        key, pending = pair
        del pending["state"]
        tokens = await exchange(
            self.service.session,
            self.client,
            self.redirect,
            code,
            pending.pop("verifier"),
        )
        async with self.service.session.get(
            "https://api.spotify.com/v1/me",
            headers={"Authorization": "Bearer " + tokens["access_token"]},
        ) as r:
            if r.status == 403:
                raise Problem(
                    "Нет доступа к Web API. Попроси владельца проверить User Management и свой Spotify Premium."
                )
            r.raise_for_status()
            profile = await r.json()
        if self.logins.get(key) is not pending or pending["until"] <= time.monotonic():
            raise Problem("Повтори вход через /spotify.")
        pending["auth"] = {
            "guild": key[0],
            "discord": key[1],
            "owner": profile["id"],
            "client": self.client,
            "refresh": tokens["refresh_token"],
        }
        pending["pin"] = secrets.token_hex(5).upper()
        return pending["pin"]

    def confirm(self, guild, user, pin):
        key = (guild, user)
        pending = self.logins.get(key)
        if (
            not pending
            or pending["until"] <= time.monotonic()
            or not pending.get("pin")
            or not secrets.compare_digest(
                pending["pin"].encode(), pin.strip().upper().encode()
            )
        ):
            raise Problem("Код не подходит или истёк. Запусти /spotify заново.")
        account = self.service.personal(guild, user)
        save_auth(account.path, pending["auth"])
        account.until = 0
        del self.logins[key]

    def connected(self, guild, user):
        return self.service.personal(guild, user).path.is_file()

    def unlink(self, guild, user):
        self.logins.pop((guild, user), None)
        account = self.service.personal(guild, user)
        account.path.unlink(missing_ok=True)
        account.until = 0
        account.access = None
