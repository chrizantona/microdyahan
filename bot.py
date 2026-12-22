"""микродяхан · музыкальный бот Discord."""

import asyncio
import json
import logging
import os
import shutil
import sys
from functools import partial
from pathlib import Path
from typing import Literal

import aiohttp
import discord
from discord import app_commands as app
from discord.ext import tasks
from dotenv import load_dotenv

from activity_server import Activity
from avatars import Avatars
import icons
from deck import Deck
from interface import (
    MINT,
    LibraryView,
    Results,
    View,
    artist_key,
    artist_names,
    browse,
    like,
    notify,
    pages,
    panel,
    player_panel,
    playing,
    preview,
    reply,
    report,
    safe,
    save_selection,
    search,
    show_queue,
    voice_of,
)
from linking import Links
from music import LIKES, SEARCHING, Library, Problem
from player import Player
from remote import Remote
from shared import Shelf
from sources import Catalog, fetch
from transfer import Spotify, match, playlist_queue, spotify_ref
from youtube_music import YouTubeMusic


class Mikrodyakhan(discord.Client):
    def __init__(self, music_channel=None):
        self.music_channel = music_channel
        intents = discord.Intents.none()
        intents.guilds = intents.voice_states = True
        if self.music_channel:
            intents.guild_messages = intents.message_content = True
        super().__init__(
            intents=intents, allowed_mentions=discord.AllowedMentions.none()
        )
        self.tree = app.CommandTree(
            self,
            allowed_contexts=app.AppCommandContext(
                guild=True, dm_channel=False, private_channel=False
            ),
        )
        self.players = {}
        self.named = False
        self.remote = None
        self.player_app = None
        self.telegram_name = None

    def player(self, guild):
        if guild.id not in self.players:
            self.players[guild.id] = Player(guild, self.catalog, notify)
            if hasattr(self, "session"):
                self.players[guild.id].deck = Deck(self.session)
            self.players[guild.id].interactive = bool(
                self.player_app and self.player_app.guild_id == guild.id
            )
        return self.players[guild.id]

    async def setup_hook(self):
        Path("data").mkdir(exist_ok=True)
        self.lib = Library("data/volna.db")
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        self.icons = asyncio.create_task(icons.sync(self))
        self.shelf = Shelf("data/shared")
        self.spotify = Spotify(self.session)
        self.links = Links(
            self.spotify,
            os.getenv("SPOTIFY_CLIENT_ID", "").strip(),
            os.getenv("SPOTIFY_REDIRECT_URI", "").strip(),
        )
        try:
            await self.links.start()
        except Problem as exc:
            logging.getLogger(__name__).warning("Личный вход Spotify отключён. %s", exc)
        guild_id = os.getenv("DISCORD_GUILD_ID")
        account_enabled = os.getenv("YOUTUBE_ACCOUNT", "no").strip().lower() == "yes"
        if account_enabled and not guild_id:
            logging.getLogger(__name__).warning(
                "Укажи DISCORD_GUILD_ID для привязки YouTube. Использую публичный поиск."
            )
        youtube = (
            YouTubeMusic(
                account_guild=int(guild_id) if account_enabled and guild_id else None
            )
            if os.getenv("YOUTUBE_MUSIC", "yes").strip().lower() == "yes"
            else None
        )
        self.catalog = Catalog(
            partial(fetch, self.session), os.environ, self.shelf, youtube=youtube
        )
        guild = discord.Object(id=int(guild_id)) if guild_id else None
        if guild:
            self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        logging.getLogger(__name__).info("Синхронизировано команд: %d", len(synced))
        secret = os.getenv("DISCORD_CLIENT_SECRET", "").strip()
        if secret and guild_id:
            server = Activity(self, int(guild_id), secret, enqueue_link)
            try:
                await server.start()
            except OSError:
                await server.close()
                logging.getLogger(__name__).warning(
                    "Activity недоступна. Проверь порт 8790 и папку activity."
                )
            else:
                self.player_app = server
                logging.getLogger(__name__).info(
                    "Activity · http://127.0.0.1:8790 · /activity"
                )
        self.maintenance.start()
        self.avatars = Avatars()
        if self.user:
            await self.avatars.discord(self.user)
        if token := os.getenv("TELEGRAM_TOKEN"):
            self.remote = asyncio.create_task(Remote(self, token).run())

    async def on_ready(self):
        target = os.getenv("DISCORD_GUILD_ID")
        guild = (
            self.get_guild(int(target))
            if target
            else (self.guilds[0] if len(self.guilds) == 1 else None)
        )
        if not self.named and guild and guild.me:
            self.named = True
            if guild.me.display_name != "микродяхан":
                try:
                    await guild.me.edit(
                        nick="микродяхан", reason="Название музыкального бота"
                    )
                except discord.HTTPException:
                    logging.getLogger(__name__).warning(
                        "Проверь право Change Nickname для имени «микродяхан»."
                    )
        logging.getLogger(__name__).info(
            "микродяхан онлайн · %s · %s", self.user, ", ".join(self.catalog.providers)
        )

    async def on_message(self, message):
        if (
            not self.music_channel
            or not message.guild
            or message.channel.id != self.music_channel
            or message.author.bot
            or message.webhook_id
        ):
            return
        ref = spotify_ref(message.content)
        if not ref:
            return
        view = View(timeout=600)
        try:
            result = await enqueue_link(
                self, message.guild, message.author, message.channel, *ref, view=view
            )
        except Problem as exc:
            result = str(exc)
        except (discord.DiscordException, TimeoutError):
            result = "Нет соединения с голосовым каналом. Проверь права бота."
        await message.channel.send(
            result, suppress_embeds=True, view=view if view.children else None
        )

    async def on_guild_remove(self, guild):
        p = self.players.pop(guild.id, None)
        if p:
            p.reset()

    @tasks.loop(seconds=15)
    async def maintenance(self):
        if self.is_ready():
            await asyncio.gather(
                *(p.maintain() for p in list(self.players.values())),
                return_exceptions=True,
            )

    async def close(self):
        self.maintenance.cancel()
        if self.player_app:
            await self.player_app.close()
        if self.remote:
            self.remote.cancel()
            await asyncio.gather(self.remote, return_exceptions=True)
        for p in list(self.players.values()):
            p.reset()
        if hasattr(self, "links"):
            await self.links.stop()
        if hasattr(self, "session"):
            await self.session.close()
        if hasattr(self, "shelf"):
            self.shelf.close()
        if hasattr(self, "lib"):
            self.lib.close()
        await super().close()


