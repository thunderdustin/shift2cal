#!/usr/bin/env bash
# Build dist/shift2cal_<version>_all.deb from the app in this folder.
#
# The version comes from VERSION in the launcher, so `shift2cal --version` and
# the installed package version cannot disagree.
#
# The package is the app, the launcher, a menu entry, an icon and a copyright
# file. It has no maintainer scripts: dpkg's desktop-file-utils and
# hicolor-icon-theme triggers already refresh both caches, which `dpkg -i`
# prints at the end of an install.
set -euo pipefail

PKG=shift2cal
ARCH=all
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$(cd "$HERE/.." && pwd)"

[[ -f "$SRC/index.html" ]] || { echo "error: $SRC/index.html not found" >&2; exit 1; }
command -v dpkg-deb >/dev/null || { echo "error: dpkg-deb is required" >&2; exit 1; }
command -v python3 >/dev/null || { echo "error: python3 is required" >&2; exit 1; }

VERSION="$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$HERE/$PKG")"
[[ -n "$VERSION" ]] || { echo "error: no VERSION line in $HERE/$PKG" >&2; exit 1; }

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
chmod 0755 "$STAGE"          # mktemp -d makes it 0700; the archive root should be readable

install -d "$STAGE/DEBIAN" "$STAGE/usr/bin" "$STAGE/usr/lib/$PKG" \
    "$STAGE/usr/share/applications" \
    "$STAGE/usr/share/icons/hicolor/scalable/apps" \
    "$STAGE/usr/share/doc/$PKG"

install -m 0644 "$SRC/index.html"    "$STAGE/usr/lib/$PKG/index.html"
install -m 0755 "$HERE/$PKG"         "$STAGE/usr/lib/$PKG/$PKG"
ln -s "../lib/$PKG/$PKG"             "$STAGE/usr/bin/$PKG"
install -m 0644 "$HERE/$PKG.desktop" "$STAGE/usr/share/applications/$PKG.desktop"
install -m 0644 "$HERE/copyright"    "$STAGE/usr/share/doc/$PKG/copyright"

# The icon artwork lives in index.html, as the page's own <link rel="icon">, so
# decode it from there instead of keeping a second copy that could drift.
python3 - "$SRC/index.html" "$STAGE/usr/share/icons/hicolor/scalable/apps/$PKG.svg" <<'ICON'
import base64, re, sys
html = open(sys.argv[1], encoding="utf-8").read()
match = re.search(r"data:image/svg\+xml;base64,([A-Za-z0-9+/=]+)", html)
if not match:
    sys.exit("error: no inline SVG favicon found in index.html")
open(sys.argv[2], "wb").write(base64.b64decode(match.group(1)))
ICON

# The app was packaged as shift-calendar up to 2.0.0. control.in declares the
# rename with Conflicts/Replaces, so `dpkg -i` removes that package - and with it
# the old "Shift Calendar" menu entry - in the same step. (No comments may reach
# DEBIAN/control: dpkg-deb rejects them, so any note belongs here.)
SIZE="$(du -sk "$STAGE/usr" | cut -f1)"
sed -e "s/@VERSION@/$VERSION/" -e "s/@SIZE@/$SIZE/" "$HERE/control.in" > "$STAGE/DEBIAN/control"

# md5sums lists every regular file (the /usr/bin symlink is skipped by -type f).
( cd "$STAGE" && find . -type f ! -path './DEBIAN/*' -printf '%P\n' \
    | sort | xargs -r md5sum > DEBIAN/md5sums )

mkdir -p "$SRC/dist"
OUT="$SRC/dist/${PKG}_${VERSION}_${ARCH}.deb"
dpkg-deb --root-owner-group --build "$STAGE" "$OUT" >/dev/null

printf 'built %s\n' "$OUT"
dpkg-deb --field "$OUT" Package Version Architecture Installed-Size
