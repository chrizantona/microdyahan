"""Очередь Telegram. Храним минимум данных для повторного getFile при перезапуске."""

import json
import secrets
import time


class Inbox:
    def __init__(self, db, bot_id):
        self.db = db
        self.bot_id = bot_id
        db.execute("""CREATE TABLE IF NOT EXISTS pending_audio(
            bot TEXT, seq INTEGER, chat INTEGER, owner INTEGER, guild INTEGER,
            received REAL, metadata TEXT, PRIMARY KEY(bot,seq))""")

        db.execute("""CREATE TABLE IF NOT EXISTS drafts(
            id TEXT PRIMARY KEY, bot TEXT, chat INTEGER, owner INTEGER, guild INTEGER,
            created REAL, files TEXT, destination TEXT)""")

        db.execute("""CREATE TRIGGER IF NOT EXISTS clear_pending_on_unlink
            AFTER DELETE ON telegram BEGIN
                DELETE FROM pending_audio WHERE chat=OLD.chat AND owner=OLD.owner AND guild=OLD.guild;
                DELETE FROM drafts WHERE chat=OLD.chat AND owner=OLD.owner AND guild=OLD.guild;
            END""")

    def stage(self, chat, link, files, rows=()):
        key = secrets.token_hex(8)
        with self.db:
            self.db.execute(
                "INSERT INTO drafts VALUES(?,?,?,?,?,?,?,NULL)",
                (key, self.bot_id, chat, *link, time.time(), json.dumps(files)),
            )
            self.db.executemany(
                "DELETE FROM pending_audio WHERE bot=? AND seq=?",
                [(self.bot_id, seq) for seq, _ in rows],
            )
        return key

    def drafts(self, chat, link):
        with self.db:
            self.db.execute(
                "DELETE FROM drafts WHERE destination IS NULL AND created<?",
                (time.time() - 86400,),
            )
        return [
            (key, json.loads(files))
            for key, files in self.db.execute(
                "SELECT id,files FROM drafts WHERE bot=? AND chat=? AND owner=? AND guild=? AND destination IS NULL ORDER BY created",
                (self.bot_id, chat, *link),
            )
        ]

    def decide(self, key, chat, link, destination):
        match = " WHERE id=? AND bot=? AND chat=? AND owner=? AND guild=? AND destination IS NULL AND created>?"
        values = (key, self.bot_id, chat, *link, time.time() - 86400)
        with self.db:
            if destination is None:
                result = self.db.execute("DELETE FROM drafts" + match, values)
            else:
                result = self.db.execute(
                    "UPDATE drafts SET destination=?" + match,
                    (json.dumps(destination), *values),
                )
        return result.rowcount == 1

    def approved(self):
        row = self.db.execute(
            "SELECT id,chat,owner,guild,files,destination FROM drafts WHERE bot=? AND destination IS NOT NULL ORDER BY rowid LIMIT 1",
            (self.bot_id,),
        ).fetchone()
        if row:
            key, chat, owner, guild, files, dest = row
            return key, chat, (owner, guild), json.loads(files), json.loads(dest)

    def done(self, key):
        with self.db:
            self.db.execute(
                "DELETE FROM drafts WHERE id=? AND bot=?", (key, self.bot_id)
            )

    def add(self, seq, chat, link, info):
        fields = ("file_id", "file_size", "performer", "title", "file_name")
        metadata = json.dumps(
            {k: info[k] for k in fields if k in info}, ensure_ascii=False
        )
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO pending_audio VALUES (?,?,?,?,?,?,?)",
                (self.bot_id, seq, chat, *link, time.time(), metadata),
            )

    def ready(self, quiet=2):
        # Telegram может разнести одну пересылку по разным ответам getUpdates
        # и прислать отдельные файлы без media_group_id.
        group = self.db.execute(
            """SELECT chat,owner,guild FROM pending_audio
            WHERE bot=? GROUP BY chat,owner,guild HAVING max(received)<=?
            ORDER BY min(received) LIMIT 1""",
            (self.bot_id, time.time() - quiet),
        ).fetchone()
        if not group:
            return None
        chat, owner, guild = group
        rows = self.db.execute(
            """SELECT seq,metadata FROM pending_audio
            WHERE bot=? AND chat=? AND owner=? AND guild=? ORDER BY rowid""",
            (self.bot_id, *group),
        ).fetchall()
        return (
            chat,
            (owner, guild),
            [(seq, json.loads(metadata)) for seq, metadata in rows],
        )

    def finish(self, rows):
        with self.db:
            self.db.executemany(
                "DELETE FROM pending_audio WHERE bot=? AND seq=?",
                [(self.bot_id, seq) for seq, _ in rows],
            )

    def waiting(self):
        return bool(
            self.db.execute(
                "SELECT 1 FROM pending_audio WHERE bot=? LIMIT 1", (self.bot_id,)
            ).fetchone()
        )