async def play_link(i, pid, kind="playlist"):
    view = View(timeout=600)
    text = await enqueue_link(
        i.client, i.guild, i.user, i.channel, pid, kind, view=view
    )
    await reply(i, text, view=view)


async def enqueue_link(
    client, guild, member, channel, pid, kind="playlist", *, view=None
):
    p = client.player(guild)
    p.check(voice_of(member))
    title, rows, limited = await client.spotify.resolve_link(
        guild.id, pid, getattr(member, "id", None), kind
    )
    if not rows:
        raise Problem("В плейлисте нет доступных песен.")
    tracks = playlist_queue(client.shelf.find(guild.id, "", limit=-1), rows)
    searching = sum(t.source == SEARCHING for t in tracks)
    await p.enqueue(voice_of(member), tracks, channel)
    if view is not None:
        view.add(
            "В плейлист",
            lambda click: save_selection(click, tracks),
            "➕",
            discord.ButtonStyle.primary,
        )
        view.add("Очередь", show_queue, "🎧")
    if kind == "track":
        state = "Ищу запись в каталогах" if searching else "В очереди · из библиотеки"
        return (
            f"**[{safe(title, 85)}](https://open.spotify.com/track/{pid})** · {state}"
        )
    detail = (
        f"В библиотеке {len(tracks) - searching} · ищу в каталогах {searching}"
        if searching
        else "Все треки есть в библиотеке."
    )
    note = (
        "\nПубличный плеер показывает до 100 позиций. Список может быть неполным."
        if limited
        else ""
    )
    return f"**[{safe(title, 72)}](https://open.spotify.com/playlist/{pid})** · в очереди {len(tracks)}\n{detail}{note}"


