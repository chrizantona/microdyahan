import unittest

from music import Track


class Interface(unittest.IsolatedAsyncioTestCase):
    async def test_paginated_queue(self):
        from interface import listing

        tracks = [
            Track("Audius", str(n), "Sea" + str(n), "Ada", 123) for n in range(1, 16)
        ]
        panel = listing("Очередь", tracks, 1)
        self.assertIn("Sea11", panel.description)
        self.assertNotIn("Sea10", panel.description)
        self.assertIn("2 / 2", panel.footer.text)

    async def test_discord_search_choices(self):
        from bot import bot
        from interface import Results

        cmd = bot.tree.get_command("play")
        self.assertTrue(cmd)
        tracks = [
            Track("Audius", str(i), "Ocean", "Ada", 60, "https://audius.co/ada/ocean")
            for i in range(10)
        ]
        view = Results(tracks)
        parts = view.to_components()
        self.assertEqual(len(parts[0]["components"][0]["options"]), 10)
        self.assertEqual(
            [b["label"] for b in parts[1]["components"]],
            ["В очередь", "Лайк", "В плейлист"],
        )
