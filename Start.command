#!/bin/zsh
set -eu
cd "${0:A:h}"
umask 077
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v ffmpeg >/dev/null; then
    echo "Установи FFmpeg и Opus (brew install ffmpeg opus)."
    exit 1
fi
if [[ ! -x .venv/bin/python ]]; then
    if command -v python3.13 >/dev/null; then
        python3.13 -m venv .venv
    elif command -v python3.12 >/dev/null; then
        python3.12 -m venv .venv
    else
        echo "Установи Python 3.13 (brew install python@3.13)."
        exit 1
    fi
fi
if ! cmp -s requirements.txt .venv/ready; then
    .venv/bin/python -m pip install -r requirements.txt
    cp requirements.txt .venv/ready
fi
if [[ ! -x .venv/deck-render || Deck.m -nt .venv/deck-render || BuildDeck.sh -nt .venv/deck-render ]]; then
    if ! sh BuildDeck.sh; then
        echo "Не удалось собрать экран плеера. Установи инструменты через xcode-select --install. Пока доступен текстовый пульт."
    fi
fi
if [[ "${1:-}" == "--check" ]]; then
    exec .venv/bin/python bot.py --check
fi
if [[ "${1:-}" == "--spotify" ]]; then
    exec .venv/bin/python transfer.py --connect
fi
.venv/bin/python config.py "$@"
exec .venv/bin/python bot.py