if __name__ == "__main__":
    load_dotenv(Path(__file__).resolve().with_name(".env"))
    channel_id = os.getenv("DISCORD_MUSIC_CHANNEL_ID", "").strip()
    if channel_id and not channel_id.isdecimal():
        raise SystemExit("Проверь DISCORD_MUSIC_CHANNEL_ID в .env.")
    bot = Mikrodyakhan(int(channel_id) if channel_id else None)
else:
    bot = Mikrodyakhan()
tree = bot.tree
tree.error(report)


def member_lists(i):
    return i.client.lib.for_member(i.user.id, i.guild.id)


async def suggest(i, current):
    return [
        app.Choice(name=x, value=x)
        for x in member_lists(i).names()
        if current.casefold() in x.casefold()
    ][:25]


async def own_names(i, current):
    return [
        app.Choice(name=x, value=x)
        for x in i.client.lib.names(i.user.id)
        if current.casefold() in x.casefold()
    ][:25]


@tree.command(description="Выбрать друзей, которые могут добавлять и убирать песни")
@app.autocomplete(name=own_names)
async def editors(i, name: str):
    access = member_lists(i)
    current = access.editors(name)
    view = View(timeout=300)
    select = discord.ui.UserSelect(
        placeholder="Выбери всех редакторов",
        min_values=1,
        max_values=25,
        default_values=[discord.Object(id=x) for x in current],
    )

    async def apply(click, users):
        if click.user.id != i.user.id or click.guild.id != i.guild.id:
            raise Problem("Менять доступ может только владелец.")
        if any(
            not isinstance(u, discord.Member) or u.bot or u.guild.id != i.guild.id
            for u in users
        ):
            raise Problem("Выбери участников этого сервера без ботов.")
        ids = {u.id for u in users} - {i.user.id}
        access.set_editors(name, ids)
        await click.response.edit_message(
            content=f"**{safe(name)}** · редакторов {len(ids)}", view=None
        )

    async def choose(click):
        await apply(click, select.values)

    select.callback = choose
    view.add_item(select)
    view.add("Только я", lambda c: apply(c, []), row=1)
    names = ", ".join(f"<@{x}>" for x in current) or "только ты"
    await reply(
        i,
        f"**{safe(name)}** · сейчас {names}\nВыбери всех, кому разрешено добавлять и убирать песни. Новый выбор заменит предыдущий. Удалять весь плейлист и менять доступ можешь только ты.",
        view=view,
    )


@tree.command(description="Топ недели, подборки по жанру и готовые плейлисты Audius")
@app.describe(
    query="Название, жанр или ссылка на плейлист Audius. Оставь пустым для топа недели"
)
@app.checks.cooldown(4, 10)
async def mix(i, query: str = ""):
    await i.response.defer(ephemeral=True, thinking=True)
    if query.strip():
        await browse(i, query)
    else:
        await preview(i)


async def suggest_artist(i, current):
    names = artist_names(bot.shelf.find(i.guild.id, "", limit=-1))
    return [
        app.Choice(name=name, value=name)
        for name in names
        if len(name) <= 100 and artist_key(current) in artist_key(name)
    ][:25]


@tree.command(description="Открыть библиотеку, найти песню или включить плейлист")
@app.autocomplete(artist=suggest_artist)
@app.describe(
    query="Название или ссылка на трек или плейлист",
    source="Где искать песню",
    artist="Только треки этого исполнителя из общей библиотеки",
)
@app.checks.cooldown(4, 10)
async def play(
    i,
    query: str = "",
    source: Literal[
        "all", "Библиотека", "YouTube Music", "Audius", "SoundCloud", "VK", "Файлы"
    ] = "all",
    artist: str = "",
):
    await i.response.defer(ephemeral=True, thinking=True)
    if ref := spotify_ref(query):
        return await play_link(i, *ref)
    if not query.strip() or artist:
        tracks = i.client.shelf.find(i.guild.id, query, limit=-1)
        if not tracks and query.strip():
            raise Problem("В библиотеке нет такой песни. Попробуй другое название.")
        v = LibraryView(tracks, artist=artist)
        return await reply(i, view=v)
    if query.strip().startswith("https://audius.co/") and (
        "/playlist/" in query or "/album/" in query
    ):
        return await browse(i, query)
    result = await i.client.catalog.search(query, source, guild_id=i.guild.id)
    if not result:
        raise Problem("Ничего не нашлось. Попробуй указать имя исполнителя.")
    view = Results(result)
    await reply(i, embed=view.embed, view=view)


