#!/bin/bash
# Build an installable fanctl .deb package.
#
#   ./build-deb.sh            # builds dist/fanctl_<version>_all.deb
#   ./build-deb.sh 2.1.0      # override version
#
# Needs: dpkg-deb, fakeroot (both preinstalled on Debian/Ubuntu).

set -euo pipefail
umask 022  # so created dirs are 0755 and heredoc files 0644

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="${1:-3.0.3}"
PKG="fanctl"
ARCH="all"
MAINTAINER="THEkylokay <arthur.bramas@gmail.com>"

# Stage on a filesystem that preserves Unix permissions. The repo may sit on
# NTFS/exFAT (fuseblk), which forces every file to 0755 and ignores chmod — that
# would bake wrong modes into the package. A tmp dir (usually ext4/tmpfs) is safe.
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
STAGE="$TMP/${PKG}_${VERSION}_${ARCH}"
OUT="$ROOT/dist"

echo "==> Staging $PKG $VERSION"
mkdir -p "$STAGE/DEBIAN" \
         "$STAGE/usr/bin" \
         "$STAGE/usr/lib/fanctl" \
         "$STAGE/usr/share/applications" \
         "$STAGE/usr/share/icons/hicolor/scalable/apps" \
         "$STAGE/usr/share/doc/fanctl"

# application code
install -m 0644 "$ROOT/app/core.py"    "$STAGE/usr/lib/fanctl/core.py"
install -m 0644 "$ROOT/app/curves.py"   "$STAGE/usr/lib/fanctl/curves.py"
install -m 0644 "$ROOT/app/sensors.py"  "$STAGE/usr/lib/fanctl/sensors.py"
install -m 0644 "$ROOT/app/settings.py" "$STAGE/usr/lib/fanctl/settings.py"
install -m 0644 "$ROOT/app/helper.py"  "$STAGE/usr/lib/fanctl/helper.py"
install -m 0644 "$ROOT/app/gui.py"    "$STAGE/usr/lib/fanctl/gui.py"
install -m 0644 "$ROOT/app/cli.py"    "$STAGE/usr/lib/fanctl/cli.py"
install -m 0644 "$ROOT/app/display.py"        "$STAGE/usr/lib/fanctl/display.py"
install -m 0644 "$ROOT/app/screens_window.py" "$STAGE/usr/lib/fanctl/screens_window.py"
install -m 0644 "$ROOT/app/windows.py"        "$STAGE/usr/lib/fanctl/windows.py"
install -d "$STAGE/usr/share/gnome-shell/extensions/fanctl-dim@kylokay.local"
install -m 0644 "$ROOT"/share/gnome-shell/extensions/fanctl-dim@kylokay.local/*.js* "$STAGE/usr/share/gnome-shell/extensions/fanctl-dim@kylokay.local/"
install -d "$STAGE/usr/share/gnome-shell/extensions/fanctl-windows@kylokay.local"
install -m 0644 "$ROOT"/share/gnome-shell/extensions/fanctl-windows@kylokay.local/*.js* "$STAGE/usr/share/gnome-shell/extensions/fanctl-windows@kylokay.local/"

# launcher, desktop entry, icon
install -m 0755 "$ROOT/bin/fanctl"          "$STAGE/usr/bin/fanctl"
install -m 0644 "$ROOT/share/fanctl.desktop" "$STAGE/usr/share/applications/fanctl.desktop"
install -m 0644 "$ROOT/share/fanctl.svg"     "$STAGE/usr/share/icons/hicolor/scalable/apps/fanctl.svg"

# docs
install -m 0644 "$ROOT/README.md" "$STAGE/usr/share/doc/fanctl/README.md"
cat > "$STAGE/usr/share/doc/fanctl/copyright" <<'EOF'
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: fanctl
Source: https://github.com/THEkylokay/fanctl

Files: *
Copyright: THEkylokay
License: MIT
EOF
printf '%s\n\n  * See git history.\n\n -- %s  %s\n' \
    "fanctl ($VERSION) unstable; urgency=low" "$MAINTAINER" "$(date -R)" \
    | gzip -9n > "$STAGE/usr/share/doc/fanctl/changelog.Debian.gz"

# control
INSTALLED_KB=$(du -ks "$STAGE/usr" | cut -f1)
cat > "$STAGE/DEBIAN/control" <<EOF
Package: $PKG
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Depends: python3 (>= 3.10), python3-tk, pkexec | policykit-1
Recommends: python3-gi, ddcutil, libglib2.0-bin
Installed-Size: $INSTALLED_KB
Maintainer: $MAINTAINER
Description: Fan mode, a custom fan curve, and CPU turbo control for HP Victus 16
 A GUI (and CLI) to switch the laptop fan between Maximum Effort, Manual and
 Auto, run a fully custom temperature-to-fan-speed curve with up to 8 saved
 profiles (each a full preset: curve + CPU turbo %), view live
 temperature/RPM sensors, and cap or fully disable the
 CPU turbo through intel_pstate. Applying changes requires authentication.
EOF

# postinst: refresh desktop/icon caches (best-effort)
cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database -q /usr/share/applications || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -qtf /usr/share/icons/hicolor || true
    fi
fi
exit 0
EOF
chmod 0755 "$STAGE/DEBIAN/postinst"

# build (into the tmp stage, then move onto the repo filesystem)
mkdir -p "$OUT"
DEB="$OUT/${PKG}_${VERSION}_${ARCH}.deb"
echo "==> Building $DEB"
fakeroot dpkg-deb --build --root-owner-group "$STAGE" "$TMP/out.deb" >/dev/null
mv -f "$TMP/out.deb" "$DEB"

echo "==> Done"
dpkg-deb -I "$DEB" | sed 's/^/    /'
echo
echo "Install with:  sudo apt install $DEB"
echo "         or:   sudo dpkg -i $DEB && sudo apt -f install"
