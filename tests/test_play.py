import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from music import Track


def press(view, text):
    """Button whose label or Section text contains the given words."""
    from discord import ui

    for item in view.walk_children():
        if isinstance(item, ui.Section) and any(
            text in getattr(c, "content", "") for c in item.children
        ):
            return item.accessory
        if isinstance(item, ui.Button) and text in (item.label or ""):
            return item
    raise LookupError(text)


def songs(total):
    return [
        Track("Библиотека", str(n), f"Трек {n}", f"Группа {n % 3}", 125)
        for n in range(total)
    ]


class Browser(unittest.IsolatedAsyncioTestCase):
    async def test_play_without_query_pages_and_queues_clicked_track(self):
        from bot import bot
        from interface import LibraryView

        self.assertFalse(bot.tree.get_command("play").parameters[0].required)
        tracks = songs(55)
        view = LibraryView(tracks)
        updates = AsyncMock()
        player = SimpleNamespace(enqueue=AsyncMock(return_value="OK"))
        i = SimpleNamespace(
            client=SimpleNamespace(player=lambda _: player),
            user=SimpleNamespace(voice=SimpleNamespace(channel=1)),
            guild=SimpleNamespace(id=1),
            channel=2,
            response=SimpleNamespace(
                edit_message=updates, defer=AsyncMock(), is_done=lambda: True
            ),
            followup=SimpleNamespace(send=AsyncMock()),
        )

        def forward():
            nav = list(view.walk_children())[-1]
            self.assertIsNone(nav.label)
            return nav

        self.assertLessEqual(view.total_children_count, 40)
        for _ in range(10):
            await forward().callback(i)
            view = updates.await_args.kwargs["view"]
        self.assertTrue(forward().disabled)
        self.assertIn("страница 11 из 11", str(view.to_components()))
        await press(view, "Трек 54").callback(i)
        player.enqueue.assert_awaited_once_with(1, [tracks[54]], 2)

    async def test_filter_by_artist_and_return_to_library(self):
        from interface import LibraryView

        tracks = songs(12)
        i = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))

        async def click(view, label):
            await press(view, label).callback(i)
            return i.response.edit_message.await_args.kwargs["view"]

        menu = await click(LibraryView(tracks), "Артисты")
        only = await click(menu, "Группа 1")
        self.assertEqual(only.tracks, [tracks[1], tracks[4], tracks[7], tracks[10]])
        self.assertEqual((await click(only, "Все треки")).tracks, tracks)


class Playlist(unittest.IsolatedAsyncioTestCase):
    async def test_spotify_link_uses_local_tracks_in_order(self):
        from transfer import local_matches, playlist_id

        key = "ABCdef1234567890123456"
        self.assertEqual(
            playlist_id(f"https://open.spotify.com/intl-de/playlist/{key}?si=x"), key
        )
        self.assertIsNone(playlist_id("https://example.com/playlist/" + key))
        tracks = songs(5)
        found, missing = local_matches(
            tracks,
            [
                ["группа 2", "трек 2"],
                ["Чужой", "Трек 1"],
                ["Группа 0", "Трек 0"],
                ["Группа 2", "Трек 2"],
            ],
        )
        self.assertEqual(found, [tracks[2], tracks[0], tracks[2]])
        self.assertEqual(missing, 1)

    async def test_resolve_link_across_pages_only_for_owner(self):
        from music import Problem
        from transfer import read_playlist

        async def get(path):
            if path == "me":
                return {"id": "me"}
            if "/items?" not in path:
                return {"owner": {"id": "me"}, "public": True}
            title = "Second" if "offset=1" in path else "First"
            return {
                "items": [
                    {
                        "item": {
                            "name": title,
                            "type": "track",
                            "artists": [{"name": "Sky"}],
                        }
                    }
                ],
                "next": "yes" if title == "First" else None,
            }

        pid = "ABCdef1234567890123456"
        self.assertEqual(
            await read_playlist(get, pid), [["Sky", "First"], ["Sky", "Second"]]
        )

        async def private(path):
            return {"owner": {"id": "me"}, "public": False, "id": "me"}

        async def other(path):
            return {"owner": {"id": "other"}, "public": True, "id": "me"}

        for request in [private, other]:
            with self.assertRaises(Problem):
                await read_playlist(request, pid)

    async def test_link_in_play_enqueues_shared_copies(self):
        import json
        import tempfile
        from contextlib import asynccontextmanager
        from pathlib import Path

        from test_player import Voice
        from test_shared import wav

        from bot import bot
        from music import Problem
        from player import Player
        from shared import Shelf
        from sources import Catalog
        from transfer import Spotify

        pid = "ABCdef1234567890123456"

        class HTTP:
            @asynccontextmanager
            async def post(self, url, **kw):
                yield SimpleNamespace(
                    status=200,
                    raise_for_status=lambda: None,
                    json=AsyncMock(
                        return_value={
                            "access_token": "access",
                            "refresh_token": "rotated",
                        }
                    ),
                )

            @asynccontextmanager
            async def get(self, url, **kw):
                if url.endswith("/me"):
                    data = {"id": "user"}
                elif "/items?" in url:
                    data = {
                        "items": [
                            {
                                "item": {
                                    "type": "track",
                                    "name": name,
                                    "artists": [{"name": "Sky"}],
                                }
                            }
                            for name in ["Moon", "Sun", "Stars"]
                        ]
                    }
                else:
                    data = {"public": True, "owner": {"id": "user"}}
                yield SimpleNamespace(
                    status=200,
                    raise_for_status=lambda: None,
                    json=AsyncMock(return_value=data),
                )

        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "auth.json"
            config.write_text(
                json.dumps({"client": "id", "refresh": "test", "guild": 11})
            )
            spotify = Spotify(HTTP(), config)
            with self.assertRaises(Problem):
                await spotify.rows(22, pid)
            with self.assertRaises(Problem):
                await spotify.rows(11, "../outside")
            shelf = Shelf(d)
            try:
                for n, name in enumerate(["Sun", "Moon"]):
                    await shelf.store(
                        11, {"performer": "Sky", "title": name}, wav()[:-1] + bytes([n])
                    )
                voice = Voice()
                voice.id = 11
                p = Player(voice, Catalog(None, {}, shelf), AsyncMock())
                i = SimpleNamespace(
                    guild=voice,
                    channel=2,
                    user=SimpleNamespace(voice=SimpleNamespace(channel=voice.channel)),
                    client=SimpleNamespace(
                        shelf=shelf, spotify=spotify, player=lambda g: p
                    ),
                    response=SimpleNamespace(defer=AsyncMock(), is_done=lambda: True),
                    followup=SimpleNamespace(send=AsyncMock()),
                )
                await bot.tree.get_command("play").callback(
                    i, "https://open.spotify.com/playlist/" + pid
                )
                async with asyncio.timeout(3):
                    while p.worker and not p.worker.done():
                        await asyncio.sleep(0.02)
                self.assertEqual(p.queue.current.title, "Moon")
                self.assertEqual([x.title for x in p.queue.pending], ["Sun"])
                self.assertEqual(json.loads(config.read_text())["refresh"], "rotated")
                await p.control(voice.channel, "stop")
            finally:
                shelf.close()