@tree.command(
    description="Общая музыка из Telegram. Показывает последние загрузки или ищет по названию"
)
@app.describe(query="Исполнитель или название", page="Номер подборки из 50 треков")
async def library(
    i, query: app.Range[str, 1, 250] = "", page: app.Range[int, 1, 100000] = 1
):
    rows = bot.shelf.find(i.guild.id, query, limit=51, offset=(page - 1) * 50)
    if not rows:
        raise Problem(
            "Нет записей на этой странице. Попробуй другой запрос или перешли трек через /telegram."
        )
    title = "Общая библиотека · " + (safe(query, 55) if query else "Новые треки")
    if len(rows) > 50:
        title += f" · ещё → /library page:{page + 1}"
    await pages(i, title, rows[:50])


@tree.command(name="player", description="Найти общий плеер в ленте")
async def feed_player(i):
    p = i.client.player(i.guild)
    if not p.queue.current:
        return await i.client.tree.get_command("play").callback(i)
    p.check(voice_of(i.user))
    await i.response.defer(ephemeral=True)
    async with p.lock:
        if not p.queue.current:
            return await reply(i, "Очередь закончилась. Выбери песню через /play.")
        if p.text is None or not p.text.permissions_for(i.user).view_channel:
            if p.text is not None:
                return await reply(i, **player_panel(p))
            p.text = i.channel
        await notify(p)
        if p.message:
            return await reply(i, f"[Перейти к плееру]({p.message.jump_url})")
        await reply(i, **player_panel(p))


@tree.command(name="activity", description="Открыть отдельную Discord Activity")
async def launch_player(i):
    service = i.client.player_app
    if not service or i.guild.id != service.guild_id:
        raise Problem(
            "Владелец может настроить плеер через Activity.command. Обычный пульт доступен по /now."
        )
    channel = voice_of(i.user)
    i.client.player(i.guild).check(channel)
    current = i.client.player(i.guild)
    in_feed = (
        current.queue.current and getattr(current.text, "id", None) == i.channel_id
    )
    if i.channel_id != channel.id and not in_feed:
        raise Problem(
            f"Открой чат голосового канала <#{channel.id}> и введи там /activity."
        )
    try:
        await i.response.launch_activity()
    except discord.HTTPException:
        raise Problem(
            "Открой /activity в чате голосового канала. Если плеер не запустился, проверь настройки Activities. Пульт доступен по /now."
        ) from None


@tree.command(description="Показать текущий трек и кнопки плеера")
async def now(i):
    p = bot.player(i.guild)
    await reply(i, **player_panel(p))


@tree.command(description="Показать очередь по страницам")
async def queue(i):
    await show_queue(i)


async def control(i, action, *args):
    await i.response.defer(ephemeral=True, thinking=True)
    await reply(i, await bot.player(i.guild).control(voice_of(i.user), action, *args))


def register(name, description):
    async def action(i):
        await control(i, name)

    tree.command(name=name, description=description)(action)


for name, description in {
    "pause": "Поставить на паузу или продолжить",
    "skip": "Следующий трек",
    "shuffle": "Перемешать ожидающие треки",
    "clear": "Очистить очередь, оставить текущий трек",
    "stop": "Остановить музыку и очистить очередь",
    "leave": "Остановить музыку и выйти из голосового канала",
}.items():
    register(name, description)


@tree.command(description="Повтор одного трека, очереди или выключить")
async def repeat(i, mode: Literal["one", "all", "off"]):
    await control(i, "repeat", mode)


@tree.command(description="Громкость от 0 до 100 процентов")
async def volume(i, percent: app.Range[int, 0, 100]):
    await control(i, "volume", percent)


@tree.command(description="Перейти к позиции в секундах от начала трека")
async def seek(i, seconds: app.Range[int, 0, 86400]):
    await control(i, "seek", seconds)


