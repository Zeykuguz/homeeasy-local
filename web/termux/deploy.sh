#!/data/data/com.termux/files/usr/bin/bash
# Pull-based CD (same pattern as AlcoCount): if the `web-production` branch moved (the "Web" workflow moves it
# after tests pass), check out the new commit, restart acweb and check it is healthy. Roll back if not.
# actunnel is restarted only when tunnel.sh changed: a restart gives a new URL.
#
#   Cron runs this every 5 minutes. Manual:  deploy.sh           (deploy if changed)
#                                            deploy.sh --force   (restart even if not)
set -euo pipefail

# Everything lives in main() so bash has read the whole script before `git checkout` replaces it.
main() {
    export PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
    export SVDIR="$PREFIX/var/service"
    export PATH="$PREFIX/bin:$PATH"

    local app old new lock
    app="$(cd "$(dirname "$0")/../.." && pwd)"
    cd "$app"
    [ -f "$SVDIR/acweb/down" ] && exit 0      # paused (not set up yet, or sv-disable): leave it alone

    lock="$app/.deploy.lock"
    mkdir "$lock" 2>/dev/null || exit 0          # another run in progress
    trap "rmdir '$lock'" EXIT

    git fetch --quiet origin web-production
    old="$(git rev-parse HEAD)"
    new="$(git rev-parse origin/web-production)"

    if [ "$old" = "$new" ] && [ "${1:-}" != "--force" ]; then exit 0; fi
    if [ "$new" = "$(cat .deploy-bad 2>/dev/null)" ] && [ "${1:-}" != "--force" ]; then exit 0; fi

    log "deploying ${old:0:7} -> ${new:0:7}"
    switch_to "$old" "$new"
    if healthy; then
        rm -f .deploy-bad
        log "OK: ${new:0:7} is running"
    else
        log "FAILED: ${new:0:7} is not healthy, rolling back to ${old:0:7}"
        echo "$new" > .deploy-bad
        switch_to "$new" "$old"
        healthy && log "rollback OK" || log "rollback ALSO unhealthy, check the logs"
        exit 1
    fi
}

log() { echo "deploy: $(date '+%F %T') $*"; }

switch_to() {   # switch_to <from> <to>
    git checkout --quiet --force -B web-production "$2"
    sv restart acweb
    if ! git diff --quiet "$1" "$2" -- web/termux/tunnel.sh; then
        sv restart actunnel
    fi
}

healthy() {     # up for 20 s and answering on localhost
    sleep 30
    local status uptime
    status="$(sv status acweb)"
    uptime="$(echo "$status" | grep -oE '\) [0-9]+s' | head -1 | tr -dc '0-9')"
    [[ "$status" == run:* ]] && [ "${uptime:-0}" -ge 20 ] &&
        [ "$(curl -s -m 5 http://127.0.0.1:8088/healthz)" = "ok" ]
}

main "$@"
exit
