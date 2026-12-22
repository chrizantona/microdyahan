import logging
from io import BytesIO

import discord
from discord import ui

from icons import icon
from music import LIKES, SEARCHING, Problem, cover_url

MINT = 0xA998FF


def panel(title, section, description="", color=MINT):
    return discord.Embed(title=title, description=description, color=color).set_author(
        name=f"микродяхан    /    {section}"
    )


class Search(ui.Modal, title="Найти музыку"):
    query = ui.Label(
        text="Трек, артист или ссылка Spotify",
        component=ui.TextInput(placeholder="Travis Scott — goosebumps", max_length=500),
    )

    async def on_submit(self, i):
        query = self.query.component.value.strip()
        if not query:
            raise Problem("Укажи название или ссылку.")
        await i.client.tree.get_command("play").callback(i, query)

    async def on_error(self, i, error):
        await report(i, error)


async def search(i):
    await i.response.send_modal(Search())


async def open_library(i):
    await i.client.tree.get_command("play").callback(i)


async def open_queue(i):
    await show_queue(i)


def safe(value, n=88):
    return discord.utils.escape_markdown(
        " ".join(value.split())[:n], ignore_links=False
    )


def duration(s):
    if not s:
        return "—"
    return (
        f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}"
        if s >= 3600
        else f"{s // 60}:{s % 60:02}"
    )


def line(t):
    return f"{safe(t.label)} · {t.source} · {duration(t.seconds)}"


def listing(title, tracks, page):
    start = page * 10
    body = "\n".join(
        f"`{idx:02}`  **{safe(t.title, 50)}**  ·  {safe(t.artist or t.source, 36)}  `{duration(t.seconds) if t.source != SEARCHING else 'поиск'}`"
        for idx, t in enumerate(tracks[start : start + 10], start + 1)
    )
    embed = panel(
        title[:250], "МУЗЫКА", body or "Здесь пока пусто. Найди музыку через /play."
    )
    total = sum(t.seconds for t in tracks)
    length = (
        duration(total) if all(t.seconds for t in tracks) else "длительность неизвестна"
    )
    return embed.set_footer(
        text=f"{page + 1} / {max(1, (len(tracks) + 9) // 10)}     •     {len(tracks)} треков     •     {length}"
    )


def voice_of(member):
    return member.voice.channel if member.voice else None


def playing(p):
    t = p.queue.current
    if not t:
        raise Problem("Сейчас тихо. Найди музыку через /play.")
    return t


async def reply(i, text=None, **kwargs):
    if i.response.is_done():
        return await i.followup.send(text, ephemeral=True, **kwargs)
    await i.response.send_message(text, ephemeral=True, **kwargs)


async def report(i, error):
    error = getattr(error, "original", error)
    if isinstance(error, Problem):
        msg = str(error)
    elif isinstance(error, discord.app_commands.CommandOnCooldown):
        msg = f"Подожди ещё {int(error.retry_after) + 1} с."
    elif isinstance(error, discord.Forbidden):
        msg = "Проверь права бота в текстовом и голосовом каналах."
    else:
        logging.getLogger(__name__).warning("Ошибка команды: %s", type(error).__name__)
        msg = "Не получилось выполнить команду. Проверь подключение и права бота."
    await reply(i, msg)


class View(ui.View):
    async def on_error(self, i, error, item):
        await report(i, error)

    def add(
        self,
        label,
        fn,
        emoji=None,
        style=discord.ButtonStyle.secondary,
        row=None,
        disabled=False,
    ):
        btn = ui.Button(
            label=label, emoji=emoji, style=style, row=row, disabled=disabled
        )
        btn.callback = fn
        self.add_item(btn)


