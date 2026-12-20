import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock


class Profiles(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.photo = Path(__file__).resolve().parents[1] / "art/avatar.jpg"

    async def test_discord_once_per_bot_and_photo_across_restarts(self):
        from avatars import Avatars

        user = SimpleNamespace(id=42, edit=AsyncMock())
        for _ in range(2):
            await Avatars(self.photo, self.state).discord(user)
        jpeg = self.photo.read_bytes()
        self.assertTrue(jpeg.startswith(b"\xff\xd8\xff"))
        user.edit.assert_awaited_once_with(avatar=jpeg)
        user.id = 43
        await Avatars(self.photo, self.state).discord(user)
        self.assertEqual(user.edit.await_count, 2)

    async def test_telegram_photo_sent_as_multipart_once(self):
        from contextlib import asynccontextmanager

        from avatars import Avatars

        uploads = []

        @asynccontextmanager
        async def post(url, *, data, **kw):
            self.assertEqual(url, "https://api.telegram.org/botdummy/setMyProfilePhoto")
            writer = SimpleNamespace(write=AsyncMock())
            await data().write(writer)
            uploads.append(
                b"".join(call.args[0] for call in writer.write.await_args_list)
            )
            yield SimpleNamespace(
                raise_for_status=lambda: None,
                json=AsyncMock(return_value={"ok": True, "result": True}),
            )

        for _ in range(2):
            await Avatars(self.photo, self.state).telegram(
                SimpleNamespace(post=post), "https://api.telegram.org/botdummy/", 42
            )
        self.assertEqual(len(uploads), 1)
        self.assertIn(b"attach://avatar", uploads[0])
        self.assertIn(b'name="photo"', uploads[0])
        self.assertIn(b'name="avatar"', uploads[0])
        self.assertIn(self.photo.read_bytes(), uploads[0])

    async def test_failed_attempt_does_not_interrupt_launch_or_save_failure(self):
        from contextlib import asynccontextmanager

        from avatars import Avatars

        attempts = []

        @asynccontextmanager
        async def post(*args, **kw):
            attempts.append(1)
            success = len(attempts) > 1
            yield SimpleNamespace(
                raise_for_status=lambda: None,
                json=AsyncMock(return_value={"ok": success, "result": success}),
            )

        user = SimpleNamespace(
            id=20, edit=AsyncMock(side_effect=[TimeoutError("secret-token"), None])
        )
        with self.assertLogs("avatars", level="WARNING") as logs:
            for _ in range(3):
                service = Avatars(self.photo, self.state)
                await service.discord(user)
                await service.telegram(SimpleNamespace(post=post), "dummy/", 20)
        self.assertNotIn("secret-token", str(logs.output))
        self.assertEqual(len(attempts), 2)
        self.assertEqual(user.edit.await_count, 2)
