"""Пересылка аудио и пульт Discord в личных сообщениях Telegram."""

import asyncio
import logging
import time
from urllib.parse import quote

import aiohttp
import discord

from inbox import Inbox
from interface import voice_of
from music import LIKES, Problem
from shared import MAX_BYTES
from tgmenu import Menus, Panel
from transfer import playlist_queue, spotify_ref

HELP = """микродяхан · музыка в Discord

Перешли один трек или сразу пачку. Выбери библиотеку или плейлист. Все опубликованные песни доступны серверу. До 20 МБ на файл.

Пришли название песни или ссылку на трек или плейлист Spotify.
/inbox — ожидают подтверждения
/lists — открыть и изменить плейлисты
/create Имя · /listen Имя · /save Имя
/likes — любимые · /like — лайк
/queue · /pause · /skip · /shuffle · /stop
/unlink — отвязать аккаунт"""


class Remote:
    def __init__(self, bot, token):
        self.bot = bot
        self.base = f"https://api.telegram.org/bot{token}/"
        self.last = {}
        self.naming = {}
        self.menus = Menus()
        bot_id, _, _ = token.partition(":")
        self.inbox = Inbox(bot.lib.db, bot_id if bot_id.isdecimal() else "local")
        self.pending = asyncio.Event()
        self.authenticated = asyncio.Event()
        self.files = f"https://api.telegram.org/file/bot{token}/"

    async def api(self, method, **data):
        for attempt in range(3):
            async with self.bot.session.post(
                self.base + method, json=data, timeout=38
            ) as r:
                if r.status != 429 or attempt == 2:
                    r.raise_for_status()
                    return (await r.json())["result"]
                delay = (await r.json()).get("parameters", {}).get("retry_after", 3)
            await asyncio.sleep(delay)

    async def run(self):
        await self.bot.wait_until_ready()
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.process_files())
            await self.poll()

    async def send(self, chat, answer, edit=None):
        data = {"chat_id": chat, "link_preview_options": {"is_disabled": True}}
        if isinstance(answer, Panel):
            data["reply_markup"] = {"inline_keyboard": answer.rows}
            answer = answer.text
        if edit is not None:
            data["message_id"] = edit
            data.setdefault("reply_markup", {"inline_keyboard": []})
        await self.api(
            "editMessageText" if edit is not None else "sendMessage",
            text=answer[:4000],
            **data,
        )

    async def process_files(self):
        await self.authenticated.wait()
        while True:
            self.pending.clear()
            try:
                ready = await self.publish_next()
                if ready:
                    chat, answer = ready
                else:
                    batch = self.inbox.ready()
                    if not batch:
                        if self.inbox.waiting():
                            await asyncio.sleep(0.25)
                        else:
                            await self.pending.wait()
                        continue
                    chat, link, rows = batch
                    try:
                        answer = await self.draft(
                            chat, link, [info for _, info in rows], rows
                        )
                    except Problem as exc:
                        self.inbox.finish(rows)
                        answer = str(exc)
                await self.send(chat, answer)
            except Exception as exc:  # noqa: BLE001
                logging.getLogger(__name__).warning(
                    "Сбой Telegram (%s)", type(exc).__name__
                )
                await asyncio.sleep(2)

    async def callback(self, q):
        message = q.get("message", {})
        target = message.get("chat", {})
        chat = target.get("id")
        if target.get("type") != "private" or q["from"]["id"] != chat:
            await self.api(
                "answerCallbackQuery",
                callback_query_id=q["id"],
                text="Открой личный чат с ботом.",
            )
            return
        await self.api("answerCallbackQuery", callback_query_id=q["id"])
        try:
            answer = await self.click(chat, q.get("data", ""))
        except Problem as exc:
            return await self.send(chat, str(exc))
        await self.send(chat, answer, message["message_id"])

    async def poll(self):
        offset = 0
        while True:
            try:
                if not self.bot.telegram_name:
                    profile = await self.api("getMe")
                    self.bot.telegram_name = profile["username"]
                    await self.bot.avatars.telegram(
                        self.bot.session, self.base, profile["id"]
                    )
                    logging.getLogger(__name__).info(
                        "Telegram подключён · @%s", self.bot.telegram_name
                    )
                self.authenticated.set()
                updates = await self.api(
                    "getUpdates",
                    offset=offset,
                    timeout=25,
                    allowed_updates=["message", "callback_query"],
                )
                for update in updates:
                    seq = update["update_id"]
                    if q := update.get("callback_query"):
                        offset = seq + 1
                        await self.callback(q)
                        continue
                    m = update.get("message", {})
                    if m.get("chat", {}).get("type") != "private" or (
                        "text" in m and time.time() - m["date"] > 180
                    ):
                        offset = seq + 1
                        continue
                    chat = m["chat"]["id"]
                    info = m.get("audio") or m.get("document")
                    link = self.bot.lib.linked(chat)
                    if info and link:
                        self.inbox.add(seq, chat, link, info)
                        self.pending.set()
                        offset = seq + 1
                        continue
                    offset = seq + 1
                    try:
                        answer = await self.receive(m)
                    except Problem as e:
                        answer = str(e)
                    except Exception as exc:  # noqa: BLE001 — изолируем сбои внешних сервисов
                        logging.getLogger(__name__).warning(
                            "Telegram: %s", type(exc).__name__
                        )
                        answer = "Ошибка. Проверь подключение к Discord."
                    if answer:
                        await self.send(chat, answer)
            except Exception as exc:  # noqa: BLE001 — изолируем сбои внешних сервисов
                logging.getLogger(__name__).warning(
                    "Telegram недоступен (%s). Повтор через 10 с.", type(exc).__name__
                )
                await asyncio.sleep(10)

    async def receive(self, message):
        if message.get("chat", {}).get("type") != "private":
            return None
        chat = message["chat"]["id"]
        info = message.get("audio") or message.get("document")
        if not info:
            if "text" in message:
                return await self.handle(chat, message["text"].strip())
            return "Перешли сам трек как музыку или аудиофайл."
        link = self.bot.lib.linked(chat)
        if not link:
            return "Сначала введи /telegram в Discord и привяжи аккаунт. Потом перешли трек ещё раз."
        return await self.draft(chat, link, [info])

    async def draft(self, chat, link, files, rows=()):
        if self.bot.lib.linked(chat) != link:
            raise Problem("Привязка изменилась.")
        guild = self.bot.get_guild(link[1])
        if not guild:
            raise Problem("Сервер недоступен.")
        await self.member(guild, link[0])
        if len(files) == 1 and files[0].get("file_size", 0) > MAX_BYTES:
            raise Problem("Telegram позволяет скачать до 20 МБ на трек.")
        key = self.inbox.stage(chat, link, files, rows)
        return self.preview(chat, link, key, files, guild.name)

    def preview(self, chat, link, key, files, name):
        lines = [f"🎧 {name}  ·  файлов {len(files)}", ""]
        for n, f in enumerate(files[:5], 1):
            title = f.get("title") or f.get("file_name") or "Аудио"
            lines.append(
                f"{n}. "
                + (" — ".join(x for x in [f.get("performer"), title] if x))[:100]
            )
        if len(files) > 5:
            lines.append(f"Ещё {len(files) - 5}")
        lines.append(
            "\nПосле публикации эти песни сможет слушать весь сервер. Можно также добавить их в плейлист. До подтверждения файлы не скачиваются."
        )
        return self.menus.show(
            chat,
            link,
            "\n".join(lines),
            [
                [("🎵 В библиотеку", "publish", key, "")],
                [("＋ В библиотеку и плейлист", "choose", key, 0)],
                [("Отмена", "cancel", key)],
            ],
        )

    async def click(self, chat, token):
        link = self.bot.lib.linked(chat)
        action, *args = self.menus.read(chat, link, token)
        uid, gid = link
        guild = self.bot.get_guild(gid)
        if not guild:
            raise Problem("Сервер недоступен.")
        member = await self.member(guild, uid)
        if self.bot.lib.linked(chat) != link:
            raise Problem("Привязка изменилась.")
        access = self.bot.lib.for_member(uid, gid)
        if action == "picktrack":
            return self.selection(chat, link, args[0][0].label, args[0])
        if action == "enqueue":
            channel = voice_of(member)
            return await self.bot.player(guild).enqueue(channel, args[0], channel)
        if action == "favorite":
            return (
                "❤️ В любимых"
                if self.bot.lib.like(uid, args[0])
                else "Убрано из любимых"
            )
        if action == "save":
            items, label, ref = args
            if access.resolve(label) != ref:
                raise Problem("Доступ изменился. Открой /lists.")
            count = access.save(label, items)
            return f"♫ {label} · добавлено {count}. Открой /lists."
        if action == "choose" and isinstance(args[0], tuple):
            return self.picker(chat, link, *args)
        if action == "new" and isinstance(args[0], tuple):
            self.naming[chat] = (link, args[0], time.monotonic() + 300)
            return "Напиши название нового плейлиста. Сохраню выбранные треки. Отмена — /cancel."
        if action in ("choose", "publish", "cancel", "preview", "new"):
            key = args[0]
            files = dict(self.inbox.drafts(chat, link)).get(key)
            if not files:
                raise Problem("Пачка уже обработана или устарела. Открой /inbox.")
            if action == "preview":
                return self.preview(chat, link, key, files, guild.name)
            if action == "choose":
                return self.picker(chat, link, key, args[1])
            if action == "new":
                self.naming[chat] = (link, key, time.monotonic() + 300)
                return "Напиши название нового плейлиста одним сообщением. Затем подтверди публикацию. Для отмены ввода — /cancel."
            if action == "cancel":
                self.inbox.decide(key, chat, link, None)
                return "Отменено. Файлы не загружены."
            target = args[1]
            if target and access.resolve(target) != args[2]:
                raise Problem("Доступ к плейлисту изменился. Открой /inbox.")
            if not self.inbox.decide(key, chat, link, [target, *args[2:]]):
                raise Problem("Пачка уже обработана.")
            self.pending.set()
            return f"Загружаю {len(files)} · {guild.name}" + (
                f" → {target}" if target else ""
            )
        if action == "inbox":
            return self.pending_menu(chat, link, guild)
        if action == "lists":
            return self.lists(chat, link, args[0])
        if action == "create":
            self.naming[chat] = (link, None, time.monotonic() + 300)
            return "Как назвать плейлист? Напиши название или /cancel."
        if action in ("detail", "remove", "confirm", "listen"):
            label, ref, *rest = args
            if access.resolve(label) != ref:
                raise Problem("Доступ изменился. Открой /lists.")
            if action == "detail":
                return self.detail(chat, link, label, ref, rest[0])
            tracks = access.tracks(label)
            if action == "listen":
                channel = voice_of(member)
                return await self.bot.player(guild).enqueue(channel, tracks, channel)
            n, t = rest
            if n > len(tracks) or tracks[n - 1] != t:
                raise Problem("Порядок изменился. Открой /lists заново.")
            page = (n - 1) // 6
            if action == "remove":
                return self.menus.show(
                    chat,
                    link,
                    f"Убрать «{t.label}» из «{label}»? В библиотеке трек останется.",
                    [
                        [
                            ("Да, убрать", "confirm", label, ref, n, t),
                            ("Назад", "detail", label, ref, page),
                        ]
                    ],
                )
            access.remove(label, n)
            return self.detail(chat, link, label, ref, page)
        raise Problem("Открой /lists заново.")

    def lists(self, chat, link, page=0):
        access = self.bot.lib.for_member(*link)
        choices = list(access.choices().items())
        rows = []
        for label, ref in choices[page * 8 : page * 8 + 8]:
            title = ("🤝 " if ref[0] != link[0] else "♫ ") + label
            rows.append(
                [
                    (
                        title + "  ·  " + str(len(access.tracks(label))),
                        "detail",
                        label,
                        ref,
                        0,
                    )
                ]
            )
        nav = []
        if page:
            nav.append(("‹ Назад", "lists", page - 1))
        if (page + 1) * 8 < len(choices):
            nav.append(("Ещё ›", "lists", page + 1))
        if nav:
            rows.append(nav)
        rows.append([("＋ Новый плейлист", "create")])
        return self.menus.show(
            chat,
            link,
            "Мои плейлисты\n🤝 Совместные списки · редакторов назначает владелец через /editors в Discord.",
            rows,
        )

    def detail(self, chat, link, label, ref, page=0):
        access = self.bot.lib.for_member(*link)
        tracks = access.tracks(label)
        page = min(max(0, (len(tracks) - 1) // 6), page)
        text = [f"♫ {label} · треков {len(tracks)}", ""]
        rows = []
        if tracks:
            rows.append([("▶ В очередь", "listen", label, ref)])
        else:
            text.append("Перешли аудиофайл или пришли название песни.")
        for n, t in enumerate(tracks[page * 6 : page * 6 + 6], page * 6 + 1):
            text.append(f"{n}. {t.label[:100]}")
            rows.append(
                [(f"− Убрать {n} · {t.title[:35]}", "remove", label, ref, n, t)]
            )
        nav = []
        if page:
            nav.append(("‹ Назад", "detail", label, ref, page - 1))
        if (page + 1) * 6 < len(tracks):
            nav.append(("Ещё ›", "detail", label, ref, page + 1))
        if nav:
            rows.append(nav)
        rows.append([("Все плейлисты", "lists", 0)])
        return self.menus.show(chat, link, "\n".join(text), rows)

    def pending_menu(self, chat, link, guild):
        drafts = self.inbox.drafts(chat, link)
        if not drafts:
            return "Нет ожидающих публикации файлов. Перешли музыку сюда."
        if len(drafts) == 1:
            return self.preview(chat, link, *drafts[0], guild.name)
        rows = []
        for key, files in drafts[:20]:
            title = files[0].get("title") or files[0].get("file_name") or "Трек"
            rows.append([(f"{len(files)} · {title}", "preview", key)])
        return self.menus.show(
            chat, link, "Ожидают подтверждения · " + str(len(drafts)), rows
        )

    def selection(self, chat, link, title, items, extra=""):
        rows = [
            [("▶ В очередь", "enqueue", items), ("＋ В плейлист", "choose", items, 0)]
        ]
        if len(items) == 1:
            rows.append([("❤️ Лайк", "favorite", items[0])])
        return self.menus.show(
            chat, link, f"♫ {title[:150]}\nТреков {len(items)}" + extra, rows
        )

    def picker(self, chat, link, key, page):
        upload = isinstance(key, str)
        access = self.bot.lib.for_member(*link)
        choices = list(access.choices().items())
        rows = []
        for label, ref in choices[page * 8 : page * 8 + 8]:
            title = ("🤝 " if ref[0] != link[0] else "♫ ") + label
            rows.append([(title, "publish" if upload else "save", key, label, ref)])
        nav = []
        if page:
            nav.append(("‹ Назад", "choose", key, page - 1))
        if (page + 1) * 8 < len(choices):
            nav.append(("Ещё ›", "choose", key, page + 1))
        if nav:
            rows.append(nav)
        rows.append([("＋ Новый плейлист", "new", key)])
        prompt = "Выбери плейлист."
        if upload:
            rows.append([("К пачке", "preview", key)])
            prompt += (
                " Нажатие опубликует песни в общей библиотеке и добавит в этот список."
            )
        return self.menus.show(chat, link, prompt + "\n🤝 Совместные плейлисты", rows)

    async def publish_next(self):
        batch = self.inbox.approved()
        if not batch:
            return None
        key, chat, link, files, dest = batch
        try:
            if dest[0] and self.bot.lib.for_member(*link).resolve(dest[0]) != tuple(
                dest[1]
            ):
                raise Problem("Доступ изменился. Перешли треки заново.")
            answer = await self.import_batch(chat, link, files, dest)
        except Problem as exc:
            answer = str(exc)
        self.inbox.done(key)
        return chat, answer

    async def import_batch(self, chat, link, files, dest=None):
        if self.bot.lib.linked(chat) != link:
            raise Problem("Привязка изменилась. Отправь треки заново.")
        uid, gid = link
        guild = self.bot.get_guild(gid)
        if not guild:
            raise Problem("Сервер недоступен. Повтори /telegram.")
        await self.member(guild, uid)
        added = duplicates = 0
        failures = []
        imported = []
        for number, info in enumerate(files, 1):
            if self.bot.lib.linked(chat) != link:
                raise Problem("Привязка изменилась. Оставшиеся файлы не загружены.")
            try:
                track, created = await self.save_file(chat, link, info)
            except Exception as exc:
                if not isinstance(exc, Problem):
                    logging.getLogger(__name__).warning(
                        "Сбой импорта: %s", type(exc).__name__
                    )
                reason = (
                    str(exc)
                    if isinstance(exc, Problem)
                    else "Не удалось обработать файл."
                )
                if len(files) == 1:
                    raise Problem(reason) from exc
                name = info.get("title") or info.get("file_name") or "Аудио"
                failures.append(f"{number}. {' '.join(name.split())[:90]} — {reason}")
                continue
            imported.append(track)
            if created:
                added += 1
            else:
                duplicates += 1
        extra = ""
        if dest and dest[0] and imported:
            try:
                access = self.bot.lib.for_member(uid, gid)
                if self.bot.lib.linked(chat) != link or access.resolve(
                    dest[0]
                ) != tuple(dest[1]):
                    raise Problem("Доступ изменился.")
                count = access.save(dest[0], imported)
                extra = f"\n♫ {dest[0]} · добавлено в плейлист {count}"
            except Problem as exc:
                extra = f"\nФайлы в библиотеке. Плейлист не изменён. {exc}"
        if len(files) == 1:
            status = "Добавлено" if created else "Уже в библиотеке"
            return f"{status} · {guild.name}\n{track.label}{extra}\nВ Discord открой /play."
        lines = [
            f"Обработано {len(files)} · {guild.name}",
            f"Добавлено {added}",
            f"Уже в библиотеке {duplicates}",
            f"Ошибок {len(failures)}",
        ]
        lines.extend(failures[:12])
        if len(failures) > 12:
            lines.append(f"Ещё ошибок — {len(failures) - 12}.")
        lines.append("Открой /library в Discord. Повторная пересылка не создаст копии.")
        return "\n".join(lines) + extra

    async def save_file(self, chat, link, info):
        _, gid = link
        try:
            data = await self.download(info)
        except (aiohttp.ClientError, TimeoutError, KeyError) as exc:
            raise Problem(
                "Telegram не отдал файл. Перешли аудио размером до 20 МБ ещё раз."
            ) from exc
        if self.bot.lib.linked(chat) != link:
            raise Problem("Привязка изменилась. Отправь трек заново.")
        try:
            track, created = await self.bot.catalog.shelf.store(gid, info, data)
        except OSError as exc:
            raise Problem(
                "Не удалось сохранить файл. Проверь свободное место на компьютере бота."
            ) from exc
        return track, created

    async def member(self, guild, uid):
        try:
            member = guild.get_member(uid) or await guild.fetch_member(uid)
        except discord.HTTPException as exc:
            raise Problem("Не удалось подтвердить участие в Discord-сервере.") from exc
        if not member:
            raise Problem("Нужно быть участником Discord-сервера.")
        return member

    async def download(self, info):
        if info.get("file_size", 0) > MAX_BYTES:
            raise Problem("Telegram позволяет боту скачать до 20 МБ на трек.")
        result = await self.api("getFile", file_id=info["file_id"])
        path = result["file_path"]
        if not path or any(x in ("", ".", "..") for x in path.split("/")):
            raise Problem("Некорректный путь файла.")
        data = bytearray()
        async with self.bot.session.get(
            self.files + quote(path, safe="/"), timeout=90, allow_redirects=False
        ) as response:
            response.raise_for_status()
            async for chunk in response.content.iter_chunked(65536):
                if len(data) + len(chunk) > MAX_BYTES:
                    raise Problem("Трек больше 20 МБ.")
                data.extend(chunk)
        return data

    async def handle(self, chat, text):
        cmd, _, arg = text.partition(" ")
        arg = arg.strip()
        lib = self.bot.lib
        if cmd == "/start" and arg:
            lib.pair(chat, arg)
            self.last.pop(chat, None)
            self.naming.pop(chat, None)
            self.menus.forget(chat)
        link = lib.linked(chat)
        if not link:
            return "Открой /telegram на сервере Discord → Открыть Telegram → Запустить. До привязки ничего не сохраняется."
        if cmd == "/help":
            return HELP
        uid, gid = link
        if cmd == "/unlink":
            lib.unlink(uid)
            self.last.pop(chat, None)
            self.naming.pop(chat, None)
            self.menus.forget(chat)
            return "Привязка удалена."
        guild = self.bot.get_guild(gid)
        if not guild:
            raise Problem("Сервер недоступен. Повтори /telegram в Discord.")
        member = await self.member(guild, uid)
        if lib.linked(chat) != link:
            raise Problem("Привязка изменилась.")
        channel = voice_of(member)
        access = lib.for_member(uid, gid)
        if cmd == "/start":
            return self.menus.show(
                chat,
                link,
                f"🎧 микродяхан · {getattr(guild, 'name', 'Discord')}\n\nПерешли аудиофайлы из Loadit. Сначала покажу список и спрошу, куда добавить песни. После подтверждения их услышит весь сервер.\n\nМожно прислать название, ссылку на трек или плейлист Spotify. Команды — /help.",
                [
                    [("♫ Плейлисты", "lists", 0), ("📥 Загрузки", "inbox")],
                    [("＋ Создать плейлист", "create")],
                ],
            )
        if cmd == "/cancel":
            self.naming.pop(chat, None)
            return "Ввод отменён. Неподтверждённые пачки доступны в /inbox."
        if cmd == "/inbox":
            return self.pending_menu(chat, link, guild)
        if cmd == "/lists":
            return self.lists(chat, link)
        if chat in self.naming and not cmd.startswith("/"):
            original, key, when = self.naming[chat]
            if original == link and when > time.monotonic():
                if isinstance(key, str) and key not in dict(
                    self.inbox.drafts(chat, link)
                ):
                    self.naming.pop(chat)
                    raise Problem("Пачка уже обработана.")
                lib.create(uid, text)
                self.naming.pop(chat)
                if isinstance(key, tuple):
                    access.save(text, key)
                    return self.detail(chat, link, text, (uid, text))
                if key:
                    return self.menus.show(
                        chat,
                        link,
                        "Плейлист создан. Опубликовать песни в общей библиотеке и добавить в него?",
                        [
                            [(text, "publish", key, text, (uid, text))],
                            [("Отмена", "cancel", key)],
                        ],
                    )
                return self.detail(chat, link, text, (uid, text))
            self.naming.pop(chat)
        p = self.bot.player(guild)
        if cmd == "/create":
            lib.create(uid, arg)
            return "Создано · " + arg
        if cmd == "/likes":
            items = lib.tracks(uid, LIKES)
            return (
                "\n".join(
                    f"{idx}. {track.label[:120]}"
                    for idx, track in enumerate(items[-20:], max(1, len(items) - 19))
                )
                or "Пока нет любимых треков."
            )
        if cmd in ("/add", "/like") and arg:
            when, items = self.last.get(chat, (0, []))
            if time.monotonic() - when > 300 or arg not in [
                str(i + 1) for i in range(len(items))
            ]:
                raise Problem("Пришли название заново и укажи номер результата.")
            track = items[int(arg) - 1]
            if cmd == "/add":
                return await p.enqueue(channel, [track], channel)
            return "❤️ В любимых" if lib.like(uid, track) else "Убрано из любимых"
        if cmd == "/listen":
            return await p.enqueue(channel, access.tracks(arg), channel)
        if cmd in ("/pause", "/skip", "/shuffle", "/stop"):
            return await p.control(channel, cmd[1:])
        if cmd in ("/queue", "/save", "/like"):
            p.check(channel)
            t = p.queue.current
            if not t:
                raise Problem("Сейчас ничего не играет.")
            if cmd == "/queue":
                return (
                    "▶ "
                    + t.label
                    + "\n"
                    + "\n".join(
                        f"{i}. {x.label[:140]}"
                        for i, x in enumerate(p.queue.pending[:10], 1)
                    )
                )
            if cmd == "/like":
                return "❤️ В любимых" if lib.like(uid, t) else "Убрано из любимых"
            return "Сохранено" if access.save(arg, [t]) else "Уже в плейлисте"
        if cmd.startswith("/"):
            return HELP
        if ref := spotify_ref(text):
            pid, kind = ref
            title, rows, limited = await self.bot.spotify.resolve_link(
                gid, pid, uid, kind
            )
            if not rows:
                raise Problem("Нет доступных песен.")
            items = tuple(
                playlist_queue(self.bot.catalog.shelf.find(gid, "", limit=-1), rows)
            )
            extra = "\nЗвук ищу при запуске. Совпадения есть не для всех песен."
            if limited:
                extra += "\nПубличный список может быть обрезан до 100 позиций."
            return self.selection(
                chat,
                link,
                title,
                items,
                extra + f"\nhttps://open.spotify.com/{kind}/{pid}",
            )
        tracks = await self.bot.catalog.search(text, guild_id=gid)
        self.last = {
            key: value
            for key, value in self.last.items()
            if time.monotonic() - value[0] < 300
        }
        self.last[chat] = (time.monotonic(), tracks)
        if not tracks:
            return "Ничего не нашлось. Попробуй другое название."
        if len(tracks) == 1:
            return self.selection(chat, link, tracks[0].label, tuple(tracks))
        return self.menus.show(
            chat,
            link,
            "Выбери песню · /add 1 в очередь · /like 1 в любимые",
            [[(f"{i}. {t.label}", "picktrack", (t,))] for i, t in enumerate(tracks, 1)],
        )
