#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

VERSION="${1:-$(awk -F'"' '/^version = / { print $2; exit }' Cargo.toml)}"
DISTRO_TAG="${DISTRO_TAG:-${2:-}}"
ARCH="$(dpkg --print-architecture)"
PKG_NAME="purgekit"

if [[ -n "$DISTRO_TAG" ]]; then
    FULL_VERSION="${VERSION}-${DISTRO_TAG}"
else
    FULL_VERSION="${VERSION}"
fi

STAGE_DIR="$ROOT_DIR/dist/pkg-${PKG_NAME}_${FULL_VERSION}_${ARCH}"
OUT_DEB="$ROOT_DIR/dist/${PKG_NAME}_${FULL_VERSION}_${ARCH}.deb"

if [[ ! -x "$ROOT_DIR/target/release/purgekit-cli" ]] || [[ ! -x "$ROOT_DIR/target/release/purgekit-helper" ]]; then
    echo "Release binaries not found; building with cargo build --release --workspace..."
    cargo build --release --workspace
fi

rm -rf "$STAGE_DIR"
mkdir -p "$STAGE_DIR/DEBIAN"

# Binaries & launcher
install -Dm755 "$ROOT_DIR/target/release/purgekit-cli" "$STAGE_DIR/usr/bin/purgekit-cli"
install -Dm755 "$ROOT_DIR/target/release/purgekit-helper" "$STAGE_DIR/usr/libexec/purgekit-helper"
install -Dm755 "$ROOT_DIR/scripts/purgekit-launcher" "$STAGE_DIR/usr/bin/purgekit"

# GTK 4 / Libadwaita Python GUI
install -Dm755 "$ROOT_DIR/gui/purgekit_gui.py" "$STAGE_DIR/usr/share/purgekit/gui/purgekit_gui.py"
install -d "$STAGE_DIR/usr/share/purgekit/gui/purgekit_app"
install -m644 "$ROOT_DIR/gui/purgekit_app/"*.py "$STAGE_DIR/usr/share/purgekit/gui/purgekit_app/"

# Polkit policy, single desktop entry, and SVG icon
install -Dm644 "$ROOT_DIR/data/tr.purgekit.PurgeKit.policy" \
    "$STAGE_DIR/usr/share/polkit-1/actions/tr.purgekit.PurgeKit.policy"
install -Dm644 "$ROOT_DIR/data/tr.purgekit.PurgeKit.desktop" \
    "$STAGE_DIR/usr/share/applications/tr.purgekit.PurgeKit.desktop"
install -Dm644 "$ROOT_DIR/data/tr.purgekit.PurgeKit.svg" \
    "$STAGE_DIR/usr/share/icons/hicolor/scalable/apps/tr.purgekit.PurgeKit.svg"

INSTALLED_SIZE="$(du -sk "$STAGE_DIR/usr" | awk '{print $1}')"

cat > "$STAGE_DIR/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${FULL_VERSION}
Section: utils
Priority: optional
Architecture: ${ARCH}
Installed-Size: ${INSTALLED_SIZE}
Maintainer: PurgeKit Contributors <maintainers@purgekit.tr>
Depends: python3, python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1, pkexec | policykit-1
Recommends: smartmontools
Homepage: https://github.com/winexee/purgekit
Description: Fast, safe, and modern Linux system cleaner
 PurgeKit is a lightweight, symlink-safe Linux system cleaner with a clean
 GTK 4 / Libadwaita interface. It always launches as a normal user and invokes
 a minimal, fail-closed privileged helper via pkexec only when system-wide
 items are selected for cleaning.
EOF

mkdir -p "$ROOT_DIR/dist"
dpkg-deb --build --root-owner-group "$STAGE_DIR" "$OUT_DEB"
rm -rf "$STAGE_DIR"

(cd "$ROOT_DIR/dist" && sha256sum "$(basename "$OUT_DEB")" > "SHA256SUMS-${FULL_VERSION}.txt")
echo "Built package: $OUT_DEB"
cat "$ROOT_DIR/dist/SHA256SUMS-${FULL_VERSION}.txt"
