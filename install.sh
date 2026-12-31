#!/usr/bin/env bash
set -euo pipefail

# BC-250 Control Center Cross-Distro Installer
# Supports: Arch/CachyOS/Manjaro/EndeavourOS, Fedora/Nobara, Bazzite/Silverblue/Kinoite (rpm-ostree),
#           Ubuntu/Debian/Mint/Pop!_OS (incl. Debian 13 & Ubuntu 24.10+), openSUSE, Void, Alpine, and --user mode.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKIP_DEPS=0
PROVISION=0
USER_MODE=0
INSTALL_HUD_DEPS=0

for arg in "$@"; do
    case "$arg" in
        --skip-deps) SKIP_DEPS=1 ;;
        --provision) PROVISION=1 ;;
        --user) USER_MODE=1 ;;
        --hud-deps) INSTALL_HUD_DEPS=1 ;;
        -h|--help)
            cat <<EOF
Usage: ./install.sh [OPTIONS]

Options:
  --user        Install into ~/.local (no root needed for GUI install; ideal for SteamOS/immutable distros)
  --skip-deps   Skip installing system GTK4/Libadwaita packages
  --hud-deps    Also install gtk-layer-shell (optional, for the always-on Wayland HUD)
  --provision   Also provision & enable all BC-250 boot scripts/services right away (requires root + systemd)
  -h, --help    Show this help
EOF
            exit 0
            ;;
        *)
            echo "Unknown option: $arg (use --help)" >&2
            exit 2
            ;;
    esac
done

if [ "$USER_MODE" -eq 1 ] && [ "$PROVISION" -eq 1 ]; then
    echo "ERROR: --user and --provision cannot be combined (root systemd services require a system-wide install)." >&2
    echo "       Run './install.sh --provision' for a system install + boot services." >&2
    exit 1
fi

# Resolve invoking user's real HOME when run under sudo
REAL_USER="${SUDO_USER:-$USER}"
REAL_HOME="$(getent passwd "$REAL_USER" 2>/dev/null | cut -d: -f6 || echo "$HOME")"
[ -z "$REAL_HOME" ] && REAL_HOME="$HOME"

# Privilege escalation wrapper (supports root, sudo, or Alpine doas)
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

is_immutable_usr() {
    if [ -e /run/ostree-booted ]; then
        return 0
    fi
    if grep -qE ' (/usr|/) [^ ]+ ([^ ]*,)?ro(,| )' /proc/mounts 2>/dev/null; then
        return 0
    fi
    return 1
}

check_python_gtk() {
    python3 -c 'import gi; gi.require_version("Gtk","4.0"); gi.require_version("Adw","1"); from gi.repository import Gtk, Adw; import cairo' 2>/dev/null
}

check_hud_gtk() {
    python3 -c 'import ctypes; ctypes.CDLL("libgtk-layer-shell.so.0"); import gi; gi.require_version("GtkLayerShell","0.1"); from gi.repository import GtkLayerShell' 2>/dev/null
}

write_launcher() {
    local dest="$1"
    local install_dir="$2"
    local module_entry="$3"
    local py_flags="$4"
    local use_root="$5"

    local content
    content=$(cat <<EOF
#!/usr/bin/python3${py_flags}
import sys
sys.path.insert(0, "${install_dir}")
from ${module_entry} import main
if __name__ == "__main__":
    raise SystemExit(main())
EOF
)
    if [ "$use_root" -eq 1 ]; then
        printf '%s\n' "$content" | run_root tee "$dest" >/dev/null
        run_root chmod 755 "$dest"
    else
        printf '%s\n' "$content" > "$dest"
        chmod 755 "$dest"
    fi
}

