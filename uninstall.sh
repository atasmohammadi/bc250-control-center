#!/usr/bin/env bash
set -euo pipefail

REAL_USER="${SUDO_USER:-$USER}"
REAL_HOME="$(getent passwd "$REAL_USER" 2>/dev/null | cut -d: -f6 || echo "$HOME")"
[ -z "$REAL_HOME" ] && REAL_HOME="$HOME"

SUDO=""
if [ "$(id -u)" -ne 0 ]; then
    if command -v sudo >/dev/null 2>&1; then
        SUDO="sudo"
    elif command -v doas >/dev/null 2>&1; then
        SUDO="doas"
    fi
fi

run_root() {
    if [ -n "$SUDO" ]; then
        "$SUDO" "$@"
    else
        "$@"
    fi
}

echo "==> Uninstalling BC-250 Control Center (your /etc configs and tuning logs are preserved)..."

# Remove user-mode install if present
rm -f "$REAL_HOME/.local/bin/bc250-control-center"
rm -f "$REAL_HOME/.local/bin/bc250-cc-helper"
rm -f "$REAL_HOME/.local/share/applications/io.github.bc250.ControlCenter.desktop"
rm -f "$REAL_HOME/.local/share/applications/bc250-control-center.desktop"
rm -f "$REAL_HOME/.local/share/icons/hicolor/scalable/apps/bc250-control-center.svg"
rm -rf "$REAL_HOME/.local/lib/bc250-control-center"
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -f -t "$REAL_HOME/.local/share/icons/hicolor" 2>/dev/null || true
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$REAL_HOME/.local/share/applications" 2>/dev/null || true

# Remove system-mode install if present (use -L to also catch broken symlinks)
if [ -e /usr/local/bin/bc250-control-center ] || [ -L /usr/local/bin/bc250-control-center ] || [ -d /usr/local/lib/bc250-control-center ]; then
    run_root rm -f /usr/local/bin/bc250-control-center
    run_root rm -f /usr/local/bin/bc250-cc-helper
    run_root rm -rf /usr/local/lib/bc250-control-center
    if run_root test -w /usr/share 2>/dev/null; then
        run_root rm -f /usr/share/applications/io.github.bc250.ControlCenter.desktop
        run_root rm -f /usr/share/applications/bc250-control-center.desktop
        run_root rm -f /usr/share/icons/hicolor/scalable/apps/bc250-control-center.svg
        run_root rm -f /usr/share/polkit-1/actions/io.github.bc250.controlcenter.policy
        command -v gtk-update-icon-cache >/dev/null 2>&1 && run_root gtk-update-icon-cache -f -t /usr/share/icons/hicolor 2>/dev/null || true
        command -v update-desktop-database >/dev/null 2>&1 && run_root update-desktop-database /usr/share/applications 2>/dev/null || true
    fi
fi

echo "[OK] Uninstalled BC-250 Control Center."
echo "     Your /etc/bc250-* configs and ~/.local/share/bc250-control-center logs were kept."
