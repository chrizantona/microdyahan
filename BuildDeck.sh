#!/bin/sh
set -eu
cd "$(dirname "$0")"
xcrun clang -fobjc-arc -O1 -framework AppKit -framework ImageIO -framework CoreImage -framework CoreGraphics -framework CoreFoundation Deck.m -o "${1:-.venv/deck-render}"
