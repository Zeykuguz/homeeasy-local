#!/data/data/com.termux/files/usr/bin/bash
# One-time setup of HomeEasy Web on the Nexus 5. Run from inside the clone:  bash web/termux/install.sh
# Safe to re-run. Adds only its own two runit services (acweb, actunnel) and one tagged cron line.
# The AlcoCount bot, localbot, sshd and crond are not changed.
set -euo pipefail

APP="$(cd "$(dirname "$0")/../.." && pwd)"
DATA="$HOME/homeeasy-web"
SV="$PREFIX/var/service"
cd "$APP"

echo "==> Packages"
pkg install -y python git termux-services cronie cloudflared
cloudflared --version
echo "    --allowed-mail needs cloudflared 2026.9.3 or newer (see web/PLAN.md, Phase 0)."

echo "==> Config in $DATA (outside the repo)"
mkdir -p "$DATA"
if [ ! -f "$DATA/.env" ]; then
    cat > "$DATA/.env" <<'EOF'
# Password hash: python ~/homeeasy/web/server.py hash
ACWEB_PASSWORD_HASH=
ACWEB_AC_HOST=192.168.0.5
# E-mail address(es) Cloudflare lets through (one-time PIN), comma-separated
ACWEB_ALLOWED_MAIL=
EOF
    echo "    Created $DATA/.env -> fill it in: nano $DATA/.env"
fi
chmod 700 "$DATA"
chmod 600 "$DATA/.env"

service() {   # service <name> <command>
    mkdir -p "$SV/$1/log"
    # runit starts a new service folder at once; keep it paused until .env is filled in (sv-enable unpauses it).
    grep -qE '^ACWEB_PASSWORD_HASH=.+' "$DATA/.env" || touch "$SV/$1/down"
    cat > "$SV/$1/run" <<EOF
#!$PREFIX/bin/sh
cd "$APP" || exit 1
exec 2>&1
exec $2
EOF
    chmod +x "$SV/$1/run"
    ln -sf "$PREFIX/share/termux-services/svlogger" "$SV/$1/log/run"
}

echo "==> Services (logs in \$PREFIX/var/log/sv/acweb/ and .../actunnel/)"
service acweb "$PREFIX/bin/python $APP/web/server.py"
service actunnel "$PREFIX/bin/bash $APP/web/termux/tunnel.sh"

echo "==> Cron: deploy every 5 min"
CRON_TAG="# acweb"
{
    crontab -l 2>/dev/null | grep -v "$CRON_TAG" || true
    echo "*/5 * * * * $APP/web/termux/deploy.sh >> $HOME/acweb-deploy.log 2>&1 $CRON_TAG"
} | crontab -

# Boot: ~/.termux/boot/10-alcobot already starts every enabled runit service.
if grep -qE '^ACWEB_PASSWORD_HASH=.+' "$DATA/.env" && grep -qE '^ACWEB_ALLOWED_MAIL=.+' "$DATA/.env"; then
    sv-enable acweb
    sv-enable actunnel
    sleep 5
    sv status acweb actunnel
else
    echo "    Fill in $DATA/.env, then run: sv-enable acweb; sv-enable actunnel"
fi
