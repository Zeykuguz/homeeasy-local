#!/data/data/com.termux/files/usr/bin/bash
# Run by the runit service `actunnel`. Starts a Cloudflare Protected Quick Tunnel to the local web server.
# The URL changes on every start, so it is written to ~/.tunnel-url (read by localbot's /url)
# and sent to you on Telegram through localbot.
set -euo pipefail
export PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
export PATH="$PREFIX/bin:$PATH"

ENV_FILE="$HOME/homeeasy-web/.env"
mail="$(grep -E '^ACWEB_ALLOWED_MAIL=' "$ENV_FILE" | head -1 | cut -d= -f2- | tr -d '"'"'"' \r')"
if [ -z "$mail" ]; then
    # Never start a public tunnel without the e-mail check.
    echo "actunnel: ACWEB_ALLOWED_MAIL is empty in $ENV_FILE, not starting"
    sleep 60
    exit 1
fi

watch_url() {   # copies cloudflared's output to the log and reports the URL once it appears
    local line url
    while IFS= read -r line; do
        echo "$line"
        url="$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' <<<"$line" | grep -v '//api\.' || true)"
        if [ -n "$url" ]; then
            echo "$url" > "$HOME/.tunnel-url"
            python "$HOME/localbot/localbot.py" notify "AC web is up: $url" ||
                echo "actunnel: could not notify via localbot"
        fi
    done
}

exec cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8088 --allowed-mail "$mail" > >(watch_url) 2>&1