@tree.command(description="Убрать трек по номеру из /queue")
async def remove(i, number: app.Range[int, 1, 500]):
    await control(i, "remove", number)


@tree.command(description="Переместить трек в очереди")
async def move(i, number: app.Range[int, 1, 500], position: app.Range[int, 1, 500]):
    await control(i, "move", number, position)


@tree.command(name="like", description="Лайкнуть текущий трек или снять лайк")
async def heart(i):
    await like(i, playing(bot.player(i.guild)))


@tree.command(description="Открыть мои любимые треки")
async def likes(i):
    await pages(i, LIKES, bot.lib.tracks(i.user.id, LIKES))


@tree.command(description="Создать личный плейлист")
async def create(i, name: str):
    bot.lib.create(i.user.id, name)
    await reply(i, "Создан плейлист · " + safe(name))


@tree.command(description="Мои плейлисты и количество треков")
async def lists(i, page: app.Range[int, 1, 9999] = 1):
    access = member_lists(i)
    names = access.names()
    rows = names[(page - 1) * 15 : page * 15]
    if not rows:
        raise Problem("Такой страницы нет.")
    await reply(
        i,
        embed=discord.Embed(
            title=f"Плейлисты · {page} / {(len(names) + 14) // 15}",
            description="\n".join(f"{safe(x)} · {len(access.tracks(x))}" for x in rows),
            color=MINT,
        ),
    )


@tree.command(description="Открыть плейлист, выбрать трек или включить всё")
@app.autocomplete(name=suggest)
async def playlist(i, name: str):
    await pages(i, safe(name), member_lists(i).tracks(name))


@tree.command(description="Добавить текущий трек или всю очередь в свой плейлист")
@app.autocomplete(name=suggest)
async def save(i, name: str, whole_queue: bool = False):
    p = bot.player(i.guild)
    items = [playing(p)] + (p.queue.pending if whole_queue else [])
    count = member_lists(i).save(name, items)
    await reply(i, f"{safe(name)} · новых треков {count}")


@tree.command(description="Убрать трек из плейлиста по номеру")
@app.autocomplete(name=suggest)
async def unsave(i, name: str, number: app.Range[int, 1, 500]):
    t = member_lists(i).remove(name, number)
    await reply(i, "Убрано · " + safe(t.label))


@tree.command(description="Удалить свой плейлист после подтверждения")
@app.autocomplete(name=own_names)
async def delete(i, name: str):
    bot.lib.tracks(i.user.id, name)

    async def yes(click):
        bot.lib.delete(click.user.id, name)
        await click.response.edit_message(content="Плейлист удалён.", view=None)

    v = View(timeout=45)
    v.add("Удалить", yes, style=discord.ButtonStyle.danger)
    await reply(i, "Удалить плейлист «" + safe(name) + "»?", view=v)


class SpotifyPicker(View):
    def __init__(self, items, page=0):
        super().__init__(timeout=300)
        options = [
            discord.SelectOption(label=name[:100], value=pid)
            for name, pid in items[page * 25 : (page + 1) * 25]
        ]
        selector = discord.ui.Select(
            placeholder=f"В очередь · страница {page + 1} из {(len(items) + 24) // 25}",
            options=options,
            row=0,
        )

        async def play_selected(i):
            pid = selector.values[0]
            await i.response.defer(ephemeral=True, thinking=True)
            await play_link(i, pid)

        selector.callback = play_selected
        self.add_item(selector)

        async def turn(i, delta):
            await i.response.edit_message(view=SpotifyPicker(items, page + delta))

        if len(items) > 25:
            self.add("Назад", partial(turn, delta=-1), disabled=page == 0, row=1)
            self.add(
                "Дальше",
                partial(turn, delta=1),
                disabled=(page + 1) * 25 >= len(items),
                row=1,
            )


class SpotifyCode(discord.ui.Modal, title="Подключить Spotify"):
    pin = discord.ui.Label(
        text="Код из браузера",
        component=discord.ui.TextInput(min_length=10, max_length=10),
    )

    async def on_submit(self, i):
        i.client.links.confirm(i.guild.id, i.user.id, self.pin.component.value)
        await spotify_menu(i, "Spotify подключён.")

    async def on_error(self, i, error):
        await report(i, error)


