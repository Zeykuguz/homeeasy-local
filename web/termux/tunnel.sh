#!/data/data/com.termux/files/usr/bin/bash
# Run by the runit service `actunnel`. Starts a public Cloudflare Quick Tunnel to the local web server.
# The page is public; the app password (ACWEB_PASSWORD_HASH) is the lock. See web/PLAN.md, section 4.
# (The e-mail PIN mode, --allowed-mail, kept no session, so logins and commands got 401.)
# The URL changes on every start, so it is written to ~/.tunnel-url (read by localbot's /url)
# and sent to you on Telegram through localbot.
set -euo pipefail
export PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
export PATH="$PREFIX/bin:$PATH"

ENV_FILE="$HOME/homeeasy-web/.env"
if ! grep -qE '^ACWEB_PASSWORD_HASH=pbkdf2_sha256\$' "$ENV_FILE" 2>/dev/null; then
    # Never make the page public without the app password.
    echo "actunnel: ACWEB_PASSWORD_HASH is not set in $ENV_FILE, not starting"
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

exec cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8088 > >(watch_url) 2>&1
