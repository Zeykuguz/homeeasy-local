#!/data/data/com.termux/files/usr/bin/bash
# LocalServerBot plugin: /ac [session|day|week] -> chart + summary of the AC history.
# Linked as ~/.localbot/commands/ac by install.sh. Prints JSON {"text": ..., "photo": ...} (see web/report.py).
set -euo pipefail
export PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
export PATH="$PREFIX/bin:$PATH"
app="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
exec python "$app/web/report.py" "$@"
