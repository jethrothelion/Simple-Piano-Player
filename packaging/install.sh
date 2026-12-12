#!/bin/sh
# Installs Simple Piano Player for the person running it, with no root:
# the program under ~/.local/share, a `pianoplayer` command in ~/.local/bin,
# and a menu entry with its icon.
#
# Run it from the folder the release's .tar.gz unpacks to:
#
#     ./install.sh              install, or install over an older copy
#     ./install.sh --uninstall  take all of it away again
#
# Settings, recordings and presets are the user's and are never touched.
set -eu

APP_ID=io.github.pianoplayer.PianoPlayer
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
data=${XDG_DATA_HOME:-$HOME/.local/share}

app=$data/simple-piano-player
launcher=$HOME/.local/bin/pianoplayer
desktop=$data/applications/$APP_ID.desktop
# Where the first version of this script put the icon, a size folder the
# icon theme does not list, so no desktop found it. Cleared if still there.
old_icon=$data/icons/hicolor/1024x1024/apps/$APP_ID.png

refresh_menus() {
    # Both are optional: a desktop finds the entry without them, only later.
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$data/applications" >/dev/null 2>&1 || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -q -t "$data/icons/hicolor" >/dev/null 2>&1 || true
    fi
}

uninstall() {
    rm -rf -- "$app"
    rm -f -- "$launcher" "$desktop" "$old_icon"
    refresh_menus
    echo "Simple Piano Player has been removed."
}

install_app() {
    if [ ! -x "$here/PianoPlayer" ]; then
        echo "install.sh has to sit beside the PianoPlayer program it installs:" >&2
        echo "run it from the folder the release's .tar.gz unpacks to." >&2
        exit 1
    fi
    if [ "$here" = "$app" ]; then
        echo "This copy is the installed one; run install.sh from a fresh download." >&2
        exit 1
    fi

    # Over an older copy: cleared first, so a file a new version dropped
    # does not linger.
    rm -rf -- "$app"
    mkdir -p "$app" "$(dirname "$launcher")" "$(dirname "$desktop")"
    cp -a "$here/." "$app/"

    ln -sf "$app/PianoPlayer" "$launcher"
    rm -f -- "$old_icon"
    # The menu entry names the program by its full path: ~/.local/bin is
    # not on every desktop's PATH. The icon too: the picture is 1024
    # pixels, a size an icon theme has no folder for, and a path needs
    # neither a theme nor its cache.
    sed -e "s|^Exec=.*|Exec=\"$app/PianoPlayer\" %f|" \
        -e "s|^Icon=.*|Icon=$app/Assets/Images/icon.png|" \
        "$here/$APP_ID.desktop" > "$desktop"
    refresh_menus

    echo "Installed to $app"
    echo "Start it from the applications menu, or with: $launcher"
    if command -v ldconfig >/dev/null 2>&1 &&
        ! ldconfig -p 2>/dev/null | grep -q 'libportaudio\.so\.2'; then
        echo
        echo "PortAudio was not found, and without it there is no sound."
        echo "Install 'portaudio' (Arch, Fedora) or 'libportaudio2' (Debian, Ubuntu)."
    fi
}

case "${1:-}" in
    "") install_app ;;
    --uninstall) uninstall ;;
    *)
        echo "usage: $0 [--uninstall]" >&2
        exit 2
        ;;
esac
