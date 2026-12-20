import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from music import LIKES, Library, Problem, Track


class Friends(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lib = Library(":memory:")
        self.addCleanup(self.lib.close)
        self.lib.create(12, "Поездка")
        self.track = Track("Библиотека", "11-x", "Snow", "Sky", 120)

    async def test_editors_can_add_remove_only_in_one_guild_until_revoked(self):
        owner = self.lib.for_member(12, 11)
        editor = self.lib.for_member(13, 11)
        owner.set_editors("Поездка", [13])
        label = next(x for x in editor.names() if "Поездка" in x)
        self.assertEqual(editor.save(label, [self.track]), 1)
        self.assertEqual(owner.tracks("Поездка"), [self.track])
        for u, g in [(14, 11), (13, 22)]:
            with self.assertRaises(Problem):
                self.lib.for_member(u, g).remove(label, 1)
        with self.assertRaises(Problem):
            editor.set_editors(label, [15])
        with self.assertRaises(Problem):
            owner.set_editors(LIKES, [13])
        self.assertEqual(editor.remove(label, 1), self.track)
        owner.set_editors("Поездка", [])
        with self.assertRaises(Problem):
            editor.save(label, [self.track])
        owner.set_editors("Поездка", [13])
        self.lib.delete(12, "Поездка")
        self.lib.create(12, "Поездка")
        with self.assertRaises(Problem):
            editor.tracks(label)

    async def test_discord_editor_menu_and_permissions(self):
        from bot import bot

        cmd = bot.tree.get_command("editors")
        self.assertIsNotNone(cmd)
        i = SimpleNamespace(
            guild=SimpleNamespace(id=11),
            client=SimpleNamespace(lib=self.lib),
            user=SimpleNamespace(id=12),
            response=SimpleNamespace(
                is_done=lambda: False,
                send_message=AsyncMock(),
                edit_message=AsyncMock(),
            ),
        )
        await cmd.callback(i, "Поездка")
        view = i.response.send_message.await_args.kwargs["view"]
        self.assertEqual(view.to_components()[0]["components"][0]["type"], 5)
        self.lib.for_member(12, 11).set_editors("Поездка", [13])
        guest = self.lib.for_member(13, 11)
        label = guest.names()[-1]
        guest.save(label, [self.track])
        i.user.id = 13
        await bot.tree.get_command("unsave").callback(i, label, 1)
        self.assertFalse(self.lib.tracks(12, "Поездка"))
        with self.assertRaises(Problem):
            await cmd.callback(i, label)

    def telegram(self):
        import tempfile

        from test_shared import TelegramHTTP, wav

        from remote import Remote
        from shared import Shelf

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lib.pair(45, self.lib.issue(13, 11))
        self.guild = SimpleNamespace(
            name="Друзья",
            id=11,
            get_member=lambda _: None,
            fetch_member=AsyncMock(return_value=SimpleNamespace(voice=None)),
        )
        self.shelf = Shelf(tmp.name)
        self.addCleanup(self.shelf.close)
        self.bot = SimpleNamespace(
            lib=self.lib,
            session=TelegramHTTP(wav()),
            catalog=SimpleNamespace(shelf=self.shelf),
            get_guild=lambda _: self.guild,
            player=lambda _: None,
        )
        return Remote(self.bot, "dummy")

    def click(self, tg, panel, label, chat=45):
        token = next(
            b["callback_data"] for row in panel.rows for b in row if label in b["text"]
        )
        return tg.click(chat, token)

    async def test_publish_only_after_confirmation_cannot_steal_or_replay(self):
        tg = self.telegram()
        self.lib.for_member(12, 11).set_editors("Поездка", [13])
        m = {
            "chat": {"type": "private", "id": 45},
            "audio": {"file_id": "file-id", "title": "Snow", "performer": "Sky"},
        }
        panel = await tg.receive(m)
        self.assertEqual(self.bot.session.files, 0)
        with self.assertRaises(Problem):
            await self.click(tg, panel, "плейлист", chat=46)
        choices = await self.click(tg, panel, "плейлист")
        self.lib.for_member(12, 11).set_editors("Поездка", [])
        with self.assertRaises(Problem):
            await self.click(tg, choices, "Поездка")
        self.assertEqual(self.bot.session.files, 0)
        self.lib.for_member(12, 11).set_editors("Поездка", [13])
        await self.click(tg, choices, "Поездка")
        with self.assertRaises(Problem):
            await self.click(tg, choices, "Поездка")
        await tg.publish_next()
        self.assertEqual(self.lib.tracks(12, "Поездка"), self.shelf.find(11, "Snow"))
        self.assertEqual(len(self.lib.tracks(12, "Поездка")), 1)

    async def test_make_list_from_draft_and_remove_without_deleting_shared_file(self):
        tg = self.telegram()
        panel = await tg.receive(
            {
                "chat": {"type": "private", "id": 45},
                "audio": {"file_id": "file-id", "title": "Snow", "performer": "Sky"},
            }
        )
        pick = await self.click(tg, panel, "плейлист")
        await self.click(tg, pick, "Новый")
        confirm = await tg.handle(45, "Снежный вечер")
        await self.click(tg, confirm, "Снежный вечер")
        await tg.publish_next()
        lists = await tg.handle(45, "/lists")
        detail = await self.click(tg, lists, "Снежный вечер")
        self.assertIn("Snow", detail.text)
        sure = await self.click(tg, detail, "Убрать")
        await self.click(tg, sure, "Да, убрать")
        self.assertEqual(self.lib.tracks(13, "Снежный вечер"), [])
        self.assertEqual(len(self.shelf.find(11, "Snow")), 1)

    async def test_batch_survives_restart_and_can_be_cancelled(self):
        from remote import Remote

        tg = self.telegram()
        await tg.draft(45, (13, 11), [{"title": "Rain", "file_id": "a"}] * 3)
        new = Remote(self.bot, "dummy")
        panel = await new.handle(45, "/inbox")
        self.assertIn("файлов 3", panel.text)
        await self.click(new, panel, "Отмена")
        self.assertFalse(new.inbox.drafts(45, (13, 11)))
        self.assertEqual(self.bot.session.files, 0)

    async def test_spotify_link_saves_to_editable_list_without_voice(self):
        tg = self.telegram()
        self.lib.for_member(12, 11).set_editors("Поездка", [13])
        self.bot.spotify = SimpleNamespace(
            resolve_link=AsyncMock(
                return_value=("Road", [["Sky", "Rain"], ["Sky", "Snow"]], False)
            )
        )
        url = "https://open.spotify.com/playlist/ABCdef1234567890123456?si=x"
        panel = await tg.handle(45, url)
        self.assertIn("Road", panel.text)
        choices = await self.click(tg, panel, "плейлист")
        await self.click(tg, choices, "Поездка")
        self.assertEqual(
            [x.title for x in self.lib.tracks(12, "Поездка")], ["Rain", "Snow"]
        )
        self.assertFalse(self.shelf.find(11, ""))

    async def test_saved_spotify_song_matches_future_upload(self):
        from test_player import Voice
        from test_shared import wav

        from player import Player
        from sources import Catalog
        from transfer import playlist_queue

        self.telegram()
        song = playlist_queue([], [["Sky", "Snow"]])
        self.lib.save(12, "Поездка", song)
        t, _ = await self.shelf.store(11, {"performer": "Sky", "title": "Snow"}, wav())
        voice = Voice()
        voice.id = 11
        player = Player(voice, Catalog(None, {}, self.shelf), AsyncMock())
        try:
            await player.enqueue(voice.channel, self.lib.tracks(12, "Поездка"), None)
            self.assertEqual(player.queue.current, t)
        finally:
            await player.control(voice.channel, "stop")

    async def test_discord_playlist_picker_contains_shared_and_new_list(self):
        from interface import Selection

        self.lib.for_member(12, 11).set_editors("Поездка", [13])
        i = SimpleNamespace(
            guild=SimpleNamespace(id=11),
            client=SimpleNamespace(lib=self.lib),
            user=SimpleNamespace(id=13),
            response=SimpleNamespace(
                is_done=lambda: False, send_message=AsyncMock(), send_modal=AsyncMock()
            ),
        )
        view = Selection(self.track)
        await next(b for b in view.children if b.label == "В плейлист").callback(i)
        buttons = i.response.send_message.await_args.kwargs["view"].to_components()
        self.assertIn("Поездка", str(buttons))
        self.assertIn("Новый плейлист", str(buttons))

    async def test_unlink_clears_approved_and_unpublished_files_even_after_relink(self):
        tg = self.telegram()
        f = {"title": "Snow", "file_id": "a"}
        first = await tg.draft(45, (13, 11), [f])
        await tg.draft(45, (13, 11), [f])
        await self.click(tg, first, "В библиотеку")
        self.lib.unlink(13)
        self.lib.pair(45, self.lib.issue(13, 11))
        self.assertIsNone(tg.inbox.approved())
        self.assertFalse(tg.inbox.drafts(45, (13, 11)))

    async def test_cannot_leak_track_from_other_guild_after_editor_invited(self):
        self.lib.for_member(12, 11).set_editors("Поездка", [13])
        other = Track("Библиотека", "33-music", "Secret", "Other", 210)
        with self.assertRaises(Problem):
            self.lib.save(12, "Поездка", [other])
        self.assertFalse(self.lib.tracks(12, "Поездка"))

    async def test_welcome_shows_server_and_connects_to_list_picker(self):
        tg = self.telegram()
        home = await tg.handle(45, "/start " + self.lib.issue(13, 11))
        self.assertIn("Друзья", home.text)
        panel = await self.click(tg, home, "Плейлисты")
        self.assertIn("Любимые", str(panel.rows))
