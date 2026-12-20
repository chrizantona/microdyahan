import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from music import Library
from remote import Remote
from sources import Catalog


class RemoteSearch(unittest.IsolatedAsyncioTestCase):
    async def test_search_like_and_reopen_from_telegram(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "Любимый трек.mp3").touch()

            async def http(*args, **kwargs):
                return {"data": []}

            lib = Library(":memory:")
            self.addCleanup(lib.close)
            bot = SimpleNamespace(
                lib=lib,
                catalog=Catalog(http, {"MUSIC_DIR": d}),
                get_guild=lambda _: SimpleNamespace(
                    get_member=lambda _: SimpleNamespace(voice=None)
                ),
                player=lambda _: None,
            )
            tg = Remote(bot, "test")
            await tg.handle(3, "/start " + lib.issue(10, 20))
            self.assertIn("Любимый трек", (await tg.handle(3, "любимый")).text)
            await tg.handle(3, "/like 1")
            self.assertIn("Любимый трек", await tg.handle(3, "/likes"))
            self.assertNotIn("Любимый трек", await tg.handle(4, "/likes"))
