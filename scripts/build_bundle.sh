#!/usr/bin/env bash
# Build the v6 offline bundle: dist/illumio-ops-<version>-offline-linux-x86_64.tar.gz
#
#   illumio-ops-<version>/
#     python/                 python-build-standalone CPython 3.12.15 (SHA256-pinned)
#     wheels/                 every wheel requirements.lock names
#     requirements.lock
#     illumio_ops/            the package, including the built web UI
#     install.sh
#     rollback.sh             goes back to 5.x after an upgrade (copied into the prefix)
#     illumio-ops.service.in
#     docs/                   the documents of docs/ as PDF files
#     THIRD_PARTY_NOTICES     licences of the wheels, the web interface's packages, the fonts and CPython
#
# PYTHON (default python3) must have the development packages (requirements-dev.txt): pip-tools for the lock freshness
# check, and Playwright with its Chromium for the documents, which also need a Traditional Chinese font.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
PYTHON="${PYTHON:-python3}"
LOCK=requirements.lock

# python-build-standalone (5.x pinned an older build in scripts/build_offline_bundle.sh, removed at the P8
# cutover): v6 checkpoints from a background thread while collectors write, the pattern SQLite's
# WAL-reset bug needs (3.7.0-3.51.2, sqlite.org/wal.html), so the bundled SQLite must be 3.51.3 or later
# (this one has 3.53.1; checked below). Bump the three together.
# The install_only_stripped build: the same interpreter without symbol tables (its executable is 31 MB, not 68 MB);
# binutils 2.42's strip corrupts the 2026 PBS executable (".dynstr not in segment"), so it is not stripped here.
PBS_TAG="20261001"
PBS_PYTHON="3.12.15"
PBS_SHA256_LINUX_X86_64="7bb1659e3235077b7f63d5b6eb6ce653c6fcd6c5041e9d5f73b42ce10421464d"
PBS_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${PBS_TAG}/cpython-${PBS_PYTHON}+${PBS_TAG}-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"

VERSION="$("$PYTHON" -c 'import re,sys; print(re.search(r"__version__ = \"([^\"]+)\"", open("illumio_ops/__init__.py").read()).group(1))')"
NAME="illumio-ops-${VERSION}"
STAGE="$REPO_ROOT/build/v6/$NAME"
ARCHIVE="$REPO_ROOT/dist/${NAME}-offline-linux-x86_64.tar.gz"

echo "==> Lock freshness: $LOCK must equal a fresh compile of requirements.in"
FRESH="$(mktemp)"
trap 'rm -f "$FRESH"' EXIT
"$PYTHON" -m piptools compile --quiet --generate-hashes --strip-extras --no-header \
    --output-file="$FRESH" requirements.in
pins() { grep -E '^[A-Za-z0-9_.-]+==' "$1" | sed 's/ .*//' | sort; }
if ! diff <(pins "$LOCK") <(pins "$FRESH") >/dev/null; then
    diff <(pins "$LOCK") <(pins "$FRESH") || true
    echo "ERROR: $LOCK is stale; re-run pip-compile (see the header of requirements.in)" >&2
    exit 1
fi

echo "==> Frontend: contracts current, typecheck, build"
npm ci --prefix web --no-audit --no-fund
PYTHON="$PYTHON" bash scripts/gen_contracts.sh
git diff --exit-code web/src/api/contracts.json web/src/api/generated.ts \
    || { echo "ERROR: generated API files are not committed" >&2; exit 1; }
npm --prefix web run typecheck
npm --prefix web run build
[[ -f illumio_ops/web/static/index.html ]] || { echo "ERROR: web build produced no index.html" >&2; exit 1; }

echo "==> Staging $STAGE"
rm -rf "$STAGE" && mkdir -p "$STAGE/wheels" "$REPO_ROOT/dist"
PBS_TAR="$STAGE/../pbs.tar.gz"
curl -fL --retry 3 "$PBS_URL" -o "$PBS_TAR"
echo "$PBS_SHA256_LINUX_X86_64  $PBS_TAR" | sha256sum -c -
tar xzf "$PBS_TAR" -C "$STAGE"
rm -f "$PBS_TAR"

echo "==> Wheels (all manylinux tags: some packages only publish older ones, e.g. cffi)"
"$STAGE/python/bin/python3" -m pip download --quiet \
    --only-binary=:all: \
    --platform manylinux_2_28_x86_64 \
    --platform manylinux_2_17_x86_64 \
    --platform manylinux2014_x86_64 \
    --python-version 3.12 \
    --implementation cp \
    --require-hashes \
    -d "$STAGE/wheels" \
    -r "$LOCK"

