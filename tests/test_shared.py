import asyncio
import io
import tempfile
import unittest
import wave
from pathlib import Path

from music import Problem
from shared import Shelf
from sources import Catalog


def wav():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setparams((1, 2, 48000, 0, "NONE", ""))
        f.writeframes(bytes(96000))
    return buf.getvalue()


class SharedMusic(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    async def test_forward_persists_and_deduplicates(self):
        shelf = Shelf(self.root)
        audio = wav()
        track, created = await shelf.store(
            11, {"performer": "Алёна", "title": "Новый день"}, audio
        )
        self.assertTrue(created)
        self.assertEqual(track.label, "Алёна — Новый день")
        shelf.close()
        shelf = Shelf(self.root)
        self.addCleanup(shelf.close)
        again, created = await shelf.store(11, {"file_name": "other.wav"}, audio)
        self.assertFalse(created)
        self.assertEqual(again, track)
        self.assertEqual(shelf.find(11, "ДЕНЬ алена"), [track])
        self.assertEqual(shelf.find(12, ""), [])
        self.assertEqual(track.seconds, 1)

    async def test_search_and_play_on_original_server_only(self):
        from player import Audio

        shelf = Shelf(self.root)
        self.addCleanup(shelf.close)
        t, _ = await shelf.store(11, {"file_name": "../DJ - Winter.wav"}, wav())
        catalog = Catalog(None, {}, shelf)
        self.assertEqual(t.label, "DJ — Winter")
        self.assertEqual(await catalog.search("Winter", guild_id=11), [t])
        self.assertEqual(await catalog.search("Winter", "Библиотека", guild_id=12), [])
        with self.assertRaises(Problem):
            await catalog.stream(t, guild_id=12)
        url = await catalog.stream(t, guild_id=11)
        self.assertEqual(Path(url).parent, self.root.resolve())
        audio = Audio(url, 75)
        try:
            self.assertEqual(len(await asyncio.to_thread(audio.read)), 3840)
        finally:
            audio.cleanup()


class TelegramHTTP:
    """Telegram Bot API transport fixture with real audio bytes."""

    def __init__(self, body):
        self.status = 200
        self.body = body
        self.content = self
        self.files = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def raise_for_status(self):
        pass

    def post(self, url, **kw):
        assert url.endswith("/getFile")
        assert kw["json"]["file_id"] == "file-id"
        return self

    def get(self, url, **kw):
        assert url == "https://api.telegram.org/file/botdummy/music/file_16.wav"
        self.files += 1
        return self

    async def json(self):
        return {"ok": True, "result": {"file_path": "music/file_16.wav"}}

    async def iter_chunked(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i : i + size]


class Forward(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from music import Library
        from remote import Remote

        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.shelf = Shelf(d.name)
        self.addCleanup(self.shelf.close)
        self.lib = Library(":memory:")
        self.addCleanup(self.lib.close)
        self.lib.pair(99, self.lib.issue(55, 11))
        self.http = TelegramHTTP(wav())
        self.guild = SimpleNamespace(
            name="Друзья",
            get_member=lambda uid: None,
            fetch_member=AsyncMock(return_value=SimpleNamespace(voice=None)),
        )
        self.catalog = Catalog(None, {}, self.shelf)
        self.bot = SimpleNamespace(
            lib=self.lib,
            session=self.http,
            get_guild=lambda _: self.guild,
            catalog=self.catalog,
            player=lambda _: None,
        )
        self.tg = Remote(self.bot, "dummy")
        self.msg = {
            "chat": {"type": "private", "id": 99},
            "forward_origin": {"type": "user"},
            "audio": {
                "file_id": "file-id",
                "title": "Running",
                "performer": "Artist",
                "duration": 1,
            },
        }

    async def upload(self, message):
        panel = await self.tg.receive(message)
        key = panel.rows[0][0]["callback_data"]
        await self.tg.click(99, key)
        chat, answer = await self.tg.publish_next()
        self.assertEqual(chat, 99)
        return answer

    async def test_telegram_forward_to_discord_search(self):
        self.assertIn("Добавлено", await self.upload(self.msg))
        self.assertIn("Уже", await self.upload(self.msg))
        self.assertEqual(
            [t.label for t in await self.catalog.search("run", guild_id=11)],
            ["Artist — Running"],
        )
        self.assertIn("Artist — Running", (await self.tg.handle(99, "running")).text)

    async def test_private_only_and_invalid_files(self):
        self.assertIsNone(
            await self.tg.receive(dict(self.msg, chat={"id": 99, "type": "group"}))
        )
        self.assertIn(
            "/telegram",
            await self.tg.receive(dict(self.msg, chat={"id": 44, "type": "private"})),
        )
        with self.assertRaisesRegex(Problem, "20 МБ"):
            await self.tg.receive(
                dict(
                    self.msg, audio={**self.msg["audio"], "file_size": 21 * 1024 * 1024}
                )
            )
        self.assertEqual(self.http.files, 0)
        self.http.body = b"not a song"
        self.assertNotIn("Добавлено", await self.upload(self.msg))
        self.assertEqual(self.shelf.find(11, ""), [])

    async def test_forwarded_document_gets_artist_from_audio_tags(self):
        import subprocess

        self.http.body = await asyncio.to_thread(
            subprocess.check_output,
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                "pipe:0",
                "-metadata",
                "artist=Группа",
                "-metadata",
                "title=Весна",
                "-f",
                "mp3",
                "pipe:1",
            ],
            input=wav(),
        )
        msg = {
            "chat": self.msg["chat"],
            "document": {"file_id": "file-id", "file_name": "track.mp3"},
        }
        self.assertIn("Группа — Весна", await self.upload(msg))
        self.assertEqual(len(self.shelf.find(11, "Весна")), 1)

    async def test_discord_browser_for_newest_tracks(self):
        from bot import bot

        self.assertIsNotNone(bot.tree.get_command("library"))
        play = bot.tree.get_command("play").to_dict(bot.tree)
        self.assertIn(
            "Библиотека", [choice["value"] for choice in play["options"][1]["choices"]]
        )

    async def test_former_member_cannot_add_music(self):
        self.guild.fetch_member.return_value = None
        with self.assertRaises(Problem):
            await self.upload(self.msg)
        self.assertEqual(self.http.files, 0)

    async def test_friend_can_find_forward_and_enqueue_from_discord(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from test_player import Voice

        from bot import bot
        from player import Player

        await self.upload(self.msg)
        voice = Voice()
        voice.id = 11
        p = Player(voice, self.catalog, AsyncMock())
        reply = AsyncMock()
        i = SimpleNamespace(
            guild=voice,
            client=SimpleNamespace(player=lambda _: p, catalog=self.catalog),
            user=SimpleNamespace(id=101, voice=SimpleNamespace(channel=voice.channel)),
            channel=None,
            response=SimpleNamespace(defer=AsyncMock(), is_done=lambda: True),
            followup=SimpleNamespace(send=reply),
        )
        await bot.tree.get_command("play").callback(i, "running")
        view = reply.await_args.kwargs["view"]
        await next(
            c for c in view.children if getattr(c, "label", "") == "В очередь"
        ).callback(i)
        try:
            self.assertEqual(p.queue.current.label, "Artist — Running")
            self.assertEqual(len(await asyncio.to_thread(voice.audio.read)), 3840)
        finally:
            await p.control(voice.channel, "stop")

    async def test_bulk_with_a_bad_file_and_a_repeat(self):
        import copy

        one = self.msg["audio"]
        bad = dict(one, file_size=25 * 1024 * 1024, title="Too big")
        two = dict(one, title="Flying")
        data = wav()
        other = data[:-2] + b"\x01\x01"
        payloads = iter([data, data, other])

        class MusicHTTP(TelegramHTTP):
            def get(self, url, **kw):
                self.body = next(payloads)
                return super().get(url, **kw)

        self.bot.session = MusicHTTP(b"")
        result = await self.tg.import_batch(
            99, (55, 11), [one, bad, copy.copy(one), two]
        )
        self.assertIn("Добавлено 2", result)
        self.assertIn("Уже в библиотеке 1", result)
        self.assertIn("Ошибок 1", result)
        self.assertIn("Too big", result)
        self.assertEqual(
            [t.title for t in self.shelf.find(11, "")], ["Flying", "Running"]
        )

    async def test_polling_combines_forwards_across_updates_per_chat(self):
        import time
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock

        self.bot.wait_until_ready = AsyncMock()
        self.bot.telegram_name = "mikrodyakhan_bot"
        self.lib.pair(44, self.lib.issue(23, 12))

        def msg(index, chat, album=None):
            m = dict(self.msg, chat={"id": chat, "type": "private"}, date=time.time())
            if album:
                m["media_group_id"] = album
            return {"message": m, "update_id": index}

        responses = iter(
            [[msg(1, 99, "abc"), msg(2, 44)], [msg(3, 99, "abc")], [msg(4, 99)]]
        )
        sent = []
        done = asyncio.Event()

        presses = asyncio.Queue()

        class PollingHTTP(TelegramHTTP):
            @asynccontextmanager
            async def post(self, url, **kw):
                from types import SimpleNamespace

                method = url.rsplit("/", 1)[1]
                if method == "getFile":
                    yield super().post(url, **kw)
                    return
                if method == "getUpdates":
                    data = next(responses, None)
                    if data is None:
                        data = [await presses.get()]
                elif method in ("editMessageText", "answerCallbackQuery"):
                    data = True
                elif "reply_markup" in kw["json"]:
                    chat = kw["json"]["chat_id"]
                    token = kw["json"]["reply_markup"]["inline_keyboard"][0][0][
                        "callback_data"
                    ]
                    await presses.put(
                        {
                            "update_id": 100 + chat,
                            "callback_query": {
                                "id": str(chat),
                                "from": {"id": chat},
                                "message": {
                                    "chat": {"type": "private", "id": chat},
                                    "message_id": 7,
                                },
                                "data": token,
                            },
                        }
                    )
                    data = True
                else:
                    self.check_method(method)
                    sent.append((kw["json"]["chat_id"], kw["json"]["text"]))
                    if len(sent) == 2:
                        done.set()
                    data = True
                yield SimpleNamespace(
                    status=200,
                    raise_for_status=lambda: None,
                    json=AsyncMock(return_value={"result": data}),
                )

            def check_method(self, method):
                assert method == "sendMessage"

        self.bot.session = PollingHTTP(wav())
        task = asyncio.create_task(self.tg.run())
        try:
            await asyncio.wait_for(done.wait(), timeout=6)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(sorted(chat for chat, _ in sent), [44, 99])
        self.assertIn("Обработано 3", dict(sent)[99])
        self.assertIn("Уже в библиотеке 2", dict(sent)[99])
        self.assertEqual(len(self.shelf.find(12, "")), 1)

    async def test_rate_limit_on_one_download_does_not_lose_track(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        import aiohttp

        class Limited(TelegramHTTP):
            limited = True

            @asynccontextmanager
            async def post(self, url, **kw):
                if self.limited:
                    self.limited = False

                    def reject():
                        raise aiohttp.ClientResponseError(None, (), status=429)

                    yield SimpleNamespace(
                        status=429,
                        raise_for_status=reject,
                        json=AsyncMock(return_value={"parameters": {"retry_after": 0}}),
                    )
                else:
                    yield super().post(url, **kw)

        self.bot.session = Limited(wav())
        report = await self.tg.import_batch(99, (55, 11), [self.msg["audio"]] * 2)
        self.assertIn("Ошибок 0", report)
        self.assertIn("Уже в библиотеке 1", report)

    async def test_restart_after_partial_batch(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from music import Library
        from remote import Remote

        files = [dict(self.msg["audio"], title=f"Song {i}") for i in range(12)]
        audio = wav()

        def body(i):
            return audio[:-2] + i.to_bytes(2, "little")

        sent = []
        got = asyncio.Event()

        class Transport(TelegramHTTP):
            @asynccontextmanager
            async def post(self, url, **kw):
                if url.endswith("/getUpdates"):
                    await asyncio.Event().wait()
                if url.endswith("/sendMessage"):
                    sent.append(kw["json"]["text"])
                    got.set()
                    yield SimpleNamespace(
                        status=200,
                        raise_for_status=lambda: None,
                        json=AsyncMock(return_value={"result": True}),
                    )
                else:
                    yield super().post(url, **kw)

            def get(self, url, **kw):
                self.body = body(self.files)
                return super().get(url, **kw)

        self.bot.wait_until_ready = AsyncMock()
        self.bot.telegram_name = "mikrodyakhan_bot"
        self.bot.session = Transport(b"")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "library.db"
            self.bot.lib = Library(path)
            self.bot.lib.pair(99, self.bot.lib.issue(55, 11))
            remote = Remote(self.bot, "dummy")
            panel = await remote.draft(99, (55, 11), files)
            await remote.click(99, panel.rows[0][0]["callback_data"])
            await self.shelf.store(11, files[0], body(0))
            self.bot.lib.close()
            self.bot.lib = Library(path)
            restarted = Remote(self.bot, "dummy")
            task = asyncio.create_task(restarted.run())
            try:
                await asyncio.wait_for(got.wait(), timeout=8)
                self.assertEqual(len(sent), 1)
                self.assertIn("Добавлено 11", sent[0])
                self.assertIn("Уже в библиотеке 1", sent[0])
                self.assertEqual(len(self.shelf.find(11, "Song", limit=50)), 12)
                self.assertFalse(restarted.inbox.waiting())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                self.bot.lib.close()
