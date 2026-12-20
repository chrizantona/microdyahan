import unittest

from music import Problem
from sources import Catalog


class Sources(unittest.IsolatedAsyncioTestCase):
    async def test_search_and_stream(self):
        async def http(url, **kw):
            return {
                "data": [
                    {
                        "id": "Y2",
                        "title": "Sea",
                        "user": {"name": "Ada"},
                        "duration": 220,
                        "permalink": "/ada/sea",
                    },
                    {"id": "locked", "title": "Private", "is_stream_gated": True},
                ]
            }

        catalog = Catalog(http, {})
        results = await catalog.search("sea")
        self.assertEqual([t.label for t in results], ["Ada — Sea"])
        self.assertEqual(
            await catalog.stream(results[0]),
            "https://api.audius.co/v1/tracks/Y2/stream",
        )
        with self.assertRaises(Problem):
            await catalog.search("https://localhost/file")

    async def test_soundcloud_refresh_and_partial_failure(self):
        async def http(url, **kwargs):
            if "audius.co" in url:
                raise TimeoutError
            if url.endswith("/token"):
                return {"access_token": "abc", "expires_in": 3600}
            if url.endswith("/streams"):
                return {
                    "hls_aac_160_url": "https://playback.media-streaming.soundcloud.cloud/a.m3u8?sig=tmp"
                }
            return {
                "collection": [
                    {
                        "urn": "soundcloud:tracks:17",
                        "access": "playable",
                        "title": "Rain",
                        "user": {"username": "DJ"},
                        "duration": 120000,
                        "permalink_url": "https://soundcloud.com/dj/rain",
                    }
                ]
            }

        catalog = Catalog(
            http, {"SC_CLIENT_ID": "id", "SC_CLIENT_SECRET": "s", "SC_LICENSED": "yes"}
        )
        result = await catalog.search("rain")
        self.assertEqual([t.label for t in result], ["DJ — Rain"])
        self.assertEqual(result[0].seconds, 120)
        self.assertTrue((await catalog.stream(result[0])).endswith("sig=tmp"))
        with self.assertRaises(Problem):
            await Catalog(http, {}).search("rain")

    async def test_vk_authorized_and_denied(self):
        async def http(url, **kwargs):
            if kwargs["data"].get("q") == "stop":
                return {"error": {"error_code": 15}}
            return {
                "response": [
                    {
                        "owner_id": -12,
                        "id": 34,
                        "artist": "Имя",
                        "title": "Трек",
                        "duration": 134,
                        "url": "https://cs1.userapi.com/audio.mp3",
                    }
                ]
            }

        vk = Catalog(http, {"VK_AUDIO_TOKEN": "fake"})
        result = await vk.search("https://vk.com/audio-12_34")
        self.assertEqual(result[0].key, "-12_34")
        self.assertEqual(
            await vk.stream(result[0]), "https://cs1.userapi.com/audio.mp3"
        )
        with self.assertRaisesRegex(Problem, "15"):
            await vk.search("stop", "VK")

    async def test_local_directory(self):
        import pathlib
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            f = pathlib.Path(directory) / "Бас — Море.mp3"
            f.touch()
            c = Catalog(None, {"MUSIC_DIR": directory})
            result = await c.search("море", "Файлы")
            self.assertEqual(result[0].label, "Бас — Море")
            self.assertEqual(await c.stream(result[0]), str(f.resolve()))
            f.unlink()
            with self.assertRaises(Problem):
                await c.stream(result[0])

    async def test_playlist_transfer_skips_wrong_artist(self):
        from transfer import extract, match

        async def http(url, **kw):
            return {
                "data": [
                    {
                        "id": "Y2",
                        "title": "Sea",
                        "user": {"name": "Ada"},
                        "duration": 220,
                        "permalink": "/ada/sea",
                    }
                ]
            }

        data = extract(
            [
                {
                    "item": {
                        "name": "Sea",
                        "artists": [{"name": "Ada"}],
                        "type": "track",
                    }
                },
                {
                    "track": {
                        "name": "Sea",
                        "artists": [{"name": "Ted"}],
                        "type": "track",
                    }
                },
                {"item": None},
            ]
        )
        found, missed = await match(Catalog(http, {}), data)
        self.assertEqual([t.label for t in found], ["Ada — Sea"])
        self.assertEqual(missed, ["Ted — Sea"])
