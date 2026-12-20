import tempfile
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp.test_utils import TestClient, TestServer
from test_player import Voice
from test_shared import wav

from activity_server import Activity
from music import LIKES, Library
from player import Player
from shared import Shelf
from sources import Catalog


class ActivityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.shelf = Shelf(folder.name)
        self.addCleanup(self.shelf.close)
        self.lib = Library(":memory:")
        self.addCleanup(self.lib.close)
        self.song, _ = await self.shelf.store(42, {"title": "Test song"}, wav())
        self.user = SimpleNamespace(
            id=12, voice=SimpleNamespace(channel=SimpleNamespace(id=7))
        )
        self.guild = Voice()
        self.guild.id = 42
        self.guild.channel = self.user.voice.channel
        self.guild.get_member = lambda uid: self.user if uid == 12 else None
        self.player = Player(self.guild, Catalog(None, {}, self.shelf), AsyncMock())

        @asynccontextmanager
        async def token(url, *, data, **kw):
            self.assertEqual(data["code"], "fixture")
            self.assertEqual(data["client_secret"], "private")
            yield SimpleNamespace(
                status=200, json=AsyncMock(return_value={"access_token": "sample"})
            )

        @asynccontextmanager
        async def identity(url, *, headers, **kw):
            self.assertEqual(headers["Authorization"], "Bearer sample")
            yield SimpleNamespace(status=200, json=AsyncMock(return_value={"id": "12"}))

        self.link = AsyncMock()
        self.bot = SimpleNamespace(
            application_id=123,
            session=SimpleNamespace(get=identity, post=token),
            get_guild=lambda i: self.guild if i == 42 else None,
            player=lambda guild: self.player,
            is_ready=lambda: True,
            lib=self.lib,
            shelf=self.shelf,
        )
        self.service = Activity(self.bot, 42, "private", self.link)
        self.client = TestClient(TestServer(self.service.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.addCleanup(self.player.reset)
        self.login = {"code": "fixture", "guild": "42", "channel": "7"}
        response = await self.client.post("/api/login", json=self.login)
        self.key = (await response.json())["session"]

    async def send(self, cmd, **kwargs):
        return await self.client.post(
            "/api/" + cmd, json={"session": self.key, **kwargs}
        )

    async def test_server_identity_voice_membership_and_session_expiry(self):
        self.assertEqual(
            (await self.client.post("/api/state", json={"uid": 12})).status, 401
        )
        for override in [{"guild": "77"}, {"channel": "8"}]:
            response = await self.client.post("/api/login", json=self.login | override)
            self.assertEqual(response.status, 409)
        self.user.voice = None
        self.assertEqual((await self.send("library", uid=34)).status, 409)
        self.assertEqual((await self.send("add", id=self.song.key)).status, 409)
        self.assertFalse(self.player.queue.current)
        self.service.sessions.clear()
        self.assertEqual((await self.send("state")).status, 401)

    async def test_shared_queue_personal_like_and_stale_controls(self):
        listing = await (await self.send("library", query="test")).json()
        self.assertEqual(listing[0]["id"], self.song.key)
        row = await (await self.send("add", id=self.song.key)).json()
        self.assertEqual(row["track"]["title"], "Test song")
        seq = row["seq"]
        self.assertTrue(
            (await (await self.send("like", uid=24, seq=seq)).json())["liked"]
        )
        self.assertEqual(self.lib.tracks(12, LIKES), [self.song])
        self.assertEqual(self.lib.tracks(24, LIKES), [])
        self.assertTrue((await (await self.send("pause", seq=seq)).json())["paused"])
        self.assertEqual((await self.send("seek", seq=seq, seconds=-1)).status, 409)
        self.assertEqual((await self.send("seek", seq=seq, seconds=0)).status, 200)
        self.assertEqual((await self.send("skip", seq=seq)).status, 409)
        self.assertIsNotNone(self.player.queue.current)
        self.user.voice = None
        self.assertEqual(
            (await self.send("skip", seq=self.player.generation)).status, 409
        )
        self.assertIsNotNone(self.player.queue.current)

    async def test_spotify_link_goes_to_existing_server_queue(self):
        pid = "37i9dQZF1DXcBWIGoYBM5M"
        self.assertEqual((await self.send("spotify", url="bad")).status, 409)
        self.assertEqual(
            (
                await self.send(
                    "spotify", url="https://open.spotify.com/playlist/" + pid
                )
            ).status,
            200,
        )
        self.link.assert_awaited_once_with(
            self.bot, self.guild, self.user, self.guild.channel, pid, "playlist"
        )

    async def test_only_public_assets_and_current_cover_are_returned(self):
        for route in [
            "/",
            "/sdk.js",
            "/icons.svg",
            "/player.jpg",
            "/player.js",
            "/player.css",
            "/config",
        ]:
            response = await self.client.get(route)
            self.assertEqual(response.status, 200)
            await response.read()
        self.assertEqual((await self.client.get("/.env")).status, 404)
        self.assertEqual((await self.client.get("/data/volna.db")).status, 404)
        row = await (await self.send("add", id=self.song.key)).json()
        self.player.cover_file = ("cover.jpg", b"fixture")
        cover = await self.send("art", seq=row["seq"])
        self.assertEqual(await cover.read(), b"fixture")
        self.assertEqual((await self.send("art", seq=row["seq"] + 1)).status, 409)

    async def test_launch_from_feed_and_previous_track(self):
        song2, _ = await self.shelf.store(42, {"title": "Another"}, wav() + b"\x00")
        await self.send("add", id=self.song.key)
        row = await (await self.send("add", id=song2.key)).json()
        self.player.text = SimpleNamespace(id=30)
        response = await self.client.post(
            "/api/login", json=self.login | {"channel": "30"}
        )
        self.assertEqual(response.status, 200)
        self.key = (await response.json())["session"]
        row = await (await self.send("skip", seq=row["seq"])).json()
        self.assertTrue(row["hasPrevious"])
        self.assertEqual(row["track"]["title"], "Another")
        row = await (await self.send("previous", seq=row["seq"])).json()
        self.assertEqual(row["track"]["title"], "Test song")
        self.assertEqual(row["queue"][0]["title"], "Another")
        self.assertFalse(row["hasPrevious"])
        self.user.voice = None
        self.assertEqual((await self.send("state")).status, 409)
