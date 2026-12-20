import asyncio
import hashlib
import logging
import os
import subprocess
import time
from collections import deque

import discord

from music import SEARCHING, Problem, Queue
from shared import FORMATS, SHARED
from transfer import playlist_queue
from youtube_music import YOUTUBE

MODES = {"off": "выкл.", "one": "трек", "all": "очередь"}


def embedded_art(path):
    """Copy the tagged image without decoding it or touching the audio file."""
    limit = 4 * 1024 * 1024
    try:
        data = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-loglevel",
                "error",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                FORMATS,
                "-i",
                path,
                "-map",
                "0:v:0",
                "-frames:v",
                "1",
                "-c:v",
                "copy",
                "-fs",
                str(limit),
                "-f",
                "image2pipe",
                "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=2,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    if len(data) > limit:
        return None
    for signature, ext in [(b"\xff\xd8\xff", "jpg"), (b"\x89PNG\r\n\x1a\n", "png")]:
        if data.startswith(signature):
            return "cover-" + hashlib.sha256(data).hexdigest()[:20] + "." + ext, data
    return None


class Audio(discord.PCMVolumeTransformer):
    def __init__(self, url, volume, offset=0):
        self.frames = 0
        self.offset = offset
        before = "-nostdin -protocol_whitelist "
        before += (
            "https,tls,tcp,crypto -rw_timeout 15000000"
            if url.startswith("https://")
            else "file -format_whitelist " + FORMATS
        )
        if offset:
            before += f" -ss {int(offset)}"
        with open(os.devnull, "wb") as sink:
            pcm = discord.FFmpegPCMAudio(
                url, before_options=before, options="-vn -sn -dn", stderr=sink
            )
        super().__init__(pcm, volume / 100)

    def read(self):
        data = super().read()
        if data:
            self.frames += 1
        return data

    @property
    def elapsed(self):
        return self.offset + self.frames // 50


