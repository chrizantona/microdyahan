"""Настройка музыкального бота в Терминале на Mac."""

import os
import sys
from getpass import getpass
from pathlib import Path

from dotenv import dotenv_values, set_key

DEST = Path(".env")


def current(key):
    return os.getenv(key, dotenv_values(DEST).get(key) or "")


def save(key, value):
    if not DEST.exists():
        DEST.write_bytes(Path(".env.example").read_bytes())
    DEST.chmod(0o600)
    set_key(DEST, key, value)


def configure():
    print("микродяхан  /  Discord")
    print(
        "Создай приложение в https://discord.com/developers/applications и добавь бота на сервер."
    )
    print("При подключении бот установит art/avatar.jpg в профилях Discord и Telegram.")
    existing = current("DISCORD_TOKEN")
    if os.getenv("DISCORD_TOKEN"):
        print("Использую токен Discord из переменной окружения.")
        token = ""
    else:
        hint = " или Enter, чтобы оставить прежний" if existing else ""
        token = getpass(f"Токен бота Discord{hint} (ввод скрыт) → ").strip()
        if (not token and not existing) or any(c.isspace() for c in token):
            raise SystemExit(
                "Токен пустой или содержит пробелы. Запусти Setup.command ещё раз."
            )
    old = current("DISCORD_GUILD_ID")
    server = input(
        f"ID сервера Discord (Enter оставит {old or 'глобальные команды'}) → "
    ).strip()
    if server and not (server.isascii() and server.isdecimal() and int(server) > 0):
        raise SystemExit("Нужен числовой ID сервера.")
    if server and server != old:
        save("YOUTUBE_ACCOUNT", "no")
        save("DISCORD_GUILD_ID", server)
    if token:
        save("DISCORD_TOKEN", token)


def telegram():
    print("микродяхан  /  Пересылка треков из Telegram")
    print("Создай бота в https://t.me/BotFather командой /newbot.")
    token = getpass(
        "Токен Telegram-бота (ввод скрыт, Enter пропустит, 0 отключит) → "
    ).strip()
    if not token:
        return
    if token == "0":
        save("TELEGRAM_TOKEN", "")
        return
    prefix, sep, secret = token.partition(":")
    if not (
        prefix.isdecimal()
        and sep
        and secret
        and all(c.isalnum() or c in "_-" for c in secret)
    ):
        raise SystemExit("Проверь токен от BotFather и открой Setup.command.")
    save("TELEGRAM_TOKEN", token)
    print("После запуска используй /telegram в Discord.")


def music_channel():
    print("микродяхан  /  Ссылки Spotify без команды")
    print(
        "Для /play достаточно нажать Enter. Для обычных сообщений включи Bot → Message Content Intent в Discord Developer Portal."
    )
    channel = input("ID текстового канала (Enter пропустит, 0 отключит) → ").strip()
    if not channel:
        return
    if not channel.isascii() or not channel.isdecimal():
        raise SystemExit("Нужен числовой ID канала. Открой Setup.command ещё раз.")
    save("DISCORD_MUSIC_CHANNEL_ID", channel if int(channel) else "")


def youtube():
    if current("YOUTUBE_MUSIC").lower() == "no":
        return
    guild = current("DISCORD_GUILD_ID")
    if not guild or not Path("data/youtube.cookies.txt").is_file():
        if current("YOUTUBE_ACCOUNT").lower() == "yes":
            save("YOUTUBE_ACCOUNT", "no")
        print("YouTube Music · публичный поиск. Сессия владельца не подключена.")
        return
    from music import Problem
    from youtube_music import YouTubeMusic

    try:
        YouTubeMusic(account_guild=int(guild)).account_args(int(guild))
    except (OSError, ValueError, Problem):
        save("YOUTUBE_ACCOUNT", "no")
        print(
            "Проверь ID сервера и права 600 на data/youtube.cookies.txt. Личная сессия отключена."
        )
        return
    state = "включено" if current("YOUTUBE_ACCOUNT").lower() == "yes" else "выключено"
    choice = (
        input(
            f"Разрешить серверу {guild} воспроизведение через твою сессию YouTube? (да / нет, Enter оставит «{state}») → "
        )
        .strip()
        .lower()
    )
    if choice in {"да", "yes", "нет", "no"}:
        save("YOUTUBE_ACCOUNT", "yes" if choice in {"да", "yes"} else "no")


def activity():
    print("микродяхан  /  Discord Activity")
    print("В Developer Portal открой своё приложение → OAuth2 → Client Secret.")
    server = current("DISCORD_GUILD_ID")
    if not server:
        server = input("ID сервера Discord → ").strip()
        if not server.isascii() or not server.isdecimal() or not int(server):
            raise SystemExit("Для Activity нужен числовой ID сервера.")
        save("DISCORD_GUILD_ID", server)
    secret = getpass(
        "Client Secret (ввод скрыт, Enter оставит прежний, 0 отключит) → "
    ).strip()
    if secret:
        if any(c.isspace() for c in secret) or secret == current("DISCORD_TOKEN"):
            raise SystemExit(
                "Нужен Client Secret со вкладки OAuth2. Токен бота сюда не подходит."
            )
        save("DISCORD_CLIENT_SECRET", "" if secret == "0" else secret)
    if current("DISCORD_CLIENT_SECRET"):
        print(
            "Открой HTTPS-туннель к http://127.0.0.1:8790 и укажи его адрес в URL Mappings → /. Инструкция в ACTIVITY.md."
        )


if __name__ == "__main__":
    first = not current("DISCORD_TOKEN")
    setup = "--setup" in sys.argv or (first and len(sys.argv) == 1)
    if first or setup:
        configure()
    if "--activity" in sys.argv:
        activity()
    if setup or "--channel" in sys.argv:
        music_channel()
    if setup or "--telegram" in sys.argv:
        telegram()
    if setup:
        youtube()
        print("Готово. Для изменения настроек останови бота и открой Setup.command.")
