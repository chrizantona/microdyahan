import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from test_player import Voice

from deck import Deck
from interface import notify
from music import Track
from player import Player


class Feed(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.voice = Voice()
        self.p = p = Player(self.voice, None, notify)
        self.message = SimpleNamespace(attachments=[], edit=AsyncMock())
        self.message.edit.return_value = self.message
        p.text = SimpleNamespace(send=AsyncMock(return_value=self.message))
        p.queue.add(
            [Track("Файлы", str(x), "Ночной экспресс", "Артист", 243) for x in range(3)]
        )
        p.queue.advance()
        p.audio = SimpleNamespace(elapsed=92)
        p.deck = Deck(None)
        self.addCleanup(p.deck.close)

    async def test_card_and_real_controls_share_one_message(self):
        from PIL import Image

        p = self.p
        p.cover_file = ("sample.jpg", Path("art/avatar.jpg").read_bytes())
        await notify(p)
        sent = p.text.send.await_args.kwargs
        image = sent["file"]
        self.addCleanup(image.close)
        card = Image.open(BytesIO(image.fp.read()))
        self.assertEqual((card.format, card.size), ("JPEG", (720, 760)))
        container = sent["view"].to_components()[0]
        self.assertEqual(container["type"], 17)
        self.assertIsInstance(container["accent_color"], int)
        gallery, transport, extras = container["components"]
        item = gallery["items"][0]
        self.assertEqual(item["media"]["url"], "attachment://" + image.filename)
        self.assertIn("1:32 / 4:03", item["description"])
        self.assertEqual(len(transport["components"]), 5)
        self.assertEqual(
            [b.get("label") for b in extras["components"]],
            ["Поиск", "Очередь · 2", None],
        )
        self.message.attachments = [
            SimpleNamespace(
                filename=image.filename, url="https://cdn.discordapp.com/image"
            )
        ]
        await notify(p)
        self.assertNotIn("attachments", self.message.edit.await_args.kwargs)
        buttons = sent["view"].children[0].children[1].children
        click = SimpleNamespace(
            user=SimpleNamespace(voice=self.voice),
            response=SimpleNamespace(defer=AsyncMock()),
        )
        await buttons[2].callback(click)
        self.assertTrue(self.voice.paused)
        edited = self.message.edit.await_args.kwargs
        updated = edited["attachments"][0]
        self.addCleanup(updated.close)
        self.assertNotEqual(updated.filename, image.filename)
        self.assertIn("ПАУЗА", updated.description)
        p.text.send.assert_awaited_once()
        p.queue.current = None
        await notify(p)
        self.assertEqual(self.message.edit.await_args.kwargs["attachments"], [])
        self.assertIsNone(p.message)

    async def test_card_without_artwork_or_with_broken_artwork(self):
        from deck import card

        for cover in (None, b"not an image"):
            raw, color = card("Очень длинное название " * 5, "Артист", 30, 0, "ПОИСК", cover)
            self.assertTrue(raw.startswith(b"\xff\xd8"))
            self.assertEqual(color, 0xA998FF)

    async def test_no_upload_permission_keeps_working_buttons(self):
        p = self.p
        self.voice.me = object()
        p.text.permissions_for = lambda _: SimpleNamespace(attach_files=False)
        await notify(p)
        sent = p.text.send.await_args.kwargs
        self.assertNotIn("file", sent)
        text, buttons, _ = sent["view"].to_components()[0]["components"]
        self.assertIn("Ночной экспресс", text["content"])
        self.assertEqual(buttons["components"][0]["emoji"]["name"], "🔀")

    async def test_feed_activity_button_opens_discord_player(self):
        from bot import launch_player

        p = self.p
        p.interactive = True
        p.text.id = 30
        self.voice.channel = SimpleNamespace(id=7)
        self.voice.id = 42
        self.voice.me = object()
        p.text.permissions_for = lambda member: SimpleNamespace(attach_files=False)
        await notify(p)
        view = p.text.send.await_args.kwargs["view"]
        button = view.children[0].children[2].children[-1]
        self.assertEqual(button.label, "Открыть")
        client = SimpleNamespace(
            player_app=SimpleNamespace(guild_id=42),
            tree=SimpleNamespace(get_command=lambda name: launch_player),
            player=lambda guild: p,
        )
        click = SimpleNamespace(
            client=client,
            user=SimpleNamespace(voice=self.voice),
            guild=self.voice,
            channel_id=30,
            response=SimpleNamespace(launch_activity=AsyncMock()),
        )
        await button.callback(click)
        click.response.launch_activity.assert_awaited_once()