class Player:
    def __init__(self, guild, catalog, notify):
        self.deck = None
        self.history = deque(maxlen=50)
        self.interactive = False
        self.guild = guild
        self.catalog = catalog
        self.notify = notify
        self.queue = Queue()
        self.lock = asyncio.Lock()
        self.generation = 0
        self.opening = None
        self.last_source_notice = -float("inf")
        self.audio = None
        self.cover_file = None
        self.volume = 75
        self.text = None
        self.idle = time.monotonic()
        self.empty = None
        self.message = None
        self.worker = None

    @property
    def voice(self):
        return self.guild.voice_client

    def check(self, channel):
        if not channel:
            raise Problem("Сначала зайди в голосовой канал Discord.")
        if self.voice and self.voice.channel != channel:
            raise Problem("Зайди в тот же голосовой канал, что и бот.")

    async def enqueue(self, channel, tracks, text):
        async with self.lock:
            self.check(channel)
            if not tracks:
                raise Problem("Здесь пока нет треков.")
            if any(
                t.source == SHARED and not t.key.startswith(f"{self.guild.id}-")
                for t in tracks
            ):
                raise Problem(
                    "В списке есть музыка другого сервера. Выбери трек этого сервера."
                )
            if not self.voice:
                await channel.connect(self_deaf=True, timeout=20)
            if not self.voice.is_connected():
                raise Problem("Голосовой канал переподключается. Попробуй ещё раз.")
            unresolved = [(t.artist, t.title) for t in tracks if t.source == SEARCHING]
            if unresolved and getattr(self.catalog, "shelf", None):
                library = self.catalog.shelf.find(self.guild.id, "", limit=-1)
                refreshed = iter(playlist_queue(library, unresolved))
                tracks = [
                    next(refreshed) if t.source == SEARCHING else t for t in tracks
                ]
            self.queue.add(tracks)
            if any(t.source == SEARCHING for t in tracks) and (
                not self.worker or self.worker.done()
            ):
                self.worker = asyncio.create_task(self.resolve_pending(self.queue))
            if text and not self.queue.current:
                self.text = text
            if not self.queue.current:
                await self.advance("end")
                if not self.queue.current:
                    raise Problem("Не удалось запустить аудио. Выбери другой трек.")
            else:
                await self.notify(self)
            return f"Добавлено треков: {len(tracks)}."

    def cancel(self):
        if self.opening:
            self.opening.cancel()
            self.opening = None
        self.generation += 1
        if self.voice and self.audio:
            self.voice.stop()
        self.audio = None
        self.cover_file = None

    def start(self, url, offset):
        self.generation += 1
        seq = self.generation
        loop = asyncio.get_running_loop()
        audio = Audio(url, self.volume, offset)

        def finished(error):
            if not loop.is_closed():
                loop.call_soon_threadsafe(
                    asyncio.create_task, self.finished(seq, error or not audio.frames)
                )

        try:
            self.voice.play(audio, after=finished)
        except Exception:
            audio.cleanup()
            raise
        self.audio = audio

    async def open_youtube(self, seq, track, offset, *, failed=False):
        reason = "YouTube Music не отдал звук."
        if not failed:
            try:
                url = await self.catalog.stream(
                    track, guild_id=getattr(self.guild, "id", None)
                )
                async with self.lock:
                    if seq != self.generation:
                        return
                    self.start(url, offset)
                    self.opening = None
                    await self.notify(self)
                return
            except Problem as exc:
                reason = str(exc)
            except (OSError, ValueError, discord.DiscordException):
                pass
        alternative = await self.catalog.lookup(
            track.artist, track.title, include_youtube=False
        )
        async with self.lock:
            if seq != self.generation:
                return
            if time.monotonic() - self.last_source_notice >= 60:
                self.last_source_notice = time.monotonic()
                if alternative:
                    message = (
                        f"{reason} Есть совпадение в каталоге «{alternative.source}»."
                    )
                else:
                    name = discord.utils.escape_markdown(
                        track.label[:110], ignore_links=False
                    )
                    target = f"[{name}]({track.url})" if track.url else name
                    message = f"{reason} Другой записи нет. Пропускаю {target}. Можно добавить файл через /telegram."
                await self.notify(self, message)
            self.opening = None
            if alternative:
                self.queue.current = alternative
                await self.advance("seek", offset)
            else:
                await self.advance("error")

    async def finished(self, seq, error):
        async with self.lock:
            if seq != self.generation:
                return
            no_frames = not self.audio or not self.audio.frames
            self.audio = None
            if not self.voice or not self.voice.is_connected():
                self.reset()
                await self.notify(self)
                return
            if (
                error
                and no_frames
                and self.queue.current
                and self.queue.current.source == YOUTUBE
            ):
                self.opening = asyncio.create_task(
                    self.open_youtube(seq, self.queue.current, 0, failed=True)
                )
                return
            if error:
                await self.notify(self, "Не удалось прочитать аудио. Пропускаю трек.")
            await self.advance("error" if error else "end")

    async def advance(self, reason, offset=0):
        # Вызывается только под lock. Устаревший callback после stop игнорируется.
        self.cancel()
        if reason != "seek":
            current = self.queue.current
            if (
                reason in ("skip", "end")
                and current
                and current.source != SEARCHING
                and not (self.queue.repeat == "one" and reason == "end")
            ):
                self.history.append(current)
            self.queue.advance(reason)
            if not self.queue.current:
                self.history.clear()
        failed = 0
        while self.queue.current:
            if self.queue.current.source == SEARCHING:
                break
            if self.queue.current.source == YOUTUBE:
                self.opening = asyncio.create_task(
                    self.open_youtube(self.generation, self.queue.current, offset)
                )
                break
            try:
                url = await self.catalog.stream(
                    self.queue.current, guild_id=getattr(self.guild, "id", None)
                )
                self.start(url, offset)
                if self.queue.current.source in (SHARED, "Файлы"):
                    self.cover_file = await asyncio.to_thread(embedded_art, url)
                break
            except Exception as exc:  # noqa: BLE001 — изолируем сбои внешних сервисов
                failed += 1
                logging.getLogger(__name__).info(
                    "Пропуск трека (%s)", type(exc).__name__
                )
                self.queue.advance("error")
                offset = 0
        if failed:
            await self.notify(self, f"Недоступных треков пропущено: {failed}.")
        self.idle = time.monotonic()
        await self.notify(self)

    async def resolve_pending(self, q):
        # Во время сетевых запросов очередь свободна для перемешивания и удаления.
        skipped = 0
        missing = []
        while self.queue is q:
            targets = {}
            for t in (q.current, *q.pending):
                if t and t.source == SEARCHING:
                    targets.setdefault(t.key, t)
                    if t is q.current or len(targets) == 3:
                        break
            if not targets:
                self.worker = None
                if skipped:
                    preview = "\n".join(
                        "• "
                        + discord.utils.escape_markdown(
                            " ".join(t.label.split())[:72], ignore_links=False
                        )
                        for t in missing[:6]
                    )
                    more = f"\nЕщё {skipped - 6}" if skipped > 6 else ""
                    await self.notify(
                        self,
                        f"**Без совпадений · {skipped}**\n{preview}{more}\nПерешли аудиофайлы через /telegram и запусти плейлист снова.",
                    )
                return
            results = await asyncio.gather(
                *(
                    self.catalog.lookup(
                        t.artist, t.title, guild_id=getattr(self.guild, "id", None)
                    )
                    for t in targets.values()
                ),
                return_exceptions=True,
            )
            async with self.lock:
                if self.queue is not q:
                    return
                matches = {
                    t: None if isinstance(r, BaseException) else r
                    for t, r in zip(targets.values(), results)
                }
                # Перечитываем живую очередь после поиска, сохраняя перемещения и удаления.
                for t in (q.current, *q.pending):
                    if len(missing) >= 6:
                        break
                    if t and t in matches and not matches[t]:
                        missing.append(t)
                resolved = [matches.get(t, t) for t in q.pending]
                skipped += resolved.count(None)
                q.pending[:] = [t for t in resolved if t is not None]
                if q.current in matches:
                    result = matches[q.current]
                    if result:
                        q.current = result
                        await self.advance("seek")
                    else:
                        skipped += 1
                        await self.advance("error")
            await asyncio.sleep(0.5)

    def reset(self):
        self.history.clear()
        if self.deck:
            self.deck.close()
        if self.worker:
            self.worker.cancel()
            self.worker = None
        self.cancel()
        self.queue = Queue()
        self.idle = time.monotonic()
        self.empty = None

    async def leave(self):
        self.reset()
        if self.voice:
            await self.voice.disconnect(force=True)
        await self.notify(self)
        self.text = None

    async def maintain(self):
        if self.lock.locked():
            return
        async with self.lock:
            if not self.voice:
                if self.queue.current:
                    self.reset()
                    await self.notify(self)
                return
            now = time.monotonic()
            if self.voice.channel and any(
                not m.bot for m in self.voice.channel.members
            ):
                self.empty = None
            elif self.empty is None:
                self.empty = now
            if (self.empty and now - self.empty >= 60) or (
                not self.queue.current and now - self.idle >= 120
            ):
                await self.leave()
            elif self.queue.current and not self.voice.is_paused():
                await self.notify(self)

    async def control(self, channel, action, *args, expected=None):
        async with self.lock:
            self.check(channel)
            if expected is not None and expected != self.generation:
                raise Problem("Трек сменился. Открой /now.")
            q = self.queue
            if action == "leave":
                await self.leave()
                return "Вышел из канала."
            if not q.current or not self.voice:
                raise Problem("Сейчас тихо. Начни с /play.")
            if (q.current.source == SEARCHING or self.opening) and action in (
                "pause",
                "seek",
            ):
                raise Problem("Ищу запись. Можно пропустить её через /skip.")
            if action == "previous":
                if self.history:
                    last = self.history[-1]
                    cycling = q.repeat == "all" and q.pending and q.pending[-1] is last
                    if not cycling and len(q.pending) >= 499:
                        raise Problem("В очереди нет места. Убери одну песню.")
                    if cycling:
                        q.pending.pop()
                    q.pending.insert(0, q.current)
                    q.current = self.history.pop()
                await self.advance("seek", 0)
                return "С начала."
            if action == "skip":
                await self.advance("skip")
                return "Трек пропущен."
            if action == "seek":
                if args[0] < 0 or (q.current.seconds and args[0] >= q.current.seconds):
                    raise Problem("Позиция за пределами трека.")
                await self.advance("seek", args[0])
                return "Перемотано."
            if action == "stop":
                self.reset()
                result = "Воспроизведение остановлено. Очередь очищена."
            elif action == "pause":
                if self.voice.is_paused():
                    self.voice.resume()
                    result = "Играет."
                else:
                    self.voice.pause()
                    result = "Пауза."
            elif action == "shuffle":
                if len(q.pending) < 2:
                    raise Problem(
                        "Для перемешивания нужны минимум два следующих трека."
                    )
                q.shuffle()
                result = "Очередь перемешана."
            elif action == "repeat":
                q.repeat = (
                    args[0]
                    if args
                    else {"off": "one", "one": "all", "all": "off"}[q.repeat]
                )
                result = ("🔂 " if q.repeat == "one" else "🔁 ") + MODES[q.repeat]
            elif action == "volume":
                self.volume = args[0]
                if self.audio:
                    self.audio.volume = self.volume / 100
                result = f"Громкость · {self.volume}%"
            elif action == "clear":
                q.pending.clear()
                q.repeat = "off"
                result = "Следующие треки удалены."
            elif action == "remove":
                result = "Удалено · " + q.remove(args[0]).label[:130]
            elif action == "move":
                q.move(*args)
                result = "Порядок изменён."
            else:
                raise Problem("Неизвестная команда.")
            await self.notify(self)
            return result
