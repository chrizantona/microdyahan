import asyncio
import sys
import tempfile
import unittest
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
        p.deck = Deck(None, Path("missing-renderer"))
        self.addCleanup(p.deck.close)

    @unittest.skipUnless(sys.platform == "darwin", "Native Mac LCD")
    async def test_device_and_real_controls_share_one_message(self):
        p = self.p
        with tempfile.TemporaryDirectory() as d:
            output = Path(d) / "display"
            proc = await asyncio.create_subprocess_exec(
                "sh", "BuildDeck.sh", str(output)
            )
            self.assertEqual(await proc.wait(), 0)
            p.deck.renderer = output
            p.cover_file = ("sample.jpg", Path("art/avatar.jpg").read_bytes())
            await notify(p)
            sent = p.text.send.await_args.kwargs
            image = sent["file"]
            self.addCleanup(image.close)
            self.assertEqual(image.fp.read(8), b"\x89PNG\r\n\x1a\n")
            container = sent["view"].to_components()[0]
            self.assertEqual(container["type"], 17)
            gallery, controls = container["components"]
            item = gallery["items"][0]
            self.assertEqual(item["media"]["url"], "attachment://" + image.filename)
            self.assertIn("1:32 / 4:03", item["description"])
            self.assertEqual(len(controls["components"]), 5)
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
            await buttons[1].callback(click)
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

    async def test_no_upload_permission_keeps_working_buttons(self):
        p = self.p
        self.voice.me = object()
        p.text.permissions_for = lambda _: SimpleNamespace(attach_files=False)
        await notify(p)
        sent = p.text.send.await_args.kwargs
        self.assertNotIn("file", sent)
        text, buttons = sent["view"].to_components()[0]["components"]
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
        button = view.children[0].children[1].children[-1]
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
