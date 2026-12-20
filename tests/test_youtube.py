import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from music import Problem, Track
from sources import Catalog

ARTIST = "Travis Scott"
TITLE = "goosebumps"
KEY = "9mahKFNuHqM"


async def empty(*args, **kw):
    return {"data": []}


def song(key, title=TITLE, by=ARTIST):
    return {
        "videoId": key,
        "title": title,
        "artists": [{"name": by}],
        "duration_seconds": 244,
        "videoType": "MUSIC_VIDEO_TYPE_ATV",
    }


class YouTube(unittest.IsolatedAsyncioTestCase):
    async def test_spotify_lookup_matches_artist_and_version_before_playback(self):
        from youtube_music import YouTubeMusic

        catalog = Catalog(empty, {}, youtube=YouTubeMusic())
        results = [
            song("0123456789A", by="Cover"),
            song("0123456789B", title="goosebumps (remix)"),
            song("0123456789C", title="goosebumps (live)"),
            song(KEY),
        ]
        with patch("ytmusicapi.YTMusic.search", return_value=results) as search:
            found = await catalog.lookup(ARTIST, TITLE)
            self.assertEqual(
                found,
                Track(
                    "YouTube Music",
                    KEY,
                    TITLE,
                    ARTIST,
                    244,
                    "https://music.youtube.com/watch?v=" + KEY,
                ),
            )
            self.assertEqual(search.call_args.kwargs["filter"], "songs")
            self.assertIsNone(await catalog.lookup(ARTIST, "Other Song"))

    async def test_only_public_https_media_urls_and_no_stream_urls_saved(self):
        from youtube_music import YouTubeMusic

        catalog = Catalog(empty, {}, youtube=YouTubeMusic())
        track = Track("YouTube Music", KEY, TITLE, ARTIST, 244)
        good = b"https://r1.googlevideo.com/videoplayback?expire=123"
        proc = AsyncMock()
        proc.returncode = 0
        proc.communicate.side_effect = [
            (b"https://googlevideo.com.evil.example/audio", b""),
            (good, b""),
        ]
        with patch("asyncio.create_subprocess_exec", return_value=proc) as start:
            with self.assertRaises(Problem):
                await catalog.stream(track)
            self.assertEqual(await catalog.stream(track), good.decode())
            self.assertIn(
                "https://music.youtube.com/watch?v=" + KEY, start.call_args.args
            )
            self.assertEqual(track.key, KEY)
            with self.assertRaises(Problem):
                await catalog.stream(Track("YouTube Music", "../x", TITLE, ARTIST, 244))
            self.assertEqual(start.await_count, 2)

    async def test_signin_refusal_pauses_stream_requests_but_not_metadata(self):
        from youtube_music import YouTubeMusic

        yt = YouTubeMusic()
        proc = AsyncMock()
        proc.returncode = 1
        proc.communicate.return_value = (
            b"",
            b"ERROR: Sign in to confirm you are not a bot",
        )
        with patch("asyncio.create_subprocess_exec", return_value=proc) as start:
            with self.assertRaisesRegex(Problem, "вход"):
                await yt.stream(KEY)
            with self.assertRaises(Problem):
                await yt.stream("0123456789B")
            self.assertEqual(start.await_count, 1)
            with patch("ytmusicapi.YTMusic.search", return_value=[song(KEY)]):
                self.assertEqual((await yt.search(TITLE))[0].key, KEY)

    async def test_skip_and_stop_interrupt_pending_stream(self):
        from test_player import Voice

        from player import Player
        from youtube_music import YouTubeMusic

        yt = YouTubeMusic()
        loading = asyncio.Event()
        stopped = asyncio.Event()

        async def open_stream(key, *, guild_id=None):
            loading.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        yt.stream = open_stream
        v = Voice()
        player = Player(v, Catalog(empty, {}, youtube=yt), AsyncMock())
        track = Track("YouTube Music", KEY, TITLE, ARTIST, 244)
        task = asyncio.create_task(player.enqueue(v.channel, [track], None))
        try:
            await asyncio.wait_for(loading.wait(), 2)
            await asyncio.wait_for(player.control(v.channel, "stop"), 0.5)
            await asyncio.wait_for(stopped.wait(), 0.5)
            self.assertIsNone(player.queue.current)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_only_artists_official_video_as_secondary_match(self):
        from youtube_music import YouTubeMusic

        catalog = Catalog(empty, {}, youtube=YouTubeMusic())

        def responses(q, filter, limit):
            if filter == "songs":
                return [song("0123456789A", by="Cover")]
            return [
                {**song("0123456789B"), "videoType": "MUSIC_VIDEO_TYPE_UGC"},
                {
                    **song(
                        KEY, title="Travis Scott - goosebumps (Official Music Video)"
                    ),
                    "videoType": "MUSIC_VIDEO_TYPE_OMV",
                },
            ]

        with patch("ytmusicapi.YTMusic.search", side_effect=responses):
            self.assertEqual((await catalog.lookup(ARTIST, TITLE)).key, KEY)

    async def test_credit_before_soundtrack_is_not_a_remix(self):
        from youtube_music import YouTubeMusic

        catalog = Catalog(empty, {}, youtube=YouTubeMusic())
        with patch(
            "ytmusicapi.YTMusic.search",
            return_value=[song(KEY, title="Moon [From OST] (feat. Ada)")],
        ):
            self.assertEqual(
                (await catalog.lookup(ARTIST, "Moon (feat. Ada) [From OST]")).key, KEY
            )
            self.assertIsNone(await catalog.lookup(ARTIST, "Moon (feat. Ada) [Live]"))

    async def test_unavailable_stream_uses_matching_backup_on_same_voice_connection(
        self,
    ):
        import tempfile
        from pathlib import Path

        from test_player import Voice
        from test_shared import wav

        from player import Player
        from youtube_music import YouTubeMusic

        yt = YouTubeMusic()
        yt.stream = AsyncMock(side_effect=Problem("Поток недоступен."))
        v = Voice()
        with tempfile.TemporaryDirectory() as d:
            Path(d, ARTIST + " — " + TITLE + ".wav").write_bytes(wav())
            c = Catalog(empty, {"MUSIC_DIR": d}, youtube=yt)
            p = Player(v, c, AsyncMock())
            t = Track("YouTube Music", KEY, TITLE, ARTIST, 244)
            await p.enqueue(v.channel, [t], None)
            try:
                async with asyncio.timeout(3):
                    while not p.audio:
                        await asyncio.sleep(0.01)
                self.assertEqual(p.queue.current.source, "Файлы")
                self.assertEqual(len(await asyncio.to_thread(v.audio.read)), 3840)
            finally:
                await p.control(v.channel, "stop")

    async def test_bot_accepts_music_source_and_shows_opening_status(self):
        from types import SimpleNamespace

        from bot import bot
        from interface import card

        play = bot.tree.get_command("play").to_dict(bot.tree)
        self.assertIn(
            "YouTube Music", [opt["value"] for opt in play["options"][1]["choices"]]
        )
        p = SimpleNamespace(
            queue=SimpleNamespace(
                current=Track("YouTube Music", KEY, TITLE, ARTIST, 244),
                pending=[],
                repeat="off",
            ),
            opening=True,
            voice=None,
            audio=None,
            volume=70,
        )
        self.assertIn("ОТКРЫВАЮ", card(p).author.name)

    async def test_optional_one_account_is_scoped_to_its_server_and_never_uses_a_browser(
        self,
    ):
        import tempfile
        from pathlib import Path

        from youtube_music import YouTubeMusic

        track = Track("YouTube Music", KEY, TITLE, ARTIST, 244)
        with tempfile.TemporaryDirectory() as d:
            session = Path(d) / "youtube.cookies.txt"
            session.write_text("# Netscape HTTP Cookie File\n")
            session.chmod(0o600)
            c = Catalog(
                empty, {}, youtube=YouTubeMusic(account_guild=10, session_file=session)
            )
            proc = AsyncMock()
            proc.returncode = 0
            proc.communicate.return_value = (
                b"https://r1.googlevideo.com/videoplayback",
                b"",
            )
            with patch("asyncio.create_subprocess_exec", return_value=proc) as start:
                await c.stream(track, guild_id=20)
                self.assertNotIn("--cookies", start.call_args.args)
                await c.stream(track, guild_id=10)
                args = start.call_args.args
                self.assertNotIn("--cookies-from-browser", args)
                self.assertEqual(args[args.index("--cookies") + 1], str(session))
                session.chmod(0o644)
                with self.assertRaises(Problem):
                    await c.stream(track, guild_id=10)
                self.assertEqual(start.await_count, 2)

    async def test_spotify_queue_opens_first_result_before_waiting_for_other_songs(
        self,
    ):
        import tempfile
        from pathlib import Path

        from test_player import Voice
        from test_shared import wav

        from player import Player
        from transfer import playlist_queue
        from youtube_music import YouTubeMusic

        yt = YouTubeMusic()
        pending = asyncio.Event()

        async def search(query, **kwargs):
            if TITLE not in query:
                await pending.wait()
            return [Track("YouTube Music", KEY, TITLE, ARTIST, 244)]

        yt.search = search
        voice = Voice()
        voice.id = 11
        with tempfile.TemporaryDirectory() as d:
            audio = Path(d) / "song.wav"
            audio.write_bytes(wav())
            yt.stream = AsyncMock(return_value=str(audio))
            player = Player(voice, Catalog(empty, {}, youtube=yt), AsyncMock())
            items = playlist_queue(
                [], [[ARTIST, TITLE], ["Ada", "Moon"], ["Sky", "New"]]
            )
            await player.enqueue(voice.channel, items, None)
            try:
                async with asyncio.timeout(1):
                    while not player.audio:
                        await asyncio.sleep(0.01)
                self.assertEqual(len(await asyncio.to_thread(voice.audio.read)), 3840)
                self.assertEqual(player.queue.current.source, "YouTube Music")
                yt.stream.assert_awaited_once_with(KEY, guild_id=11)
                await player.control(voice.channel, "shuffle")
                self.assertEqual(len(player.queue.pending), 2)
            finally:
                await player.control(voice.channel, "stop")

    async def test_configure_paste_channel_without_spotify_keys(self):
        import tempfile
        from contextlib import chdir
        from pathlib import Path

        from dotenv import dotenv_values

        import config

        with tempfile.TemporaryDirectory() as d, chdir(d):
            Path(".env").write_text("DISCORD_TOKEN=dummy\n")
            with (
                patch("builtins.input", return_value="123456789012345678"),
                patch("builtins.print"),
            ):
                config.music_channel()
            values = dotenv_values(".env")
            self.assertEqual(values["DISCORD_MUSIC_CHANNEL_ID"], "123456789012345678")
            self.assertEqual(values["DISCORD_TOKEN"], "dummy")
            self.assertNotIn("SPOTIFY_CLIENT_ID", values)

    async def test_unavailable_audio_leaves_clickable_music_link(self):
        from test_player import Voice

        from player import Player
        from youtube_music import YouTubeMusic

        yt = YouTubeMusic()
        yt.stream = AsyncMock(side_effect=Problem("YouTube запросил вход."))
        v = Voice()
        updates = AsyncMock()
        player = Player(v, Catalog(empty, {}, youtube=yt), updates)
        song = Track(
            "YouTube Music",
            KEY,
            TITLE,
            ARTIST,
            244,
            "https://music.youtube.com/watch?v=" + KEY,
        )
        await player.enqueue(v.channel, [song], None)
        await player.opening
        self.assertIsNone(player.queue.current)
        self.assertTrue(
            any(song.url in str(call.args) for call in updates.await_args_list)
        )
