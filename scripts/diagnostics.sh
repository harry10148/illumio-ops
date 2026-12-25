#!/usr/bin/env bash
# sudo /opt/illumio-ops/diagnostics.sh [--keep-names] [--to DIR]
set -euo pipefail
umask 077
PREFIX="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$PWD"
ARGS=()
while (( $# )); do
    case "$1" in
        --keep-names) ARGS+=(--keep-names); shift ;;
        --to) DIR="${2:?--to DIR}"; shift 2 ;;
        *) sed -n '2p' "${BASH_SOURCE[0]}" >&2; exit 64 ;;
    esac
done

OWNER="$(stat -c %U "$PREFIX/data")"
AS=()
if [[ "$(id -un)" != "$OWNER" ]]; then
    AS=(runuser -u "$OWNER" --)
fi
UNIT=""
if [[ $(id -u) -eq 0 ]] && command -v systemctl >/dev/null; then
    for u in /etc/systemd/system/*.service; do
        if [[ -f "$u" ]] && grep -Fqx -- "ExecStart=$PREFIX/python/bin/python3 -P -m illumio_ops serve --root $PREFIX" "$u"; then
            UNIT="$(basename "$u")"
            ARGS+=(--systemd)
            break
        fi
    done
fi

# Only the masked zip touches disk. A stopped service or unavailable journal is fine.
gather() {
    if [[ -n "$UNIT" ]]; then
        systemctl show "$UNIT" -p ActiveState,SubState,NRestarts,ExecMainStatus,ActiveEnterTimestamp,MemoryCurrent || true
        printf '\0'
        journalctl -u "$UNIT" -n 2000 --no-pager || true
    fi
}
mkdir -p -- "$DIR"
OUT="$DIR/illumio-ops-diagnostics-$(date -u +%Y%m%dT%H%M%SZ).zip"
TEMP="$(mktemp -- "$DIR/.diagnostics.XXXXXXXX")"
trap 'rm -f -- "$TEMP"' EXIT
gather | (cd / && "${AS[@]}" env "PYTHONPATH=$PREFIX" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
    "$PREFIX/python/bin/python3" -P -m illumio_ops.services.diagnostics --root "$PREFIX" "${ARGS[@]}") > "$TEMP"
ln -T -- "$TEMP" "$OUT"
echo "$OUT ($(stat -c %s -- "$OUT") B)"
