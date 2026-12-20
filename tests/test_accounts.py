import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

from music import Problem
from transfer import Spotify, save_auth


class HTTP:
    @asynccontextmanager
    async def post(self, url, **kw):
        owner = kw["data"].get("code") or kw["data"]["refresh_token"]
        yield SimpleNamespace(
            status=200,
            raise_for_status=lambda: None,
            json=AsyncMock(
                return_value={"access_token": owner, "refresh_token": owner}
            ),
        )

    @asynccontextmanager
    async def get(self, url, **kw):
        user = kw["headers"]["Authorization"].split()[-1]
        if url.endswith("/me"):
            data = {"id": user, "display_name": user}
        elif "/me/playlists" in url:
            data = {
                "items": [
                    {
                        "name": "Road",
                        "id": "A" * 22,
                        "owner": {"id": user},
                        "public": True,
                    },
                    {
                        "name": "Secret",
                        "id": "B" * 22,
                        "owner": {"id": user},
                        "public": False,
                    },
                ],
                "next": None,
            }
        elif "/items?" in url:
            data = {
                "items": [
                    {
                        "item": {
                            "name": "Song",
                            "type": "track",
                            "artists": [{"name": "Artist"}],
                        }
                    }
                ]
            }
        else:
            data = {
                "owner": {"id": "alice" if "A" * 22 in url else "host"},
                "public": True,
            }
        yield SimpleNamespace(
            status=200, raise_for_status=lambda: None, json=AsyncMock(return_value=data)
        )


class Accounts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "spotify.json"
        self.service = Spotify(HTTP(), self.path)
        self.url = "https://music.example.org/spotify/callback"

    async def test_confirmation_only_for_the_user_and_server_who_started_login(self):
        from linking import Links

        links = Links(self.service, "client", self.url)
        query = parse_qs(urlsplit(links.begin(10, 11)).query)
        self.assertEqual(query["code_challenge_method"], ["S256"])
        state = query["state"][0]
        code = await links.callback(state, "alice")
        with self.assertRaises(Problem):
            await links.callback(state, "alice")
        with self.assertRaises(Problem):
            links.confirm(10, 12, code)
        with self.assertRaises(Problem):
            links.confirm(20, 11, code)
        self.assertFalse(links.connected(10, 11))
        links.confirm(10, 11, code)
        self.assertTrue(links.connected(10, 11))
        with self.assertRaises(Problem):
            links.confirm(10, 11, code)
        links.unlink(10, 11)
        self.assertFalse(links.connected(10, 11))

    async def test_member_can_use_own_or_shared_but_not_someone_elses_account(self):
        save_auth(self.path, {"guild": 10, "client": "client", "refresh": "host"})
        save_auth(
            self.service.personal(10, 11).path,
            {"guild": 10, "client": "client", "refresh": "alice"},
        )
        for user, pid in [(11, "A"), (11, "B"), (12, "B")]:
            self.assertEqual(
                await self.service.rows(10, pid * 22, user), [["Artist", "Song"]]
            )
        with self.assertRaises(Problem):
            await self.service.rows(10, "A" * 22, 12)
        with self.assertRaises(Problem):
            await self.service.rows(22, "A" * 22, 11)
        self.assertEqual(await self.service.playlists(10, 11), [("Road", "A" * 22)])

    async def test_only_https_callback_and_denied_user(self):
        from linking import Links

        for url in [
            "http://music.example.org/spotify/callback",
            self.url + "?secret=1",
            "",
        ]:
            with self.assertRaises(Problem):
                Links(self.service, "client", url).begin(10, 11)
        links = Links(self.service, "client", self.url)
        state = parse_qs(urlsplit(links.begin(10, 11)).query)["state"][0]
        request = SimpleNamespace(query={"state": state, "code": "alice"})

        @asynccontextmanager
        async def denied(*a, **kw):
            yield SimpleNamespace(status=403)

        self.service.session.get = denied
        response = await links.handle(request)
        self.assertIn("User Management", response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertFalse(links.connected(10, 11))

    async def test_personal_playlist_selector_and_menu(self):
        from bot import SpotifyPicker, spotify

        self.assertFalse(any(p.required for p in spotify.parameters))
        picker = SpotifyPicker([(str(x), f"{x:022}") for x in range(26)], 1)
        self.assertEqual(len(picker.children[0].options), 1)
        self.assertEqual(picker.children[0].options[0].label, "25")

    async def test_nickname_and_personal_menu(self):
        import os
        from unittest.mock import patch

        from bot import Mikrodyakhan, spotify
        from linking import Links

        client = Mikrodyakhan()
        guild = SimpleNamespace(
            id=10, me=SimpleNamespace(display_name="Music", edit=AsyncMock())
        )
        client.catalog = SimpleNamespace(providers=[])
        client.spotify = self.service
        client.links = Links(self.service, "client", self.url)
        with (
            patch.dict(os.environ, {"DISCORD_GUILD_ID": "10"}),
            patch.object(client, "get_guild", return_value=guild),
        ):
            await client.on_ready()
            await client.on_ready()
        guild.me.edit.assert_awaited_once()
        self.assertEqual(guild.me.edit.await_args.kwargs["nick"], "микродяхан")
        save_auth(self.path, {"guild": 10, "client": "client", "refresh": "host"})
        save_auth(
            self.service.personal(10, 11).path,
            {"guild": 10, "client": "client", "refresh": "alice"},
        )
        i = SimpleNamespace(
            client=client,
            guild=guild,
            user=SimpleNamespace(id=11),
            response=SimpleNamespace(is_done=lambda: False, send_message=AsyncMock()),
        )
        await spotify.callback(i)
        kw = i.response.send_message.await_args.kwargs
        self.assertTrue(kw["ephemeral"])
        self.assertEqual(
            [x.label for x in kw["view"].children],
            [
                "Вставить ссылку",
                "Мои плейлисты",
                "Плейлисты сервера",
                "Отключить мой аккаунт",
            ],
        )

    async def test_playlist_scope(self):
        from linking import Links

        url = Links(self.service, "client", self.url).begin(10, 11)
        self.assertIn(
            "playlist-read-private", parse_qs(urlsplit(url).query)["scope"][0].split()
        )
