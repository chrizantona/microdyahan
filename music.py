import json
import random
import re
import secrets
import sqlite3
import time
from dataclasses import asdict, dataclass, field

SEARCHING = "Поиск"


class Problem(Exception):
    """Сообщение, которое можно показать слушателю."""


@dataclass(frozen=True)
class Track:
    source: str
    key: str
    title: str
    artist: str
    seconds: int
    url: str = ""
    cover: str = field(default="", compare=False)

    @property
    def label(self):
        return f"{self.artist} — {self.title}" if self.artist else self.title


def cover_url(*urls):
    return next(
        (
            url
            for url in urls
            if isinstance(url, str)
            and len(url) <= 2048
            and re.fullmatch(r"https://[a-zA-Z0-9.-]+/[^\\\s]+", url)
        ),
        "",
    )


def main_credit(value):
    value = re.sub(
        r"\s+[\[(]\s*(?:feat\.?|ft\.?)\s+[^)\]]+[)\]]", "", value, flags=re.IGNORECASE
    )
    return re.sub(
        r"\s+(?:[\[(]\s*)?(?:feat\.?|ft\.?)\s+[^)\]]+[)\]]?\s*$",
        "",
        value,
        flags=re.IGNORECASE,
    ).strip()


class Queue:
    def __init__(self):
        self.current = None
        self.pending = []
        self.repeat = "off"

    def add(self, tracks):
        if len(self.pending) + len(tracks) + bool(self.current) > 500:
            raise Problem("В очереди помещается до 500 треков.")
        self.pending.extend(tracks)

    def advance(self, reason="end"):
        if self.current and reason != "error":
            if self.repeat == "one" and reason == "end":
                return self.current
            if self.repeat == "all":
                self.pending.append(self.current)
        self.current = self.pending.pop(0) if self.pending else None
        return self.current

    def remove(self, index):
        self.check(index)
        return self.pending.pop(index - 1)

    def check(self, index):
        if not 1 <= index <= len(self.pending):
            raise Problem("Такого номера нет. Проверь /queue.")

    def move(self, index, target):
        self.check(target)
        item = self.remove(index)
        self.pending.insert(target - 1, item)

    def shuffle(self):
        random.shuffle(self.pending)


LIKES = "Любимые"


class Library:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.codes = {}
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS lists(owner INTEGER,name TEXT,tracks TEXT,PRIMARY KEY(owner,name))"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS telegram(chat INTEGER PRIMARY KEY,owner INTEGER UNIQUE,guild INTEGER)"
        )

        self.db.execute("""CREATE TABLE IF NOT EXISTS editors(
            owner INTEGER, name TEXT, guild INTEGER, editor INTEGER,
            PRIMARY KEY(owner,name,guild,editor))""")

    def for_member(self, user, guild):
        return MemberLists(self, user, guild)

    def close(self):
        self.db.close()

    def names(self, user):
        return [
            row[0]
            for row in self.db.execute(
                "SELECT name FROM lists WHERE owner=? AND name<>? ORDER BY name",
                (user, LIKES),
            )
        ]

    def create(self, user, name):
        if (
            not name.strip()
            or name.strip() != name
            or len(name) > 60
            or not name.isprintable()
            or name.casefold() == LIKES.casefold()
        ):
            raise Problem(
                "Дай плейлисту другое имя от 1 до 60 символов без пробелов по краям."
            )
        with self.db:
            if not self.db.execute(
                "INSERT OR IGNORE INTO lists VALUES(?,?,'[]')", (user, name)
            ).rowcount:
                raise Problem("Такой плейлист уже есть.")

    def tracks(self, user, name):
        row = self.db.execute(
            "SELECT tracks FROM lists WHERE owner=? AND name=?", (user, name)
        ).fetchone()
        if row:
            return [Track(**t) for t in json.loads(row[0])]
        if name == LIKES:
            return []
        raise Problem("Не вижу такого плейлиста. Создай его через /create.")

    def _write(self, user, name, tracks):
        if len(tracks) > 500:
            raise Problem("Лимит плейлиста — 500 треков.")
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO lists VALUES(?,?,?)",
                (
                    user,
                    name,
                    json.dumps([asdict(t) for t in tracks], ensure_ascii=False),
                ),
            )

    def save(self, user, name, items):
        tracks = self.tracks(user, name)
        for (guild,) in self.db.execute(
            "SELECT DISTINCT guild FROM editors WHERE owner=? AND name=?", (user, name)
        ):
            if any(
                t.source == "Библиотека" and not t.key.startswith(f"{guild}-")
                for t in items
            ):
                raise Problem(
                    "Записи другого сервера нельзя добавлять в совместный плейлист."
                )
        seen = {(t.source, t.key) for t in tracks}
        count = len(tracks)
        for t in items:
            if (t.source, t.key) not in seen:
                tracks.append(t)
                seen.add((t.source, t.key))
        self._write(user, name, tracks)
        return len(tracks) - count

    def like(self, user, t):
        if self.save(user, LIKES, [t]):
            return True
        self._write(
            user,
            LIKES,
            [
                x
                for x in self.tracks(user, LIKES)
                if (x.source, x.key) != (t.source, t.key)
            ],
        )
        return False

    def remove(self, user, name, index):
        tracks = self.tracks(user, name)
        if not 1 <= index <= len(tracks):
            raise Problem("Такого номера в плейлисте нет.")
        item = tracks.pop(index - 1)
        self._write(user, name, tracks)
        return item

    def delete(self, user, name):
        if name == LIKES:
            raise Problem("Любимые удалить нельзя.")
        with self.db:
            if not self.db.execute(
                "DELETE FROM lists WHERE owner=? AND name=?", (user, name)
            ).rowcount:
                raise Problem("Плейлист не найден.")

            self.db.execute(
                "DELETE FROM editors WHERE owner=? AND name=?", (user, name)
            )

    def issue(self, user, guild):
        now = time.monotonic()
        self.codes = {
            k: v for k, v in self.codes.items() if v[0] != user and v[2] > now
        }
        code = secrets.token_hex(8)
        self.codes[code] = (user, guild, now + 300)
        return code

    def pair(self, chat, code):
        entry = self.codes.pop(code, None)
        if not entry or time.monotonic() >= entry[2]:
            raise Problem("Запроси новый код через /telegram в Discord.")
        if self.linked(chat) == entry[:2]:
            return
        with self.db:
            self.db.execute(
                "DELETE FROM telegram WHERE chat=? OR owner=?", (chat, entry[0])
            )
            self.db.execute("INSERT INTO telegram VALUES(?,?,?)", (chat, *entry[:2]))

    def linked(self, chat):
        return self.db.execute(
            "SELECT owner,guild FROM telegram WHERE chat=?", (chat,)
        ).fetchone()

    def unlink(self, user):
        self.codes = {k: v for k, v in self.codes.items() if v[0] != user}
        with self.db:
            self.db.execute("DELETE FROM telegram WHERE owner=?", (user,))