async def spotify_menu(i, notice=""):
    links = i.client.links
    service = i.client.spotify
    personal = links.connected(i.guild.id, i.user.id)
    view = View(timeout=300)

    async def show(click, shared):
        await click.response.defer(ephemeral=True, thinking=True)
        if shared:
            items = await service.request(click.guild.id, None)
        else:
            if not links.connected(click.guild.id, click.user.id):
                raise Problem("Заново открой /spotify.")
            items = await service.playlists(click.guild.id, click.user.id)
        if not items:
            raise Problem("У этого аккаунта пока нет собственных публичных плейлистов.")
        await reply(
            click,
            "Зайди в голосовой канал и выбери плейлист. Для перемешивания используй /shuffle.",
            view=SpotifyPicker(items),
        )

    async def enter(click):
        await click.response.send_modal(SpotifyCode())

    async def connect(click):
        url = links.begin(click.guild.id, click.user.id)
        login = View(timeout=300)
        login.add_item(discord.ui.Button(label="Открыть Spotify", url=url))
        login.add("Ввести код", enter, style=discord.ButtonStyle.success)
        await reply(
            click,
            "Spotify запросит чтение профиля и плейлистов, включая закрытые. В меню попадут только твои публичные плейлисты. Войди через Spotify и вернись сюда. Введи код из браузера в течение 5 минут. Не отправляй код в чат.",
            view=login,
        )

    async def disconnect(click):
        links.unlink(click.guild.id, click.user.id)
        await spotify_menu(click, "Личная привязка удалена.")

    view.add("Вставить ссылку", search, "🔗", discord.ButtonStyle.primary, row=0)
    if personal:
        view.add(
            "Мои плейлисты",
            partial(show, shared=False),
            style=discord.ButtonStyle.success,
            row=1,
        )
    if service.path.is_file():
        view.add("Плейлисты сервера", partial(show, shared=True), row=1)
    if links.runner and not personal:
        view.add("Подключить Spotify", connect, row=2)
    if personal:
        view.add("Отключить мой аккаунт", disconnect, row=2)
    msg = "Вставь ссылку на трек или публичный плейлист. Вход не нужен. Звук ищу в библиотеке и каталогах."
    if not personal and links.runner:
        msg += "\n\nДля списка своих плейлистов подключи аккаунт. Ключ доступа хранится на компьютере владельца бота."
    embed = panel("Плейлисты Spotify", "ИСТОЧНИКИ", msg, 0x55DB95)
    embed.set_footer(text="До 100 позиций через публичный плеер")
    await reply(i, notice or None, embed=embed, view=view)


@tree.command(
    description="Выбрать плейлист Spotify, подключить аккаунт или импортировать JSON"
)
@app.describe(file="JSON с названиями от transfer.py", name="Название плейлиста в боте")
@app.checks.cooldown(4, 10)
async def spotify(i, name: str = "", file: discord.Attachment | None = None):
    if not name and not file:
        return await spotify_menu(i)
    if not name or not file:
        raise Problem(
            "Для импорта укажи имя и файл JSON вместе. Для меню введи /spotify без параметров."
        )
    await i.response.defer(ephemeral=True, thinking=True)
    if file.size > 65536 or not file.filename.lower().endswith(".json"):
        raise Problem("Прикрепи JSON до 64 КБ от transfer.py.")
    try:
        rows = json.loads(await file.read())
    except (ValueError, RecursionError):
        raise Problem("Не удалось прочитать JSON.")
    found, missed = await match(bot.catalog, rows)
    if not found:
        raise Problem("Точных совпадений в подключённых каталогах нет.")
    v = View(timeout=300)

    async def yes(click):
        uid = click.user.id
        if name not in bot.lib.names(uid) and name != LIKES:
            bot.lib.create(uid, name)
        count = bot.lib.save(uid, name, found)
        await click.response.edit_message(
            content=f"В «{safe(name)}» добавлено {count}.", view=None, embed=None
        )

    v.add("Сохранить совпадения", yes, style=discord.ButtonStyle.success)
    preview = "\n".join(f"{safe(t.label, 54)} · {t.source}" for t in found)
    if missed:
        preview += "\n\nПропущено · " + ", ".join(safe(t, 35) for t in missed)
    await reply(
        i,
        embed=discord.Embed(
            title=f"Совпало {len(found)} из {len(rows)}",
            description=preview,
            color=MINT,
        ),
        view=v,
    )


