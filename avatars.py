"""Установка фото профилей при первом подключении или смене изображения."""

import asyncio
import hashlib
import json
import logging
from pathlib import Path

import aiohttp

PHOTO = Path(__file__).with_name("art") / "avatar.jpg"
log = logging.getLogger(__name__)


class Avatars:
    def __init__(self, photo=PHOTO, state=Path("data/avatars")):
        self.photo = photo
        self.state = state

    async def discord(self, user):
        async def upload(jpeg):
            await user.edit(avatar=jpeg)

        await self.apply("Discord", user.id, upload)

    async def telegram(self, session, base, user_id):
        async def upload(jpeg):
            form = aiohttp.FormData()
            form.add_field(
                "photo", json.dumps({"type": "static", "photo": "attach://avatar"})
            )
            form.add_field(
                "avatar", jpeg, filename="avatar.jpg", content_type="image/jpeg"
            )
            async with session.post(
                base + "setMyProfilePhoto", data=form, timeout=12, allow_redirects=False
            ) as response:
                response.raise_for_status()
                result = await response.json()
                if not result.get("ok") or result.get("result") is not True:
                    raise ValueError("Telegram отклонил изображение.")

        await self.apply("Telegram", user_id, upload)

    async def apply(self, service, user_id, upload):
        try:
            marker = self.state / f"{service}-{int(user_id)}.txt"
            jpeg = self.photo.read_bytes()
            digest = hashlib.sha256(jpeg).hexdigest()
            if marker.is_file() and marker.read_text() == digest:
                return
            self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
            async with asyncio.timeout(15):
                await upload(jpeg)
            marker.write_text(digest)
            log.info("Аватар обновлён · %s", service)
        except Exception as exc:  # noqa: BLE001 — сбой профиля не должен блокировать музыку
            log.warning(
                "Не удалось обновить аватар %s (%s). Повторю при следующем запуске.",
                service,
                type(exc).__name__,
            )
