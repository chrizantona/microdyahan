import unittest

from music import Problem
from sources import Catalog


def song(key):
    return {
        "id": key,
        "title": "Rain",
        "user": {"name": "Sky"},
        "duration": 187,
        "permalink": "/sky/rain",
    }


class Discovery(unittest.IsolatedAsyncioTestCase):
    async def test_weekly_chart_omits_restricted_tracks(self):
        async def http(url, params):
            self.assertTrue(url.endswith("/tracks/trending"))
            self.assertEqual(params["time"], "week")
            return {
                "data": [
                    song("ok"),
                    None,
                    {"is_stream_gated": True},
                    {**song("gone"), "is_available": False},
                ]
            }

        tracks = await Catalog(http, {}).chart()
        self.assertEqual([t.key for t in tracks], ["ok"])

    async def test_select_public_playlist_preserves_order(self):
        async def http(url, params):
            if url.endswith("/playlists/search"):
                self.assertEqual(params["query"], "phonk")
                return {
                    "data": [
                        {
                            "id": "AA",
                            "playlist_name": "Night",
                            "track_count": 3,
                            "user": {"name": "DJ"},
                        },
                        {
                            "id": "XX",
                            "is_private": True,
                            "playlist_name": "Secret",
                            "track_count": 42,
                        },
                    ]
                }
            self.assertTrue(url.endswith("/playlists/AA/tracks"))
            return {
                "data": [song("b"), {**song("bad"), "is_stream_gated": True}, song("a")]
            }

        c = Catalog(http, {})
        menus = await c.mixes("phonk")
        self.assertEqual([x.name for x in menus], ["Night"])
        self.assertEqual([t.key for t in await c.mix_tracks(menus[0])], ["b", "a"])
        with self.assertRaises(Problem):
            await c.mixes("https://example.com/some/url")

    async def test_discord_mix_from_chart_to_personal_playlist(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from bot import bot
        from interface import MixPages
        from music import Library

        self.assertIsNotNone(bot.tree.get_command("mix"))
        rows = Catalog.audius_tracks([song(str(i)) for i in range(25)])
        v = MixPages("Топ недели", rows)
        v.render()
        self.assertLessEqual(len(v.to_components()), 5)
        self.assertIn("Играть всё", [getattr(c, "label", "") for c in v.children])
        lib = Library(":memory:")
        self.addCleanup(lib.close)
        click = SimpleNamespace(
            user=SimpleNamespace(id=5),
            client=SimpleNamespace(lib=lib),
            response=SimpleNamespace(is_done=lambda: False, send_message=AsyncMock()),
        )
        await next(
            c for c in v.children if getattr(c, "label", "") == "Сохранить себе"
        ).callback(click)
        self.assertEqual(lib.tracks(5, "Топ недели"), rows)
