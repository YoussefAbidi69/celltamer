#!/usr/bin/env bash
# Build the Celltamer desktop package:  ./desktop/build-deb.sh   →  dist/celltamer_<version>_all.deb
# Install it with:  sudo apt install ./dist/celltamer_<version>_all.deb
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=$(cat desktop/VERSION)
PKG=celltamer
STAGE=$(mktemp -d)
LIB=$STAGE/usr/lib/$PKG
trap 'rm -rf "$STAGE"' EXIT

echo "→ copying app"
mkdir -p "$LIB/desktop/icons" "$STAGE/usr/bin" "$STAGE/usr/share/applications" "$STAGE/DEBIAN" \
         "$STAGE/usr/share/icons/hicolor/scalable/apps" "$STAGE/usr/share/doc/$PKG"
for f in *.py; do case $f in app.py|celltamer_phone.py) ;; *) cp "$f" "$LIB/";; esac; done
cp -r static "$LIB/"
cp desktop/celltamer_desktop.py desktop/VERSION "$LIB/desktop/"
cp desktop/icons/*.svg "$LIB/desktop/icons/"
cp desktop/icons/celltamer.svg "$STAGE/usr/share/icons/hicolor/scalable/apps/celltamer.svg"
for s in 48 64 128 256; do
  d=$STAGE/usr/share/icons/hicolor/${s}x${s}/apps; mkdir -p "$d"
  if command -v rsvg-convert >/dev/null; then rsvg-convert -w $s -h $s desktop/icons/celltamer.svg -o "$d/celltamer.png"; fi
done
cp README.md "$STAGE/usr/share/doc/$PKG/"; cp LICENSE "$STAGE/usr/share/doc/$PKG/copyright"

echo "→ bundling pure-Python libraries (requests, httpx, dnspython) for Python 3.10+"
python3 -m pip install --quiet --disable-pip-version-check --no-compile --target "$LIB/vendor" \
  --python-version 3.10 --implementation py --only-binary=:all: \
  requests httpx dnspython
rm -rf "$LIB/vendor/bin" "$LIB"/vendor/*.dist-info/RECORD
find "$LIB" -name __pycache__ -prune -exec rm -rf {} +

cat > "$STAGE/usr/bin/celltamer" <<'SH'
#!/bin/sh
exec /usr/bin/python3 /usr/lib/celltamer/desktop/celltamer_desktop.py "$@"
SH
chmod 755 "$STAGE/usr/bin/celltamer"

cat > "$STAGE/usr/share/applications/celltamer.desktop" <<'D'
[Desktop Entry]
Type=Application
Name=Celltamer
GenericName=Connection Monitor
Comment=Watch your internet connection, find out why it is slow, and fix it
Exec=celltamer
Icon=celltamer
Terminal=false
Categories=Network;Monitor;System;
Keywords=internet;ping;router;4G;5G;latency;speedtest;
StartupWMClass=celltamer_desktop.py
StartupNotify=true
D

SIZE=$(du -sk "$STAGE/usr" | cut -f1)
cat > "$STAGE/DEBIAN/control" <<C
Package: $PKG
Version: $VERSION
Section: net
Priority: optional
Architecture: all
Installed-Size: $SIZE
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-3.0, librsvg2-common, gir1.2-webkit2-4.1 | gir1.2-webkit2-4.0, iputils-ping, iproute2
Recommends: gir1.2-ayatanaappindicator3-0.1 | gir1.2-appindicator3-0.1, libnotify-bin
Conflicts: netpulse
Replaces: netpulse
Maintainer: Youssef Abidi <YoussefAbidi69@users.noreply.github.com>
Homepage: https://github.com/YoussefAbidi69/celltamer
Description: Internet connection monitor with router auto-recovery
 Celltamer watches ping, packet loss, DNS and speed, reads the 4G/5G router's
 signal and anchor band, explains evening slowdowns, and (in Active mode)
 reconnects or restarts the router by itself. Desktop window plus tray icon.
C
cat > "$STAGE/DEBIAN/postinst" <<'P'
#!/bin/sh
set -e
# leftovers of the old "netpulse" package (Python caches dpkg could not remove)
if [ -d /usr/lib/netpulse ] && ! dpkg -s netpulse >/dev/null 2>&1; then rm -rf /usr/lib/netpulse; fi
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -qtf /usr/share/icons/hicolor || true
command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/share/applications || true
P
chmod 755 "$STAGE/DEBIAN/postinst"
cat > "$STAGE/DEBIAN/prerm" <<'P'
#!/bin/sh
set -e
rm -rf /usr/lib/celltamer/__pycache__ /usr/lib/celltamer/*/__pycache__ /usr/lib/celltamer/vendor 2>/dev/null || true
P
chmod 755 "$STAGE/DEBIAN/prerm"

mkdir -p dist
OUT=dist/${PKG}_${VERSION}_all.deb
dpkg-deb --build --root-owner-group -Zxz "$STAGE" "$OUT" >/dev/null
echo "✓ built $OUT ($(du -h "$OUT" | cut -f1))"
