#!/bin/zsh
set -eu
cd "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v cloudflared >/dev/null; then
    echo "Для тестового HTTPS-адреса установи cloudflared через brew install cloudflared."
    exit 1
fi
if ! curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:8790/config | grep -q '"client"'; then
    echo "Сначала запусти Activity.command и дождись подключения бота к Discord."
    exit 1
fi
echo "Временная публичная ссылка откроет доступ к веб-плееру на порту 8790. Для управления музыкой понадобится вход через Discord."
echo "Скопируй домен trycloudflare.com в Activities → URL Mappings → /. Для остановки нажми Ctrl+C."
read -r "answer?Создать временный публичный адрес? Введи да → "
[[ "$answer" == "да" ]] || exit 0
exec cloudflared tunnel --url http://127.0.0.1:8790