rsync -a --exclude '__pycache__' --exclude '*.pyc' illumio_ops/ "$STAGE/illumio_ops/"
cp "$LOCK" scripts/install.sh scripts/rollback.sh scripts/restore-previous.sh scripts/uninstall.sh scripts/backup.sh scripts/diagnostics.sh scripts/preflight.sh \
    scripts/illumio-ops.service.in "$STAGE/"
chmod +x "$STAGE/install.sh" "$STAGE/rollback.sh" "$STAGE/restore-previous.sh" "$STAGE/uninstall.sh" "$STAGE/backup.sh" "$STAGE/diagnostics.sh" "$STAGE/preflight.sh"

echo "==> Documents (PDF; dated by the commit, so that they come out the same)"
"$PYTHON" scripts/gen_docs.py
git diff --exit-code docs >/dev/null || { echo "ERROR: the documents' generated tables are not committed (scripts/gen_docs.py)" >&2; exit 1; }
"$PYTHON" scripts/docs_pdf.py "$STAGE/docs"

echo "==> Third-party notices (fails when a shipped package states no licence)"
PY_LICENSE="$(ls "$STAGE"/python/lib/python3.*/LICENSE.txt 2>/dev/null | head -1)"
[[ -n "$PY_LICENSE" ]] || { echo "ERROR: the bundled CPython has no LICENSE.txt" >&2; exit 1; }
"$PYTHON" -I scripts/third_party_notices.py \
    --wheels "$STAGE/wheels" \
    --web web \
    --extra "Montserrat font (web/src/styles/fonts, SIL Open Font License 1.1)=web/src/styles/fonts/OFL-Montserrat.txt" \
    --extra "CPython ${PBS_PYTHON} (python-build-standalone ${PBS_TAG}, in python/)=$PY_LICENSE" \
    --title "THIRD-PARTY NOTICES for illumio-ops ${VERSION}" \
    --out "$STAGE/THIRD_PARTY_NOTICES"

echo "==> Slimming the bundled Python"
py="$STAGE/python"
# The executable has CPython linked in (ldd names no libpython), so the shared library only serves embedding: 32 MB
# nobody loads. Tcl/Tk are for tkinter; they went from 8.x to 9.0 in this PBS, so they are matched by any version
# (tcl8* alone left 7 MB behind). ensurepip: pip is already in site-packages.
rm -f "$py"/lib/libpython3*.so*
rm -rf "$py"/lib/tcl* "$py"/lib/tk* "$py"/lib/libtcl* "$py"/lib/libtk* "$py"/lib/Tix* "$py"/lib/itcl* "$py"/lib/thread* \
       "$py"/include "$py"/lib/pkgconfig
rm -rf "$py"/lib/python3.*/tkinter "$py"/lib/python3.*/idlelib "$py"/lib/python3.*/lib2to3 \
       "$py"/lib/python3.*/pydoc_data "$py"/lib/python3.*/test "$py"/lib/python3.*/config-3.* \
       "$py"/lib/python3.*/ensurepip
find "$py"/lib -name '*.a' -delete 2>/dev/null || true
# The slimmed interpreter still starts, and its SQLite is past the WAL-reset bug (see PBS_TAG).
"$py/bin/python3" -I -c 'import ctypes, hashlib, lzma, sqlite3, ssl, sys, zlib
v = sqlite3.sqlite_version_info
sys.exit(0 if v >= (3, 51, 3) else f"bundled SQLite {sqlite3.sqlite_version} has the WAL-reset bug; need 3.51.3+")'
# Running the bundled interpreter above (and pip, earlier) wrote bytecode that names this build directory: two builds
# in different directories differed in it alone, and the builder's home path went out with the bundle. install.sh
# compiles the standard library in place instead.
find "$py" -name __pycache__ -type d -prune -exec rm -rf {} +

# root-owned entries: extracting as root must not hand the code to whoever built it.
# Reproducible: building one commit again gives the same SHA256. Entries are sorted, every time is the commit's
# time (SOURCE_DATE_EPOCH, as reproducible-builds.org names it), modes do not follow the builder's umask, and gzip
# writes no name or time of its own. Two builds of one commit once differed only in these (2026-12-18).
SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-$(git log -1 --format=%ct)}"
tar --sort=name --mtime="@$SOURCE_DATE_EPOCH" --format=gnu \
    --owner=0 --group=0 --numeric-owner --mode='u+rwX,go+rX,go-w' \
    -cf - -C "$REPO_ROOT/build/v6" "$NAME" | gzip -n > "$ARCHIVE"
(cd "$(dirname "$ARCHIVE")" && sha256sum "$(basename "$ARCHIVE")") | tee "$ARCHIVE.sha256"  # relative name: checkable anywhere
echo "==> Built $ARCHIVE"
