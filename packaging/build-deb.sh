#!/usr/bin/env bash
set -euo pipefail

# Build a clean Debian/Ubuntu .deb package for BC-250 Control Center.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VERSION="1.0.0"
PKG="bc250-control-center"
OUT_DEB="${ROOT}/dist/${PKG}_${VERSION}_all.deb"

if ! command -v dpkg-deb >/dev/null 2>&1; then
    echo "ERROR: dpkg-deb not found (run on Debian/Ubuntu or install dpkg)." >&2
    exit 1
fi

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

LIBDIR="/usr/lib/$PKG"
mkdir -p "$STAGE/DEBIAN" \
         "$STAGE$LIBDIR" \
         "$STAGE/usr/bin" \
         "$STAGE/usr/share/applications" \
         "$STAGE/usr/share/icons/hicolor/scalable/apps" \
         "$STAGE/usr/share/polkit-1/actions" \
         "$STAGE/usr/share/doc/$PKG"

cp -r "$ROOT/bc250_cc" "$ROOT/scripts" "$ROOT/assets" "$STAGE$LIBDIR/"
find "$STAGE$LIBDIR" -name '__pycache__' -exec rm -rf {} +
chmod -R u=rwX,go=rX "$STAGE$LIBDIR"
chmod 755 "$STAGE$LIBDIR/scripts/"*

# Non-symlink direct launchers so pkexec realpath() matches Polkit policy exactly
cat > "$STAGE/usr/bin/bc250-control-center" <<EOF
#!/usr/bin/python3
import sys
sys.path.insert(0, "${LIBDIR}")
from bc250_cc.ui.app import main
if __name__ == "__main__":
    raise SystemExit(main())
EOF
chmod 755 "$STAGE/usr/bin/bc250-control-center"

cat > "$STAGE/usr/bin/bc250-cc-helper" <<EOF
#!/usr/bin/python3 -B
import sys
sys.path.insert(0, "${LIBDIR}")
from bc250_cc.helper import main
if __name__ == "__main__":
    raise SystemExit(main())
EOF
chmod 755 "$STAGE/usr/bin/bc250-cc-helper"

sed 's|^Exec=.*|Exec=/usr/bin/bc250-control-center|' "$ROOT/assets/bc250-control-center.desktop" \
    > "$STAGE/usr/share/applications/io.github.bc250.ControlCenter.desktop"
chmod 644 "$STAGE/usr/share/applications/io.github.bc250.ControlCenter.desktop"

cp "$ROOT/assets/bc250-control-center.svg" \
    "$STAGE/usr/share/icons/hicolor/scalable/apps/bc250-control-center.svg"
chmod 644 "$STAGE/usr/share/icons/hicolor/scalable/apps/bc250-control-center.svg"

sed 's|/usr/local/bin/bc250-cc-helper|/usr/bin/bc250-cc-helper|' "$ROOT/assets/io.github.bc250.controlcenter.policy" \
    > "$STAGE/usr/share/polkit-1/actions/io.github.bc250.controlcenter.policy"
chmod 644 "$STAGE/usr/share/polkit-1/actions/io.github.bc250.controlcenter.policy"

cp "$ROOT/LICENSE" "$STAGE/usr/share/doc/$PKG/copyright"
chmod 644 "$STAGE/usr/share/doc/$PKG/copyright"

cat > "$STAGE/DEBIAN/control" <<EOF
Package: ${PKG}
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: all
Depends: python3 (>= 3.9), python3-gi, python3-gi-cairo, gir1.2-gtk-4.0, gir1.2-adw-1, pkexec | policykit-1
Recommends: gir1.2-gtklayershell-0.1, libgtk-layer-shell0
Maintainer: BC-250 Community <bc250-community@users.noreply.github.com>
Description: All-in-one GUI tuner, provisioner, benchmark & telemetry suite for AMD BC-250
 Native GTK4/Libadwaita control center for AMD BC-250 (Cyan Skillfish) Linux systems.
EOF

cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database /usr/share/applications || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -f -t /usr/share/icons/hicolor || true
EOF
chmod 755 "$STAGE/DEBIAN/postinst"

cat > "$STAGE/DEBIAN/prerm" <<'EOF'
#!/bin/sh
set -e
find /usr/lib/bc250-control-center -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
EOF
chmod 755 "$STAGE/DEBIAN/prerm"

mkdir -p "$(dirname "$OUT_DEB")"
dpkg-deb --build --root-owner-group "$STAGE" "$OUT_DEB"
echo "[OK] Built $OUT_DEB"
