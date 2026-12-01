#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG_TEMPLATE="$SCRIPT_DIR/superinstall-pkg"
OUTPUT_DEB="$SCRIPT_DIR/superinstall-unified_all.deb"

STAGING_DIR="$(mktemp -d /tmp/superinstall-deb-build.XXXXXX)"
trap 'rm -rf "$STAGING_DIR"' EXIT

# Copy DEBIAN metadata and launcher/desktop templates
mkdir -p "$STAGING_DIR/DEBIAN"
cp "$PKG_TEMPLATE/DEBIAN/control" "$STAGING_DIR/DEBIAN/control"
cp "$PKG_TEMPLATE/DEBIAN/postinst" "$STAGING_DIR/DEBIAN/postinst"
cp "$PKG_TEMPLATE/DEBIAN/postrm" "$STAGING_DIR/DEBIAN/postrm"
chmod 0755 "$STAGING_DIR/DEBIAN/postinst" "$STAGING_DIR/DEBIAN/postrm"
chmod 0644 "$STAGING_DIR/DEBIAN/control"

mkdir -p "$STAGING_DIR/usr/bin"
cp "$PKG_TEMPLATE/usr/bin/superinstall" "$STAGING_DIR/usr/bin/superinstall"
chmod 0755 "$STAGING_DIR/usr/bin/superinstall"

mkdir -p "$STAGING_DIR/usr/share/applications"
cp "$PKG_TEMPLATE/usr/share/applications/superinstall.desktop" \
   "$STAGING_DIR/usr/share/applications/superinstall.desktop"
chmod 0644 "$STAGING_DIR/usr/share/applications/superinstall.desktop"

if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$STAGING_DIR/usr/share/applications/superinstall.desktop"
fi

# Install application icons in standard hicolor and pixmaps locations
mkdir -p "$STAGING_DIR/usr/share/icons/hicolor/256x256/apps" "$STAGING_DIR/usr/share/pixmaps"
cp "$SCRIPT_DIR/assets/icons/nav_install.png" \
   "$STAGING_DIR/usr/share/icons/hicolor/256x256/apps/superinstall.png"
cp "$SCRIPT_DIR/assets/icons/nav_install.png" \
   "$STAGING_DIR/usr/share/pixmaps/superinstall.png"
chmod 0644 \
   "$STAGING_DIR/usr/share/icons/hicolor/256x256/apps/superinstall.png" \
   "$STAGING_DIR/usr/share/pixmaps/superinstall.png"

# Copy application source into /usr/share/superinstall (excluding dev/venv/tests/caches)
APP_DST="$STAGING_DIR/usr/share/superinstall"
mkdir -p "$APP_DST"
cp "$SCRIPT_DIR/main.py" "$APP_DST/main.py"
cp "$SCRIPT_DIR/requirements.txt" "$APP_DST/requirements.txt"
cp -r "$SCRIPT_DIR/core" "$APP_DST/core"
cp -r "$SCRIPT_DIR/gui" "$APP_DST/gui"
cp -r "$SCRIPT_DIR/utils" "$APP_DST/utils"
cp -r "$SCRIPT_DIR/assets" "$APP_DST/assets"

find "$APP_DST" -type d -name "__pycache__" -exec rm -rf {} +
find "$APP_DST" -type f -name "*.pyc" -delete

# Normalize permissions across staged package tree (mktemp creates root with 0700)
find "$STAGING_DIR" -path "$STAGING_DIR/DEBIAN" -prune -o -type d -exec chmod 0755 {} +
find "$APP_DST" -type f -exec chmod 0644 {} +
chmod 0755 "$STAGING_DIR/DEBIAN"
chmod 0644 "$STAGING_DIR/DEBIAN/control"
chmod 0755 "$STAGING_DIR/DEBIAN/postinst" "$STAGING_DIR/DEBIAN/postrm"

dpkg-deb --build --root-owner-group "$STAGING_DIR" "$OUTPUT_DEB"
echo "Built: $OUTPUT_DEB"
