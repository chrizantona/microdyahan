"""Личные кнопки Telegram. В callback_data уходит только случайный идентификатор кнопки."""

import secrets
import time
from dataclasses import dataclass

from music import Problem


@dataclass
class Panel:
    text: str
    rows: list


class Menus:
    def __init__(self):
        self.items = {}

    def show(self, chat, link, text, rows):
        now = time.monotonic()
        if len(self.items) > 500:
            self.items = {k: v for k, v in self.items.items() if v[0] > now}
        buttons = []
        for row in rows:
            group = []
            for title, *action in row:
                key = secrets.token_urlsafe(12)
                self.items[key] = (now + 900, chat, link, action)
                group.append({"text": title[:60], "callback_data": key})
            buttons.append(group)
        return Panel(text, buttons)

    def forget(self, chat):
        self.items = {k: v for k, v in self.items.items() if v[1] != chat}

    def read(self, chat, link, key):
        item = self.items.get(key)
        if (
            not item
            or not link
            or item[0] < time.monotonic()
            or item[1:3] != (chat, link)
        ):
            raise Problem("Кнопка устарела. Открой /inbox или /lists.")
        return item[3]