install_deps() {
    local need_gui=1
    local need_hud=0
    check_python_gtk && need_gui=0
    if [ "$INSTALL_HUD_DEPS" -eq 1 ] && ! check_hud_gtk; then
        need_hud=1
    fi

    if [ "$need_gui" -eq 0 ] && [ "$need_hud" -eq 0 ]; then
        echo "  [OK] Required Python GTK4 / Libadwaita / Cairo dependencies already installed."
        return 0
    fi

    echo "  [..] Detecting package manager to install dependencies..."
    if [ -e /run/ostree-booted ] && command -v rpm-ostree >/dev/null 2>&1; then
        local pkgs=()
        [ "$need_gui" -eq 1 ] && pkgs+=(python3-gobject gtk4 libadwaita python3-cairo polkit)
        [ "$need_hud" -eq 1 ] && pkgs+=(gtk-layer-shell)
        echo "  [..] Immutable rpm-ostree system detected (Bazzite / Silverblue / Kinoite)."
        if rpm-ostree install --idempotent --allow-inactive "${pkgs[@]}"; then
            echo "  [INFO] rpm-ostree staged: ${pkgs[*]}. Reboot to activate layered packages."
        else
            echo "  [WARN] rpm-ostree install did not complete automatically."
            echo "         Run: rpm-ostree install ${pkgs[*]} && systemctl reboot"
        fi
    elif command -v pacman >/dev/null 2>&1; then
        local pkgs=(python-gobject gtk4 libadwaita python-cairo polkit)
        [ "$INSTALL_HUD_DEPS" -eq 1 ] && pkgs+=(gtk-layer-shell)
        run_root pacman -S --needed --noconfirm "${pkgs[@]}"
    elif command -v dnf5 >/dev/null 2>&1; then
        local pkgs=(python3-gobject gtk4 libadwaita python3-cairo polkit)
        [ "$INSTALL_HUD_DEPS" -eq 1 ] && pkgs+=(gtk-layer-shell)
        run_root dnf5 install -y "${pkgs[@]}"
    elif command -v dnf >/dev/null 2>&1; then
        local pkgs=(python3-gobject gtk4 libadwaita python3-cairo polkit)
        [ "$INSTALL_HUD_DEPS" -eq 1 ] && pkgs+=(gtk-layer-shell)
        run_root dnf install -y "${pkgs[@]}"
    elif command -v apt-get >/dev/null 2>&1; then
        local pkgs=(python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1)
        if apt-cache show pkexec >/dev/null 2>&1; then
            pkgs+=(pkexec)
        else
            pkgs+=(policykit-1)
        fi
        [ "$INSTALL_HUD_DEPS" -eq 1 ] && pkgs+=(gir1.2-gtklayershell-0.1 libgtk-layer-shell0)
        run_root apt-get update
        run_root apt-get install -y "${pkgs[@]}"
    elif command -v zypper >/dev/null 2>&1; then
        local pkgs=(python3-gobject python3-gobject-Gdk python3-gobject-cairo python3-cairo typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1 polkit)
        [ "$INSTALL_HUD_DEPS" -eq 1 ] && pkgs+=(typelib-1_0-GtkLayerShell-0_1)
        run_root zypper --non-interactive install "${pkgs[@]}"
    elif command -v xbps-install >/dev/null 2>&1; then
        local pkgs=(python3-gobject gtk4 libadwaita python3-cairo polkit)
        [ "$INSTALL_HUD_DEPS" -eq 1 ] && pkgs+=(gtk-layer-shell)
        run_root xbps-install -Sy "${pkgs[@]}"
    elif command -v apk >/dev/null 2>&1; then
        local pkgs=(py3-gobject3 gtk4.0 libadwaita py3-cairo polkit)
        [ "$INSTALL_HUD_DEPS" -eq 1 ] && pkgs+=(gtk-layer-shell gtk+3.0)
        run_root apk add "${pkgs[@]}"
    else
        echo "  [WARN] Unrecognized package manager."
        echo "         Please install Python 3.9+, PyGObject, GTK 4, Libadwaita 1, PyCairo, and Polkit."
    fi
}

echo "==> Installing BC-250 Control Center..."

if [ "$USER_MODE" -eq 1 ] && [ "$INSTALL_HUD_DEPS" -eq 1 ]; then
    echo "  [WARN] --hud-deps requires system packages and is skipped in --user mode."
fi

