#!/usr/bin/env bash
# Back up this illumio-ops v6 installation, and restore one.
#
#   sudo /opt/illumio-ops/backup.sh create [--to DIR] [--with-flows] [--keep N]
#   sudo /opt/illumio-ops/backup.sh check FILE
#   sudo /opt/illumio-ops/backup.sh restore FILE [--yes]
#
# create   writes DIR/illumio-ops-<host>-<time>.tar.gz (DIR: /var/backups/illumio-ops) while the service runs: settings,
#          web certificate, application database, reports; --with-flows adds the flow store and archive (large).
#          --keep N deletes this host's backups in DIR beyond the newest N, once the new one is whole.
# check    reads a backup to its end and says whether it is whole.
# restore  stops the service, puts the backup in place of what is there (kept as *.before-restore-<time>), and starts the
#          service again if it was running. A backup that is damaged or of a newer version changes nothing.
#
# A backup holds the PCE key, the notification and SIEM secrets and the certificate's private key: only root can read the
# file this writes, and whoever copies it elsewhere has to keep it so.
set -euo pipefail

PREFIX="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
die() { echo "backup.sh: $*" >&2; exit 1; }
usage() { sed -n '2,18p' "${BASH_SOURCE[0]}"; }

COMMAND="${1:-}"
case "$COMMAND" in
    create|check|restore) shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 64 ;;
esac
DIR=/var/backups/illumio-ops FLOWS=() KEEP="" YES=0 FILE=""
while [[ $# -gt 0 ]]; do
    case "$COMMAND:$1" in
        create:--to) DIR="${2:?--to needs a directory}"; shift 2 ;;
        create:--with-flows) FLOWS=(--with-flows); shift ;;
        create:--keep) KEEP="${2:?--keep needs a number}"; shift 2 ;;
        restore:--yes) YES=1; shift ;;
        check:[!-]*|restore:[!-]*) [[ -z "$FILE" ]] || die "one file at a time"; FILE="$1"; shift ;;
        *) die "unknown option: $1" ;;
    esac
done
[[ -z "$KEEP" || "$KEEP" =~ ^[1-9][0-9]*$ ]] || die "--keep takes a number, 1 or more"
[[ -d "$PREFIX/illumio_ops" && -d "$PREFIX/data" ]] || die "$PREFIX holds no illumio-ops v6 installation"

OWNER="$(stat -c %U "$PREFIX/data")"
AS=()
if [[ "$(id -un)" != "$OWNER" ]]; then
    [[ $(id -u) -eq 0 ]] || die "run as root"
    AS=(runuser -u "$OWNER" --)
fi
program() {
    (cd / && "${AS[@]}" env "PYTHONPATH=$PREFIX" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
        "$PREFIX/python/bin/python3" -P -m illumio_ops.backup "$@")
}

if [[ "$COMMAND" == create ]]; then
    umask 077
    mkdir -p "$DIR"
    HOST="$(hostname -s 2>/dev/null || uname -n)"
    HOST="${HOST//[^A-Za-z0-9-]/_}"
    OUT="$DIR/illumio-ops-$HOST-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
    [[ ! -e "$OUT" ]] || die "$OUT is already there"
    trap 'rm -f "$OUT.partial"' EXIT
    program create --root "$PREFIX" "${FLOWS[@]}" > "$OUT.partial" || die "no backup was made (above)"
    program check < "$OUT.partial" || die "the backup just written does not read back (above): not kept"
    sync "$OUT.partial"
    mv "$OUT.partial" "$OUT"
    echo "$OUT ($(du -h "$OUT" | cut -f1))"
    if [[ -n "$KEEP" ]]; then
        # the time in the name sorts; [0-9] so that another host whose name starts the same is left alone
        find "$DIR" -maxdepth 1 -type f -name "illumio-ops-$HOST-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z.tar.gz" -print0 \
            | sort -rz | tail -zn +"$((KEEP + 1))" | xargs -0r rm -f --
    fi
    exit 0
fi

[[ -n "$FILE" ]] || die "$COMMAND needs the backup file"
[[ -r "$FILE" ]] || die "cannot read $FILE"
if [[ "$COMMAND" == check ]]; then
    program check < "$FILE"
    exit
fi

program check < "$FILE" || die "nothing was changed"
if (( ! YES )); then
    [[ -t 0 ]] || die "not a terminal: pass --yes to restore; nothing was changed"
    read -r -p "Restore this over $PREFIX? Settings, alerts and reports since then are set aside. Type yes: " answer
    [[ "$answer" == yes ]] || die "cancelled; nothing was changed"
fi
SERVICE=""
if command -v systemctl >/dev/null; then
    for u in /etc/systemd/system/*.service; do
        if [[ -f "$u" ]] && grep -qE -- "-m illumio_ops serve --root $PREFIX( |\$)" "$u"; then
            SERVICE="$(basename "$u" .service)"
        fi
    done
fi
WAS_ACTIVE=0
if [[ -n "$SERVICE" ]] && systemctl is-active --quiet "$SERVICE"; then
    WAS_ACTIVE=1
    echo "==> Stopping $SERVICE"
    systemctl stop "$SERVICE" || die "could not stop $SERVICE; nothing was changed"
fi
RC=0
program restore --root "$PREFIX" < "$FILE" || RC=$?
if (( WAS_ACTIVE )); then
    echo "==> Starting $SERVICE"
    systemctl start "$SERVICE" || die "$SERVICE did not start; journalctl -u $SERVICE says why"
    sleep 5
    systemctl is-active --quiet "$SERVICE" || die "$SERVICE stopped after starting; journalctl -u $SERVICE says why"
fi
(( RC == 0 )) || die "the backup was not restored (above)"
