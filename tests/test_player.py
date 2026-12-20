import asyncio
import tempfile
import unittest
import wave
from pathlib import Path

from music import Problem
from player import Player
from sources import Catalog


class Voice:
    def __init__(self):
        self.channel = object()
        self.voice_client = self
        self.paused = False

    def is_connected(self):
        return True

    def is_paused(self):
        return self.paused

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def play(self, source, after):
        self.audio = source
        self.after = after

    def stop(self):
        self.audio.cleanup()
        self.after(None)


class Playback(unittest.IsolatedAsyncioTestCase):
    async def test_skip_during_playback(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ["alpha", "beta"]:
                with wave.open(str(Path(directory) / (name + ".wav")), "wb") as f:
                    f.setparams((1, 2, 48000, 0, "NONE", ""))
                    f.writeframes(bytes(96000))
            cat = Catalog(None, {"MUSIC_DIR": directory})
            tracks = [
                (await cat.search(name, "Файлы"))[0] for name in ["alpha", "beta"]
            ]
            voice = Voice()

            async def notify(*args):
                pass

            p = Player(voice, cat, notify)
            with self.assertRaises(Problem):
                await p.enqueue(object(), tracks, None)
            await p.enqueue(voice.channel, tracks, None)
            self.assertEqual(len(await asyncio.to_thread(voice.audio.read)), 3840)
            await p.control(voice.channel, "pause")
            self.assertTrue(voice.is_paused())
            await p.control(voice.channel, "skip")
            await asyncio.sleep(0.03)
            self.assertEqual(p.queue.current.title, "beta")
            await p.control(voice.channel, "stop")
            self.assertIsNone(p.queue.current)

    async def test_missing_files_do_not_drop_remaining_queue(self):
        from music import Track

        with tempfile.TemporaryDirectory() as directory:
            with wave.open(str(Path(directory) / "good.wav"), "wb") as f:
                f.setparams((1, 2, 48000, 0, "NONE", ""))
                f.writeframes(bytes(96000))
            cat = Catalog(None, {"MUSIC_DIR": directory})
            good = await cat.search("good", "Файлы")
            missing = Track("Файлы", "gone.wav", "Gone", "", 0)
            voice = Voice()

            async def notify(*args):
                pass

            p = Player(voice, cat, notify)
            await p.enqueue(voice.channel, [missing] * 3 + good, None)
            self.assertEqual(p.queue.current.title, "good")
            await p.control(voice.channel, "stop")

    async def test_forwarded_audio_embedded_art_kept_on_pause_and_cleared_on_skip(self):
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from test_shared import wav

        from interface import player_panel
        from shared import Shelf

        with tempfile.TemporaryDirectory() as directory:
            photo = Path(__file__).resolve().parents[1] / "art/avatar.jpg"
            path = Path(directory) / "fixture.mp3"
            await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg",
                    "-loglevel",
                    "error",
                    "-i",
                    "pipe:0",
                    "-i",
                    str(photo),
                    "-map",
                    "0:a",
                    "-map",
                    "1:v",
                    "-c:v",
                    "copy",
                    "-disposition:v",
                    "attached_pic",
                    str(path),
                ],
                input=wav(),
                check=True,
            )
            shelf = Shelf(directory)
            self.addCleanup(shelf.close)
            song, _ = await shelf.store(11, {"title": "Cover"}, path.read_bytes())
            plain, _ = await shelf.store(11, {"title": "Plain"}, wav())
            voice = Voice()
            voice.id = 11
            player = Player(voice, Catalog(None, {}, shelf), AsyncMock())
            try:
                await player.enqueue(voice.channel, [song, plain], None)
                panel = player_panel(player)
                file = panel["file"]
                self.addCleanup(file.close)
                self.assertEqual(file.fp.read(), photo.read_bytes())
                self.assertEqual(
                    panel["embed"].thumbnail.url, "attachment://" + file.filename
                )
                original = SimpleNamespace(
                    attachments=[SimpleNamespace(filename=file.filename)]
                )
                await player.control(voice.channel, "pause")
                self.assertNotIn("attachments", player_panel(player, original))
                await player.control(voice.channel, "skip")
                after = player_panel(player, original)
                self.assertEqual(after["attachments"], [])
                self.assertIsNone(after["embed"].thumbnail.url)
            finally:
                await player.control(voice.channel, "stop")