if [ "$SKIP_DEPS" -eq 0 ] && [ "$USER_MODE" -eq 0 ]; then
    install_deps
elif ! check_python_gtk; then
    echo "  [WARN] GTK4 / Libadwaita Python bindings not detected yet."
    echo "         Re-run without --skip-deps / --user, or install python-gobject + gtk4 + libadwaita + cairo."
fi

# Auto-fallback to --user if /usr/local is read-only (e.g. SteamOS)
if [ "$USER_MODE" -eq 0 ]; then
    if ! run_root mkdir -p /usr/local/lib /usr/local/bin 2>/dev/null || ! run_root test -w /usr/local/bin; then
        echo "  [INFO] /usr/local is read-only — switching to --user install in $REAL_HOME/.local."
        USER_MODE=1
    fi
fi

if [ "$USER_MODE" -eq 1 ]; then
    if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
        echo "  [WARN] Do not run --user mode with sudo; installing for $REAL_USER ($REAL_HOME)."
    fi
    INSTALL_DIR="$REAL_HOME/.local/lib/bc250-control-center"
    BIN_DIR="$REAL_HOME/.local/bin"
    BIN_GUI="$BIN_DIR/bc250-control-center"
    BIN_HELPER="$BIN_DIR/bc250-cc-helper"
    DESKTOP_DEST="$REAL_HOME/.local/share/applications/io.github.bc250.ControlCenter.desktop"
    ICON_DEST="$REAL_HOME/.local/share/icons/hicolor/scalable/apps/bc250-control-center.svg"

    mkdir -p "$INSTALL_DIR" "$BIN_DIR" "$(dirname "$DESKTOP_DEST")" "$(dirname "$ICON_DEST")"
    rm -rf "$INSTALL_DIR/bc250_cc" "$INSTALL_DIR/scripts" "$INSTALL_DIR/assets"
    cp -r "$SCRIPT_DIR/bc250_cc" "$SCRIPT_DIR/scripts" "$SCRIPT_DIR/assets" "$INSTALL_DIR/"
    find "$INSTALL_DIR" -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
    chmod -R u=rwX,go=rX "$INSTALL_DIR"
    chmod 755 "$INSTALL_DIR/scripts/"* 2>/dev/null || true

    # Non-symlink direct launchers (so pkexec realpath is deterministic)
    write_launcher "$BIN_GUI" "$INSTALL_DIR" "bc250_cc.ui.app" "" 0
    write_launcher "$BIN_HELPER" "$INSTALL_DIR" "bc250_cc.helper" " -B" 0

    sed "s|^Exec=.*|Exec=$BIN_GUI|" "$SCRIPT_DIR/assets/bc250-control-center.desktop" > "$DESKTOP_DEST"
    chmod 644 "$DESKTOP_DEST"
    cp "$SCRIPT_DIR/assets/bc250-control-center.svg" "$ICON_DEST"
    chmod 644 "$ICON_DEST"

    command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -f -t "$REAL_HOME/.local/share/icons/hicolor" 2>/dev/null || true
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$REAL_HOME/.local/share/applications" 2>/dev/null || true

    case ":$PATH:" in
        *":$BIN_DIR:"*) ;;
        *) echo "  [TIP] Add '$BIN_DIR' to your PATH to launch with 'bc250-control-center'." ;;
    esac
    echo "  [OK] Installed in user mode to $INSTALL_DIR"