class Pages(View):
    def __init__(self, title, tracks, queue=False):
        super().__init__(timeout=300)
        self.title = title
        self.tracks = list(tracks)
        self.page = 0
        self.queue = queue

    def render(self):
        self.clear_items()

        async def prev(i):
            self.page = max(0, self.page - 1)
            await i.response.edit_message(embed=self.render(), view=self)

        async def nxt(i):
            self.page = min((len(self.tracks) - 1) // 10, self.page + 1)
            await i.response.edit_message(embed=self.render(), view=self)

        if len(self.tracks) > 10:
            self.add("Назад", prev, "◀️", disabled=self.page == 0)
            self.add(
                "Дальше", nxt, "▶️", disabled=(self.page + 1) * 10 >= len(self.tracks)
            )
        if self.tracks:

            async def add(i):
                await i.response.defer(ephemeral=True, thinking=True)
                p = i.client.player(i.guild)
                await reply(
                    i, await p.enqueue(voice_of(i.user), self.tracks, i.channel)
                )

            if not self.queue:
                self.add("Играть всё", add, "▶️", discord.ButtonStyle.success)
            if not self.queue:

                async def pick(i):
                    await reply(
                        i,
                        embed=listing(
                            "Выбранный трек", [self.tracks[int(select.values[0])]], 0
                        ),
                        view=Selection(self.tracks[int(select.values[0])]),
                    )

                select = ui.Select(
                    placeholder="Выбрать один трек",
                    options=[
                        discord.SelectOption(label=t.label[:96], value=str(idx))
                        for idx, t in enumerate(
                            self.tracks[self.page * 10 : self.page * 10 + 10],
                            self.page * 10,
                        )
                    ],
                )
                select.callback = pick
                self.add_item(select)
        return listing(self.title, self.tracks, self.page)


async def pages(i, title, tracks, queue=False):
    v = Pages(title, tracks, queue)
    await reply(i, embed=v.render(), view=v if v.children else None)


class QueueView(View):
    def __init__(self, player, page=0):
        super().__init__(timeout=600)
        self.player = player
        q = player.queue
        last = max(0, (len(q.pending) - 1) // 10)
        self.page = min(last, max(0, page))
        self.embed = listing("Очередь", q.pending, self.page)
        self.embed.set_author(name="микродяхан    /    ОЧЕРЕДЬ")
        if q.current:
            self.embed.title = "▶  " + safe(q.current.title, 72)
            self.embed.description = (
                f"{safe(q.current.artist or q.current.source)}\n\n**Дальше**  ·  {len(q.pending)}\n"
                + (
                    self.embed.description
                    if q.pending
                    else "Выбери следующую песню через поиск."
                )
            )
        if last:
            self.add(
                "Назад", lambda i: self.turn(i, -1), "◀️", row=0, disabled=self.page == 0
            )
            self.add(
                "Дальше",
                lambda i: self.turn(i, 1),
                "▶️",
                row=0,
                disabled=self.page == last,
            )
        self.add("Обновить", lambda i: self.turn(i, 0), "🔄", row=0)
        self.add(
            None,
            self.shuffle,
            "🔀",
            discord.ButtonStyle.primary,
            row=1,
            disabled=len(q.pending) < 2,
        )
        self.add("Поиск", search, "🔍", row=1)
        self.add("Библиотека", open_library, "🎵", row=1)

    async def turn(self, i, delta):
        view = QueueView(self.player, self.page + delta)
        await i.response.edit_message(embed=view.embed, view=view)

    async def shuffle(self, i):
        await i.response.defer()
        await self.player.control(voice_of(i.user), "shuffle")
        view = QueueView(self.player)
        await i.edit_original_response(embed=view.embed, view=view)


async def show_queue(i):
    view = QueueView(i.client.player(i.guild))
    await reply(i, embed=view.embed, view=view)


async def like(i, t):
    added = i.client.lib.like(i.user.id, t)
    await reply(
        i, ("❤️ В любимых · " if added else "Убрано из любимых · ") + safe(t.label)
    )


class Save(ui.Modal, title="Новый плейлист"):
    name = ui.Label(text="Название", component=ui.TextInput(max_length=60))

    def __init__(self, tracks):
        super().__init__(timeout=180)
        self.tracks = tracks

    async def on_submit(self, i):
        lib = i.client.lib
        name = self.name.component.value.strip()
        lib.create(i.user.id, name)
        n = lib.save(i.user.id, name, self.tracks)
        await reply(
            i,
            f"**{safe(name)}** · добавлено {n}\nНазначить редакторов можно через /editors.",
        )

    async def on_error(self, i, error):
        await report(i, error)


class SavePicker(View):
    def __init__(self, access, tracks, page=0):
        super().__init__(timeout=300)
        choices = list(access.choices().items())
        page = min(page, (len(choices) - 1) // 25)
        visible = choices[page * 25 : (page + 1) * 25]
        menu = ui.Select(
            placeholder="Выбери плейлист",
            row=0,
            options=[
                discord.SelectOption(
                    label=ref[1],
                    value=str(idx),
                    description="Личный"
                    if ref[0] == access.user
                    else f"Совместный · #{ref[0]}",
                    emoji="🎵" if ref[0] == access.user else "🤝",
                )
                for idx, (_, ref) in enumerate(visible)
            ],
        )

        async def choose(i):
            label, ref = visible[int(menu.values[0])]
            if (
                i.user.id != access.user
                or i.guild.id != access.guild
                or access.resolve(label) != ref
            ):
                raise Problem("Доступ изменился. Открой выбор заново.")
            count = access.save(label, tracks)
            await i.response.edit_message(
                content=f"**{safe(ref[1])}** · добавлено {count}"
                if count
                else "Уже в этом плейлисте.",
                view=None,
            )

        async def turn(i, delta):
            await i.response.edit_message(view=SavePicker(access, tracks, page + delta))

        menu.callback = choose
        self.add_item(menu)
        self.add(
            "Новый плейлист",
            lambda i: i.response.send_modal(Save(tracks)),
            "➕",
            discord.ButtonStyle.primary,
            row=1,
        )
        if len(choices) > 25:
            self.add("Назад", lambda i: turn(i, -1), row=1, disabled=not page)
            self.add(
                "Дальше",
                lambda i: turn(i, 1),
                row=1,
                disabled=(page + 1) * 25 >= len(choices),
            )


async def save_selection(i, tracks):
    access = i.client.lib.for_member(i.user.id, i.guild.id)
    await reply(
        i, f"Куда добавить треки · {len(tracks)}", view=SavePicker(access, tracks)
    )


class Selection(View):
    def __init__(self, t):
        super().__init__(timeout=300)

        async def play(i):
            await i.response.defer(ephemeral=True, thinking=True)
            await reply(
                i,
                await i.client.player(i.guild).enqueue(
                    voice_of(i.user), [t], i.channel
                ),
            )

        async def save(i):
            await save_selection(i, [t])

        self.add("В очередь", play, "➕", discord.ButtonStyle.success, 1)
        self.add("Лайк", lambda i: like(i, t), "❤️", row=1)
        self.add("В плейлист", save, "📁", row=1)
        if t.url:
            self.add_item(ui.Button(label=t.source, url=t.url, row=2))


class Results(Selection):
    def __init__(self, tracks, index=0):
        super().__init__(tracks[index])
        self.embed = listing("Выбери трек", tracks, 0)
        self.embed.add_field(name="Выбран", value=line(tracks[index]), inline=False)
        select = ui.Select(
            placeholder="Выбери трек",
            row=0,
            options=[
                discord.SelectOption(
                    label=f"{idx + 1}. {t.label[:88]}",
                    value=str(idx),
                    description=f"{t.source} · {duration(t.seconds)}",
                    default=idx == index,
                )
                for idx, t in enumerate(tracks)
            ],
        )

        async def choose(i):
            view = Results(tracks, int(select.values[0]))
            await i.response.edit_message(embed=view.embed, view=view)

        select.callback = choose
        self.add_item(select)


PALETTE = (MINT, 0x84E8BE, 0xFF9479, 0x7FCBFA)


def color_index(t):
    return sum(t.label.encode()) % len(PALETTE)


def card(p):
    t = playing(p)
    opening = bool(getattr(p, "opening", None))
    waiting = t.source == SEARCHING or opening
    paused = p.voice and p.voice.is_paused()
    pos = int(p.audio.elapsed) if p.audio else 0
    status = (
        "ОТКРЫВАЮ ПОТОК"
        if opening
        else "ИЩУ ЗАПИСЬ"
        if waiting
        else "ПАУЗА"
        if paused
        else "СЕЙЧАС ИГРАЕТ"
    )
    desc = f"**{safe(t.artist or t.source)}**"
    if opening:
        desc += (
            "\n\nПодключаю YouTube Music. Можно пропустить трек или остановить очередь."
        )
    elif waiting:
        desc += "\n\nПроверяю каталоги. Можно перемешать очередь или пропустить трек."
    else:
        n = min(17, int(18 * pos / t.seconds)) if t.seconds else 0
        bar = "━" * n + "●" + "─" * (17 - n)
        desc += (
            f"\n\n`{duration(pos) if pos else '0:00'}  {bar}  {duration(t.seconds)}`"
        )
    embed = panel(
        safe(t.title, 120),
        status,
        desc,
        0xFFBA74 if paused else PALETTE[color_index(t)],
    )
    if t.url:
        embed.url = t.url
    if p.queue.pending:
        upnext = "\n".join(
            f"`{k:02}`  **{safe(next_track.title, 38)}**  ·  {safe(next_track.artist or next_track.source, 26)}"
            for k, next_track in enumerate(p.queue.pending[:3], 1)
        )
        embed.add_field(
            name=f"Дальше  ·  {len(p.queue.pending)}", value=upnext, inline=False
        )
    return embed.set_footer(text=f"{t.source}    •    Громкость {p.volume}%")


class Controls(View):
    def __init__(self, p):
        super().__init__(timeout=3600)
        seq = p.generation
        waiting = playing(p).source == SEARCHING or bool(getattr(p, "opening", None))
        paused = p.voice and p.voice.is_paused()

        async def run(i, action):
            if seq != p.generation:
                raise Problem("Трек сменился. Открой /now.")
            if action == "like":
                return await like(i, playing(p))
            if action == "save":
                return await save_selection(i, [playing(p)])
            await i.response.defer()
            result = await p.control(voice_of(i.user), action, expected=seq)
            if i.message and i.message.flags.ephemeral:
                if p.queue.current:
                    await i.edit_original_response(**player_panel(p, i.message))
                else:
                    await i.edit_original_response(
                        content=result, embed=None, view=None, attachments=[]
                    )

        self.add(
            "Продолжить" if paused else "Пауза",
            lambda i: run(i, "pause"),
            "▶️" if paused else "⏸️",
            discord.ButtonStyle.primary,
            row=0,
            disabled=waiting,
        )
        self.add("Дальше", lambda i: run(i, "skip"), "⏭️", row=0)
        self.add(
            None,
            lambda i: run(i, "shuffle"),
            "🔀",
            row=0,
            disabled=len(p.queue.pending) < 2,
        )
        self.add(
            None,
            lambda i: run(i, "repeat"),
            "🔂" if p.queue.repeat == "one" else "🔁",
            discord.ButtonStyle.success
            if p.queue.repeat != "off"
            else discord.ButtonStyle.secondary,
            row=0,
        )
        self.add("Лайк", lambda i: run(i, "like"), "❤️", row=1, disabled=waiting)
        self.add("В плейлист", lambda i: run(i, "save"), "➕", row=1, disabled=waiting)
        self.add("Очередь", show_queue, "🎧", row=1)
        self.add("Стоп", lambda i: run(i, "stop"), "⏹️", row=1)
        self.add("Поиск", search, "🔍", row=2)
        self.add("Библиотека", open_library, "🎵", row=2)


def player_panel(p, message=None):
    embed = card(p)
    args = {"embed": embed, "view": Controls(p)}
    t = playing(p)
    image = getattr(p, "cover_file", None)
    if image and (
        not hasattr(p.text, "permissions_for")
        or p.text.permissions_for(p.guild.me).attach_files
    ):
        filename, data = image
        embed.set_thumbnail(url="attachment://" + filename)
        if message is None:
            args["file"] = discord.File(BytesIO(data), filename=filename)
        elif not any(a.filename == filename for a in message.attachments):
            args["attachments"] = [discord.File(BytesIO(data), filename=filename)]
    else:
        if url := cover_url(t.cover):
            embed.set_thumbnail(url=url)
        if message and message.attachments:
            args["attachments"] = []
    return args


class Layout(ui.LayoutView):
    async def on_error(self, i, error, item):
        await report(i, error)


FeedView = Layout


def tap(fn, emoji=None, label=None, style=discord.ButtonStyle.secondary, **kw):
    button = ui.Button(label=label, emoji=emoji, style=style, **kw)
    button.callback = fn
    return button


async def feed_panel(p, message=None):
    """Spotify-style card: one rendered image and real controls in one message."""
    view = Layout(timeout=3600)
    args = {"view": view}
    track = p.queue.current
    if not track:
        view.add_item(
            ui.Container(
                ui.TextDisplay("### Очередь закончилась\n-# Найди что-нибудь ещё"),
                ui.ActionRow(
                    tap(search, icon("search"), "Поиск"),
                    tap(open_library, icon("library"), "Библиотека"),
                ),
            )
        )
        if message:
            args["attachments"] = []
        return args
    seq = p.generation
    waiting = track.source == SEARCHING or bool(p.opening)
    paused = bool(p.voice and p.voice.is_paused())
    remaining = len(p.queue.pending)
    loop = p.queue.repeat

    def control(action, emoji=None, *, label=None, disabled=False, active=False):
        async def hit(i):
            if action == "activity":
                return await i.client.tree.get_command("activity").callback(i)
            if action == "more":
                return await reply(i, **player_panel(p))
            await i.response.defer()
            await p.control(voice_of(i.user), action, expected=seq)

        return tap(
            hit,
            emoji,
            label,
            discord.ButtonStyle.success if active else discord.ButtonStyle.secondary,
            disabled=disabled,
        )

    transport = ui.ActionRow(
        control("shuffle", icon("shuffle"), disabled=remaining < 2),
        control("previous", icon("previous"), disabled=waiting),
        control("pause", icon("play" if paused else "pause"), disabled=waiting),
        control("skip", icon("next")),
        control(
            "repeat",
            icon("repeat_one" if loop == "one" else "repeat"),
            active=loop != "off",
        ),
    )
    extras = ui.ActionRow(
        tap(search, icon("search"), "Поиск"),
        tap(open_queue, icon("queue"), "Очередь" + (f" · {remaining}" if remaining else "")),
    )
    if getattr(p, "interactive", False):
        extras.add_item(control("activity", label="Открыть"))
    else:
        extras.add_item(control("more", icon("more")))
    can_upload = (
        not hasattr(p.text, "permissions_for")
        or p.text.permissions_for(p.guild.me).attach_files
    )
    frame = None
    if can_upload:
        try:
            frame = await p.deck.render(p)
        except (OSError, ValueError, TimeoutError) as exc:
            logging.getLogger(__name__).warning(
                "Экран плеера недоступен (%s).", type(exc).__name__
            )
    color = None
    if frame:
        filename, raw, alt, color = frame
        media = "attachment://" + filename
        retained = (
            next((x for x in message.attachments if x.filename == filename), None)
            if message
            else None
        )
        if retained:
            media = retained.url
        else:
            file = discord.File(BytesIO(raw), filename=filename, description=alt)
            if message:
                args["attachments"] = [file]
            else:
                args["file"] = file
        display = ui.MediaGallery(discord.MediaGalleryItem(media, description=alt))
    else:
        pos = int(p.audio.elapsed) if p.audio else 0
        display = ui.TextDisplay(
            f"## {safe(track.title, 120)}\n{safe(track.artist or track.source, 80)}\n"
            f"-# {duration(pos) if pos else '0:00'} / {duration(track.seconds)}"
        )
        if message and message.attachments:
            args["attachments"] = []
    view.add_item(ui.Container(display, transport, extras, accent_colour=color))
    return args


async def notify(p, warning=None):
    if not p.text:
        return
    try:
        if warning:
            await p.text.send(
                warning,
                delete_after=180 if "/telegram" in warning else 15,
                suppress_embeds=True,
            )
            return
        if not p.queue.current:
            if p.message:
                await p.message.edit(**await feed_panel(p, p.message))
            p.message = None
            return

        async def display(message=None):
            if getattr(p, "deck", None) is None:
                return player_panel(p, message)
            return await feed_panel(p, message)

        if p.message:
            try:
                p.message = await p.message.edit(**await display(p.message))
                return
            except discord.NotFound:
                p.message = None
        p.message = await p.text.send(**await display())
    except discord.HTTPException:
        p.message = None
        logging.getLogger(__name__).warning("Не удалось обновить панель Discord.")


class MixPages(Pages):
    """Предпросмотр подборки. В очередь попадают только доступные записи."""

    def __init__(self, name, tracks, subtitle=""):
        self.name = " ".join(name.split())[:60].strip()
        if self.name.casefold() == LIKES.casefold() or not self.name.isprintable():
            self.name = "Подборка Audius"
        self.subtitle = subtitle
        super().__init__(safe(self.name), tracks)

    async def save_mix(self, i):
        lib = i.client.lib
        uid = i.user.id
        name = self.name
        existing = set(lib.names(uid))
        unique = list({(t.source, t.key): t for t in self.tracks}.values())
        n = 2
        while name in existing:
            if lib.tracks(uid, name) == unique:
                return await reply(i, f"Уже в твоих плейлистах · {safe(name)}")
            suffix = f" ({n})"
            name = self.name[: 60 - len(suffix)] + suffix
            n += 1
        lib.create(uid, name)
        count = lib.save(uid, name, unique)
        await reply(
            i,
            f"Сохранено · **{safe(name)}** · {count} треков. Открыть через /playlist.",
        )

    def render(self):
        embed = super().render()
        embed.set_author(
            name="Audius  /  " + (self.subtitle or "Популярное за неделю")[:200]
        )
        self.add("Сохранить себе", self.save_mix, "📁", row=0)
        genres = ui.Select(
            row=2,
            placeholder="Ещё подборки по настроению и жанру",
            options=[
                discord.SelectOption(label=label, value=key)
                for label, key in [
                    ("Популярные плейлисты", "trending"),
                    ("Фонк", "phonk"),
                    ("Лоу-фай", "lofi"),
                    ("Хип-хоп", "hip hop"),
                    ("Для игры", "gaming"),
                    ("Вечеринка", "party"),
                    ("Хаус", "house"),
                    ("Техно", "techno"),
                    ("Спокойная музыка", "chill"),
                    ("Рок", "rock"),
                ]
            ],
        )

        async def explore(i):
            query = genres.values[0]
            await i.response.defer(ephemeral=True, thinking=True)
            await browse(i, "" if query == "trending" else query)

        genres.callback = explore
        self.add_item(genres)
        return embed


async def preview(i, mix=None):
    if mix:
        tracks = await i.client.catalog.mix_tracks(mix)
        caption = f"{mix.author} · показано {len(tracks)} из {mix.count}"
        v = MixPages(mix.name, tracks, caption)
    else:
        tracks = await i.client.catalog.chart()
        if not tracks:
            return await browse(i, "")
        v = MixPages("Топ недели", tracks)
    await reply(i, embed=v.render(), view=v)


async def browse(i, query):
    choices = await i.client.catalog.mixes(query)
    if not choices:
        raise Problem("Подборок не нашлось. Попробуй phonk, lofi или house.")
    if len(choices) == 1:
        return await preview(i, choices[0])
    v = View(timeout=300)
    select = ui.Select(
        placeholder="Открыть плейлист",
        options=[
            discord.SelectOption(
                label=m.name[:95],
                value=str(idx),
                description=f"{m.count} треков · {m.author[:70]}",
            )
            for idx, m in enumerate(choices)
        ],
    )

    async def open_list(click):
        choice = choices[int(select.values[0])]
        await click.response.defer(ephemeral=True, thinking=True)
        await preview(click, choice)

    select.callback = open_list
    v.add_item(select)
    body = "\n".join(
        f"**{safe(m.name, 70)}** · {safe(m.author, 40)} · {m.count}" for m in choices
    )
    title = "Audius  /  " + (safe(query, 50) if query else "Популярные плейлисты")
    await reply(
        i, embed=discord.Embed(title=title, description=body, color=MINT), view=v
    )


def artist_key(name):
    return " ".join(name.casefold().replace("ё", "е").split())


def artist_names(tracks):
    names = {}
    for t in tracks:
        if t.artist:
            names.setdefault(artist_key(t.artist), t.artist)
    return sorted(names.values(), key=artist_key)


PER_PAGE = 5


class LibraryView(Layout):
    """Снимок общей библиотеки в виде списка треков. Кнопка ▶ привязана к треку."""

    def __init__(self, tracks, page=0, artist="", artists=False):
        super().__init__(timeout=600)
        self.tracks = (
            [t for t in tracks if artist_key(t.artist) == artist_key(artist)]
            if artist
            else tracks
        )
        entries = artist_names(tracks) if artists else self.tracks
        if not tracks and not artist:
            self.add_item(
                ui.Container(
                    ui.TextDisplay(
                        "-# микродяхан · БИБЛИОТЕКА\n## Что включить?\n"
                        "Найди песню или вставь ссылку на публичный плейлист Spotify.\n"
                        "-# Чтобы собрать библиотеку, подключи /telegram и перешли боту музыку."
                    ),
                    ui.ActionRow(
                        tap(search, icon("search"), "Поиск", discord.ButtonStyle.primary),
                        tap(open_queue, icon("queue"), "Очередь"),
                    ),
                    accent_colour=MINT,
                )
            )
            return
        if not entries:
            raise Problem(
                "Исполнитель не найден. Выбери имя из подсказок /play artist."
            )
        count = len(entries)
        pages = (count + PER_PAGE - 1) // PER_PAGE
        page = max(0, min(page, pages - 1))
        title = "Артисты" if artists else safe(artist) if artist else "Общая библиотека"
        unit = "исполнителей" if artists else "треков"
        box = ui.Container(accent_colour=MINT)
        box.add_item(
            ui.TextDisplay(
                f"-# микродяхан · {'ИСПОЛНИТЕЛЬ' if artist else 'МУЗЫКА'}\n## {title}\n"
                f"-# {count} {unit}  ·  страница {page + 1} из {pages}"
            )
        )
        box.add_item(ui.Separator())

        async def change(i, target=0, name="", menu=False):
            v = LibraryView(tracks, target, name, menu)
            await i.response.edit_message(view=v)

        first = page * PER_PAGE
        for n, item in enumerate(entries[first : first + PER_PAGE], first + 1):
            if artists:
                total = sum(artist_key(t.artist) == artist_key(item) for t in tracks)
                box.add_item(
                    ui.Section(
                        ui.TextDisplay(
                            f"**{safe(item, 80)}**\n-# {total} "
                            + ("трек" if total == 1 else "треков")
                        ),
                        accessory=tap(
                            lambda i, name=item: change(i, name=name), icon("forward")
                        ),
                    )
                )
                continue

            async def choose(i, track=item):
                await i.response.defer(ephemeral=True, thinking=True)
                p = i.client.player(i.guild)
                await p.enqueue(voice_of(i.user), [track], i.channel)
                await reply(i, "В очереди · " + safe(track.label))

            meta = " · ".join(
                x
                for x in (
                    None if artist else safe(item.artist or "", 60) or None,
                    duration(item.seconds),
                )
                if x
            )
            box.add_item(
                ui.Section(
                    ui.TextDisplay(f"`{n:>2}`  **{safe(item.title, 70)}**\n-# {meta}"),
                    accessory=tap(choose, icon("play")),
                )
            )
        box.add_item(ui.Separator())
        nav = ui.ActionRow(
            tap(
                lambda i: change(i, page - 1, artist, artists),
                icon("back"),
                disabled=not page,
            ),
            tap(search, icon("search"), "Поиск", discord.ButtonStyle.primary),
        )
        if artists or artist:
            nav.add_item(tap(change, icon("library"), "Все треки"))
        else:
            nav.add_item(tap(open_queue, icon("queue"), "Очередь"))
        if not artists:
            nav.add_item(
                tap(
                    lambda i: change(i, menu=True),
                    icon("artist"),
                    "Артисты",
                    disabled=not any(t.artist for t in tracks),
                )
            )
        nav.add_item(
            tap(
                lambda i: change(i, page + 1, artist, artists),
                icon("forward"),
                disabled=page + 1 >= pages,
            )
        )
        box.add_item(nav)
        self.add_item(box)