@tree.command(
    description="Привязать Telegram для пересылки треков и управления плеером"
)
async def telegram(i, unlink: bool = False):
    if unlink:
        bot.lib.unlink(i.user.id)
        return await reply(i, "Привязка удалена.")
    if not bot.remote:
        raise Problem("Владелец бота ещё не добавил TELEGRAM_TOKEN.")
    if not bot.telegram_name:
        raise Problem(
            "Telegram ещё не подключён. Подожди немного или проверь токен BotFather и доступ к Telegram."
        )
    code = bot.lib.issue(i.user.id, i.guild.id)
    v = View(timeout=300)
    v.add_item(
        discord.ui.Button(
            label="Открыть Telegram",
            url=f"https://t.me/{bot.telegram_name}?start={code}",
        )
    )
    await reply(
        i,
        f"Открой @{bot.telegram_name} и нажми «Запустить» или отправь `/start {code}`. Ссылка и код действуют 5 минут. Никому их не передавай.\nПеред публикацией выбери библиотеку или плейлист. Все опубликованные аудиофайлы будут доступны участникам этого сервера через /play.",
        view=v,
    )


@tree.command(description="Как слушать музыку и какие каталоги доступны")
async def help(i):
    embed = discord.Embed(
        title="микродяхан  /  Музыка вместе",
        color=MINT,
        description="Зайди в голосовой канал и введи **/play**. Нажми на название песни, чтобы включить её или добавить в очередь.",
    )
    embed.add_field(
        name="Выбор музыки",
        value="**Артисты** — фильтр по исполнителю.\n**/play query** — название или ссылка на трек или публичный плейлист Spotify без входа. Недостающие песни бот ищет в подключённых каталогах.\n**/spotify** — выбрать плейлист или подключить аккаунт.\n**/telegram** — добавить свои треки.",
        inline=False,
    )
    embed.add_field(
        name="Плеер",
        value="/now · /queue · /pause · /skip · /shuffle · /stop",
        inline=False,
    )
    embed.add_field(
        name="Моя музыка", value="/likes · /lists · /playlist · /editors", inline=False
    )
    embed.add_field(
        name="Каталоги", value=" · ".join(i.client.catalog.providers), inline=False
    )
    await reply(i, embed=embed)


def check():
    if not shutil.which("ffmpeg"):
        raise SystemExit("Установи FFmpeg.")
    if not shutil.which("ffprobe"):
        raise SystemExit("Нужен ffprobe из комплекта FFmpeg.")
    discord.opus.Encoder()
    from importlib.metadata import version

    import davey

    print(
        f"YouTube Music · ytmusicapi {version('ytmusicapi')} · yt-dlp {version('yt-dlp')}"
    )

    for cmd in tree.get_commands():
        cmd.to_dict(tree)
    print(
        f"FFmpeg, Opus, DAVE ({davey.__version__}) · команд Discord: {len(tree.get_commands())}"
    )


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    check()
    if "--check" not in sys.argv:
        token = os.getenv("DISCORD_TOKEN")
        if not token:
            raise SystemExit(
                "Добавь DISCORD_TOKEN в .env рядом с bot.py. См. README.md."
            )
        try:
            bot.run(token, root_logger=True)
        except discord.LoginFailure:
            raise SystemExit(
                "Discord отклонил токен. Открой Setup.command и введи токен бота заново."
            ) from None
        except discord.PrivilegedIntentsRequired:
            raise SystemExit(
                "Включи Bot → Message Content Intent в Discord Developer Portal или отключи ссылки без /play через MusicChannel.command, указав 0."
            ) from None
        except discord.Forbidden:
            raise SystemExit(
                "Проверь ID сервера в Setup.command и установку приложения с правами bot и applications.commands."
            ) from None