class MemberLists:
    """Личные списки и доступ к совместным спискам на текущем сервере."""

    def __init__(self, lib, user, guild):
        self.lib = lib
        self.user = user
        self.guild = guild

    def choices(self):
        names = {n: (self.user, n) for n in [LIKES, *self.lib.names(self.user)]}
        for owner, name in self.lib.db.execute(
            "SELECT owner,name FROM editors WHERE guild=? AND editor=? ORDER BY name,owner",
            (self.guild, self.user),
        ):
            label = f"{name} · #{owner}"
            while label in names:
                label = "+" + label
            names[label] = (owner, name)
        return names

    def names(self):
        return list(self.choices())

    def resolve(self, label):
        ref = self.choices().get(label)
        if not ref:
            raise Problem("Плейлист удалён или нет доступа. Открой /lists.")
        return ref

    def tracks(self, label):
        owner, name = self.resolve(label)
        return self.lib.tracks(owner, name)

    def save(self, label, items):
        owner, name = self.resolve(label)
        if owner != self.user and any(
            t.source == "Библиотека" and not t.key.startswith(f"{self.guild}-")
            for t in items
        ):
            raise Problem("В этом списке есть запись другого сервера.")
        return self.lib.save(owner, name, items)

    def remove(self, label, index):
        owner, name = self.resolve(label)
        return self.lib.remove(owner, name, index)

    def editors(self, name):
        if name == LIKES or name not in self.lib.names(self.user):
            raise Problem(
                "Только владелец обычного плейлиста может назначить редакторов."
            )
        return [
            r[0]
            for r in self.lib.db.execute(
                "SELECT editor FROM editors WHERE owner=? AND name=? AND guild=?",
                (self.user, name, self.guild),
            )
        ]

    def set_editors(self, name, users):
        self.editors(name)
        users = set(users) - {self.user}
        if len(users) > 25:
            raise Problem("Выбери до 25 редакторов.")
        if users and any(
            t.source == "Библиотека" and not t.key.startswith(f"{self.guild}-")
            for t in self.lib.tracks(self.user, name)
        ):
            raise Problem("Убери записи из библиотеки другого сервера.")
        ref = (self.user, name, self.guild)
        db = self.lib.db
        with db:
            db.execute("DELETE FROM editors WHERE owner=? AND name=? AND guild=?", ref)
            db.executemany(
                "INSERT INTO editors VALUES(?,?,?,?)", [(*ref, x) for x in users]
            )
