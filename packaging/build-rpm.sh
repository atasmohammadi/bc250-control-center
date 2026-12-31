#!/usr/bin/env bash
set -euo pipefail

# Build a clean Fedora/openSUSE .rpm package for BC-250 Control Center.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VERSION="1.0.0"
PKG="bc250-control-center"

if ! command -v rpmbuild >/dev/null 2>&1; then
    echo "ERROR: rpmbuild not found (install rpm-build)." >&2
    exit 1
fi

TOPDIR="$(mktemp -d)"
trap 'rm -rf "$TOPDIR"' EXIT
mkdir -p "$TOPDIR"/{BUILD,RPMS,SOURCES,SPECS,SRPMS}

tar --exclude='.git' --exclude='__pycache__' --exclude='dist' \
    --transform "s,^\.,${PKG}-${VERSION}," \
    -czf "$TOPDIR/SOURCES/${PKG}-${VERSION}.tar.gz" -C "$ROOT" .

cp "$SCRIPT_DIR/${PKG}.spec" "$TOPDIR/SPECS/"
rpmbuild --define "_topdir $TOPDIR" -bb "$TOPDIR/SPECS/${PKG}.spec"

mkdir -p "$ROOT/dist"
cp "$TOPDIR"/RPMS/noarch/*.rpm "$ROOT/dist/"
echo "[OK] Built RPM in $ROOT/dist/"