else
    INSTALL_DIR="/usr/local/lib/bc250-control-center"
    BIN_GUI="/usr/local/bin/bc250-control-center"
    BIN_HELPER="/usr/local/bin/bc250-cc-helper"

    run_root mkdir -p "$INSTALL_DIR" /usr/local/bin
    run_root rm -rf "$INSTALL_DIR/bc250_cc" "$INSTALL_DIR/scripts" "$INSTALL_DIR/assets"
    run_root cp -r "$SCRIPT_DIR/bc250_cc" "$SCRIPT_DIR/scripts" "$SCRIPT_DIR/assets" "$INSTALL_DIR/"
    run_root find "$INSTALL_DIR" -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
    run_root chown -R root:root "$INSTALL_DIR"
    run_root chmod -R u=rwX,go=rX "$INSTALL_DIR"
    run_root chmod 755 "$INSTALL_DIR/scripts/"* 2>/dev/null || true

    # Install non-symlink direct launcher files so pkexec realpath() matches Polkit policy exactly
    # and -B prevents root helper from creating orphaned __pycache__ bytecode
    write_launcher "$BIN_GUI" "$INSTALL_DIR" "bc250_cc.ui.app" "" 1
    write_launcher "$BIN_HELPER" "$INSTALL_DIR" "bc250_cc.helper" " -B" 1

    if is_immutable_usr; then
        echo "  [INFO] Immutable /usr detected — placing desktop entry & icon in $REAL_HOME/.local/share."
        DESKTOP_DEST="$REAL_HOME/.local/share/applications/io.github.bc250.ControlCenter.desktop"
        ICON_DEST="$REAL_HOME/.local/share/icons/hicolor/scalable/apps/bc250-control-center.svg"
        mkdir -p "$(dirname "$DESKTOP_DEST")" "$(dirname "$ICON_DEST")"
        cp "$SCRIPT_DIR/assets/bc250-control-center.desktop" "$DESKTOP_DEST"
        chmod 644 "$DESKTOP_DEST"
        cp "$SCRIPT_DIR/assets/bc250-control-center.svg" "$ICON_DEST"
        chmod 644 "$ICON_DEST"
        command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -f -t "$REAL_HOME/.local/share/icons/hicolor" 2>/dev/null || true
        command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$REAL_HOME/.local/share/applications" 2>/dev/null || true
    else
        run_root install -Dm644 "$SCRIPT_DIR/assets/bc250-control-center.desktop" "/usr/share/applications/io.github.bc250.ControlCenter.desktop"
        run_root install -Dm644 "$SCRIPT_DIR/assets/bc250-control-center.svg" "/usr/share/icons/hicolor/scalable/apps/bc250-control-center.svg"
        if [ -d /usr/share/polkit-1/actions ]; then
            REAL_HELPER="$(readlink -f "$BIN_HELPER")"
            sed "s|/usr/local/bin/bc250-cc-helper|$REAL_HELPER|" "$SCRIPT_DIR/assets/io.github.bc250.controlcenter.policy" \
                | run_root tee /usr/share/polkit-1/actions/io.github.bc250.controlcenter.policy >/dev/null
            run_root chmod 644 /usr/share/polkit-1/actions/io.github.bc250.controlcenter.policy
        fi
        command -v gtk-update-icon-cache >/dev/null 2>&1 && run_root gtk-update-icon-cache -f -t /usr/share/icons/hicolor 2>/dev/null || true
        command -v update-desktop-database >/dev/null 2>&1 && run_root update-desktop-database /usr/share/applications 2>/dev/null || true
    fi
fi

if [ "$PROVISION" -eq 1 ]; then
    echo "==> Provisioning all BC-250 scripts & systemd services..."
    echo '{"enable_8core":true,"force_8core":false,"enable_smu_oc":true,"enable_cu":true,"enable_fan":true,"enable_governor":true}' \
        | run_root "$BIN_HELPER" provision
    if check_hud_gtk; then
        if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
            su - "$SUDO_USER" -c "python3 -c \"import sys; sys.path.insert(0, '$INSTALL_DIR'); from bc250_cc.provisioner import provision_user_hud; print('\n'.join(provision_user_hud(True)))\""
        else
            python3 -c "import sys; sys.path.insert(0, '$INSTALL_DIR'); from bc250_cc.provisioner import provision_user_hud; print('\n'.join(provision_user_hud(True)))"
        fi
    else
        echo "  [INFO] Skipping Wayland HUD service (gtk-layer-shell not installed). Re-run with --hud-deps if desired."
    fi
fi

echo ""
echo "[OK] BC-250 Control Center installed!"
echo "     Launch from your application menu or run: $BIN_GUI"
echo "     Tip: Open the 'Install & Services' tab to provision BC-250 boot scripts on a fresh install."
