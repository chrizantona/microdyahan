import asyncio
import unittest

from music import Track
from sources import Catalog


def row(key, title, artist):
    return {
        "id": key,
        "title": title,
        "user": {"name": artist},
        "duration": 220,
        "permalink": "/artist/" + key,
    }


class Online(unittest.IsolatedAsyncioTestCase):
    async def test_only_confirmed_song(self):
        async def http(url, **kwargs):
            return {
                "data": [
                    row("wrong", "Ocean", "Somebody"),
                    row("remix", "Ocean (Remix)", "Ada"),
                    row("good", "ADA - OCEAN", "Ada"),
                ]
            }

        c = Catalog(http, {})
        self.assertEqual((await c.lookup("Ada", "Ocean")).key, "good")
        self.assertIsNone(await c.lookup("Ada", "Lost"))

    async def test_mixed_queue_while_online_search_runs(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import AsyncMock

        from test_player import Voice
        from test_shared import wav

        from player import Player
        from transfer import playlist_queue

        wait = asyncio.Event()

        async def http(url, **kwargs):
            await wait.wait()
            return {"data": [row("rain", "Rain", "Sky")]}

        with tempfile.TemporaryDirectory() as d:
            Path(d, "Sky — Sun.wav").write_bytes(wav())
            c = Catalog(http, {"MUSIC_DIR": d})
            local = Track("Файлы", "Sky — Sun.wav", "Sun", "Sky", 1)
            entries = playlist_queue(
                [local],
                [["Sky", "Sun"], ["Sky", "Rain"], ["Sky", "Lost"], ["Sky", "Rain"]],
            )
            voice = Voice()
            p = Player(voice, c, AsyncMock())
            await p.enqueue(voice.channel, entries, None)
            try:
                self.assertEqual(p.queue.current, local)
                self.assertEqual(
                    [x.title for x in p.queue.pending], ["Rain", "Lost", "Rain"]
                )
                await p.control(voice.channel, "shuffle")
                wait.set()
                async with asyncio.timeout(4):
                    while len(p.queue.pending) != 2:
                        await asyncio.sleep(0.02)
                self.assertEqual([x.key for x in p.queue.pending], ["rain", "rain"])
                self.assertEqual(p.queue.current, local)
            finally:
                await p.control(voice.channel, "stop")

    async def test_pasted_url_in_music_channel(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from test_player import Voice
        from test_shared import wav

        from bot import Mikrodyakhan
        from shared import Shelf

        with tempfile.TemporaryDirectory() as d:
            client = Mikrodyakhan(music_channel=876)
            self.assertTrue(client.intents.message_content)
            voice = Voice()
            voice.id = 11
            client.shelf = Shelf(Path(d) / "data")
            self.addCleanup(client.shelf.close)
            Path(d, "Sky — Rain.wav").write_bytes(wav())

            async def http(*args, **kw):
                return {"data": []}

            client.catalog = Catalog(http, {"MUSIC_DIR": d}, client.shelf)
            client.spotify = SimpleNamespace(
                resolve_link=AsyncMock(return_value=("Storm", [["Sky", "Rain"]], False))
            )
            msg = SimpleNamespace(
                content="https://open.spotify.com/playlist/ABCdef1234567890123456?si=x",
                guild=voice,
                channel=SimpleNamespace(id=1, send=AsyncMock()),
                author=SimpleNamespace(
                    bot=False, voice=SimpleNamespace(channel=voice.channel)
                ),
                webhook_id=None,
            )
            await client.on_message(msg)
            self.assertIsNone(client.player(voice).queue.current)
            msg.channel.id = 876
            await client.on_message(msg)
            p = client.player(voice)
            try:
                async with asyncio.timeout(3):
                    while not p.audio:
                        await asyncio.sleep(0.01)
                self.assertEqual(p.queue.current.title, "Rain")
                self.assertEqual(len(await asyncio.to_thread(voice.audio.read)), 3840)
            finally:
                await p.control(voice.channel, "stop")

    async def test_unavailable_first_track_does_not_hold_playlist(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import AsyncMock

        from test_player import Voice
        from test_shared import wav

        from player import Player
        from transfer import playlist_queue

        async def offline(url, **kwargs):
            raise TimeoutError

        with tempfile.TemporaryDirectory() as d:
            Path(d, "Sky — Sun.wav").write_bytes(wav())
            c = Catalog(offline, {"MUSIC_DIR": d})
            v = Voice()
            p = Player(v, c, AsyncMock())
            items = playlist_queue([], [["Sky", "Moon"], ["Sky", "Sun"]])
            await p.enqueue(v.channel, items, None)
            try:
                async with asyncio.timeout(3):
                    while not p.audio:
                        await asyncio.sleep(0.02)
                self.assertEqual(p.queue.current.title, "Sun")
                self.assertEqual(p.queue.pending, [])
            finally:
                await p.control(v.channel, "stop")

    async def test_stopped_search_does_not_repopulate_queue(self):
        from unittest.mock import AsyncMock

        from test_player import Voice

        from player import Player
        from transfer import playlist_queue

        gate = asyncio.Event()

        async def http(url, **kw):
            gate.set()
            await asyncio.Event().wait()

        v = Voice()
        p = Player(v, Catalog(http, {}), AsyncMock())
        await p.enqueue(v.channel, playlist_queue([], [["Sky", "Ocean"]]), None)
        await asyncio.wait_for(gate.wait(), 1)
        task = p.worker
        await p.control(v.channel, "stop")
        await asyncio.gather(task, return_exceptions=True)
        self.assertIsNone(p.queue.current)
        self.assertEqual(p.queue.pending, [])
