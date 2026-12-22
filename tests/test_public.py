import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from music import Problem
from transfer import Spotify

PID = "ABCdef1234567890123456"


class Public(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.kind = "playlist"
        self.track = {
            "title": "Rain",
            "subtitle": "Sky,\u00a0Ocean",
            "entityType": "track",
        }
        self.entity = {
            "type": "playlist",
            "id": PID,
            "title": "Night",
            "trackList": [self.track, {"entityType": "episode"}, self.track],
        }

        @asynccontextmanager
        async def get(url, **kwargs):
            self.assertEqual(url, f"https://open.spotify.com/embed/{self.kind}/{PID}")
            self.assertNotIn("Authorization", kwargs.get("headers", {}))
            self.assertFalse(kwargs["allow_redirects"])

            async def chunks(size):
                data = json.dumps(
                    {
                        "props": {
                            "pageProps": {"state": {"data": {"entity": self.entity}}}
                        }
                    }
                )
                yield f'<script id="__NEXT_DATA__" type="application/json">{data}</script>'.encode()

            yield SimpleNamespace(
                status=200, content=SimpleNamespace(iter_chunked=chunks)
            )

        self.spotify = Spotify(
            SimpleNamespace(get=get), Path(tmp.name) / "unconfigured.json"
        )

    async def test_no_login_link_enters_queue_including_repeats(self):
        from bot import enqueue_link

        p = SimpleNamespace(check=lambda x: None, enqueue=AsyncMock())
        client = SimpleNamespace(
            spotify=self.spotify,
            player=lambda _: p,
            shelf=SimpleNamespace(find=lambda *a, **k: []),
        )
        msg = await enqueue_link(
            client,
            SimpleNamespace(id=1),
            SimpleNamespace(id=2, voice=SimpleNamespace(channel=3)),
            4,
            PID,
        )
        self.assertIn("Night", msg)
        self.assertEqual(
            [(t.artist, t.title) for t in p.enqueue.await_args.args[1]],
            [("Sky", "Rain"), ("Sky", "Rain")],
        )

    async def test_only_confirmed_playlist_and_valid_metadata(self):
        self.entity["id"] = "x" * 22
        with self.assertRaises(Problem):
            await self.spotify.resolve_link(1, PID, 2)
        self.entity["id"] = PID
        self.entity["trackList"] = [self.track] * 100
        _name, tracks, limited = await self.spotify.resolve_link(1, PID, 2)
        self.assertTrue(limited)
        self.assertEqual(len(tracks), 100)
        self.entity["title"] = {"x": 1}
        self.entity["trackList"] = [
            {"entityType": "track", "subtitle": "   ", "title": "skip"},
            self.track,
        ]
        self.assertEqual(
            await self.spotify.resolve_link(1, PID, 2),
            ("Плейлист Spotify", [["Sky", "Rain"]], False),
        )
        self.entity["trackList"] = None
        with self.assertRaises(Problem):
            await self.spotify.resolve_link(1, PID, 2)

    async def test_empty_library_can_start_from_search_or_link(self):
        from bot import play, spotify
        from linking import Links

        client = SimpleNamespace(
            spotify=self.spotify,
            links=Links(self.spotify, "", ""),
            shelf=SimpleNamespace(find=lambda *a, **k: []),
        )
        i = SimpleNamespace(
            client=client,
            guild=SimpleNamespace(id=1),
            user=SimpleNamespace(id=2),
            response=SimpleNamespace(
                defer=AsyncMock(), is_done=lambda: True, send_modal=AsyncMock()
            ),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        for cmd, label in [(play, "Поиск"), (spotify, "Вставить ссылку")]:
            await cmd.callback(i)
            kw = i.followup.send.await_args.kwargs
            self.assertTrue(kw["ephemeral"])
            buttons = kw["view"].walk_children()
            await next(
                b for b in buttons if getattr(b, "label", None) == label
            ).callback(i)
            self.assertIn(
                "Spotify", str(i.response.send_modal.await_args.args[0].to_components())
            )

    async def test_queue_buttons_follow_live_player(self):
        from interface import show_queue
        from music import Queue, Track

        q = Queue()
        q.add(
            [Track("Audius", str(x), "Song " + str(x), "Sky", 185) for x in range(13)]
        )
        q.advance()
        p = SimpleNamespace(queue=q, control=AsyncMock())
        i = SimpleNamespace(
            client=SimpleNamespace(player=lambda _: p),
            guild=1,
            user=SimpleNamespace(voice=SimpleNamespace(channel=5)),
            response=SimpleNamespace(
                is_done=lambda: False,
                send_message=AsyncMock(),
                edit_message=AsyncMock(),
                defer=AsyncMock(),
            ),
            edit_original_response=AsyncMock(),
        )
        await show_queue(i)
        view = i.response.send_message.await_args.kwargs["view"]

        async def hit(label):
            await next(c for c in view.children if c.label == label).callback(i)

        shuffle = next(b for b in view.children if str(b.emoji) == "🔀")
        self.assertFalse(shuffle.label)
        await shuffle.callback(i)
        p.control.assert_awaited_once_with(5, "shuffle")
        q.pending.clear()
        q.pending.append(Track("Audius", "24", "New", "Sky", 128))
        await hit("Обновить")
        self.assertIn(
            "New", i.response.edit_message.await_args.kwargs["embed"].description
        )

    async def test_now_playing_keeps_controls_and_does_not_reupload(self):
        from interface import notify
        from music import Queue, Track

        q = Queue()
        q.add([Track("Audius", str(x), "Song " + str(x), "Sky", 185) for x in range(5)])
        q.advance()
        text = SimpleNamespace(send=AsyncMock())
        p = SimpleNamespace(
            text=text,
            message=None,
            queue=q,
            generation=1,
            volume=75,
            audio=SimpleNamespace(elapsed=91),
            voice=SimpleNamespace(is_paused=lambda: False),
        )
        await notify(p)
        kw = text.send.await_args.kwargs
        self.assertIn("Поиск", [b.label for b in kw["view"].children])
        for icon in ("🔀", "🔁"):
            self.assertFalse(
                next(b for b in kw["view"].children if str(b.emoji) == icon).label
            )
        self.assertNotIn("Повтор", kw["embed"].footer.text)
        self.assertIn("1:31", kw["embed"].description)
        self.assertIn("Song 3", kw["embed"].fields[0].value)
        self.assertNotIn("file", kw)
        self.assertIsNone(kw["embed"].thumbnail.url)
        original = p.message
        p.message.attachments = []
        await notify(p)
        self.assertNotIn("attachments", original.edit.await_args.kwargs)

    async def test_current_song_art_follows_youtube_match_and_clears_previous_upload(
        self,
    ):
        from unittest.mock import patch

        from interface import player_panel
        from music import Queue
        from sources import Catalog
        from youtube_music import YouTubeMusic

        url = "https://lh3.googleusercontent.com/album"
        result = {
            "videoId": "9mahKFNuHqM",
            "title": "Rain",
            "artists": [{"name": "Sky"}],
            "duration_seconds": 200,
            "thumbnails": [
                {"url": url + "-small", "width": 60},
                {"url": url, "width": 300},
            ],
        }
        with patch("ytmusicapi.YTMusic.search", return_value=[result]):
            song = await Catalog(None, {}, youtube=YouTubeMusic()).lookup("Sky", "Rain")
        q = Queue()
        q.add([song])
        q.advance()
        p = SimpleNamespace(
            text=None, queue=q, generation=1, volume=75, audio=None, voice=None
        )
        panel = player_panel(
            p, SimpleNamespace(attachments=[SimpleNamespace(filename="previous.jpg")])
        )
        self.assertEqual(panel["embed"].thumbnail.url, url)
        self.assertEqual(panel["attachments"], [])

    async def test_forwarded_guest_credit_matches_without_substituting_a_remix(self):
        from music import SEARCHING, Track
        from transfer import playlist_queue

        local = Track(
            "Библиотека", "11-x", "goosebumps", "Travis Scott feat. Kendrick Lamar", 243
        )
        guest = "goosebumps (feat. Kendrick Lamar)"
        result = playlist_queue(
            [local], [["Travis Scott", guest], ["Travis Scott", "goosebumps (Remix)"]]
        )
        self.assertEqual(result[0], local)
        self.assertEqual(result[1].source, SEARCHING)

    async def test_unmatched_songs_report(self):
        from test_player import Voice

        from player import Player
        from transfer import playlist_queue

        voice = Voice()
        updates = AsyncMock()
        p = Player(voice, SimpleNamespace(lookup=AsyncMock(return_value=None)), updates)
        await p.enqueue(
            voice.channel,
            playlist_queue([], [["Mira", "Missing"], ["Ada", "No recording"]]),
            None,
        )
        await p.worker
        text = updates.await_args.args[1]
        self.assertIn("Mira — Missing", text)
        self.assertIn("/telegram", text)

    async def test_track_link_can_play_shared_copy_without_auth(self):
        from bot import play
        from music import Track

        self.kind = "track"
        self.entity = {
            "type": "track",
            "id": PID,
            "title": "Rain",
            "artists": [{"name": "Sky"}],
        }
        song = Track("Библиотека", "11-x", "Rain", "Sky", 140)
        player = SimpleNamespace(check=lambda x: None, enqueue=AsyncMock())
        i = SimpleNamespace(
            client=SimpleNamespace(
                spotify=self.spotify,
                player=lambda _: player,
                shelf=SimpleNamespace(find=lambda *a, **kw: [song]),
            ),
            guild=SimpleNamespace(id=11),
            user=SimpleNamespace(id=2, voice=SimpleNamespace(channel=3)),
            channel=6,
            response=SimpleNamespace(defer=AsyncMock(), is_done=lambda: True),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        await play.callback(i, f"https://open.spotify.com/intl-de/track/{PID}?si=xyz")
        player.enqueue.assert_awaited_once_with(3, [song], 6)
        self.assertIn(f"/track/{PID}", i.followup.send.await_args.args[0])
        self.assertIn(
            "В плейлист", str(i.followup.send.await_args.kwargs["view"].to_components())
        )
