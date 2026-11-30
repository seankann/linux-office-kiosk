#!/usr/bin/env bash
# Build the files to copy to another machine:
#   office-kiosk-installer.sh  one self-contained file: copy it over and run  bash office-kiosk-installer.sh
#   office-kiosk.tar.gz        the same contents as a plain archive
#
#   office-kiosk-installer.sh.sha256  its checksum (update.sh checks it)
#
#   ./make-package.sh              -> includes this kiosk's settings and images
#   ./make-package.sh --no-config  -> the new kiosk starts from the blank example settings
#   --version 1.2.0                -> version to stamp (releases; default: a dev-<date> build)
#   --repo owner/name              -> GitHub repo kiosks update from (default: the git remote)
#
# The Python packages are bundled, so the new machine doesn't need internet access for them.
# Never included: the settings password, HTTPS certificate, Python environment, backups.
# Releases are built by .github/workflows/release.yml when you push a tag like v1.2.0.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
OUT_DIR="$PWD"
WITH_CONFIG=1 VERSION="" REPO=""
while [ $# -gt 0 ]; do
  case "$1" in
    --no-config) WITH_CONFIG=0 ;;
    --version) VERSION="${2:?--version needs a value}"; shift ;;
    --repo) REPO="${2:?--repo needs owner/name}"; shift ;;
    *) echo "Usage: $0 [--no-config] [--version X.Y.Z] [--repo owner/name]"; exit 2 ;;
  esac
  shift
done
if [ "$WITH_CONFIG" = 1 ] && [ ! -f "$DIR/config.json" ]; then
  echo "No config.json here; building without settings (as --no-config)."
  WITH_CONFIG=0
fi
if [ -n "$VERSION" ] && ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "--version must look like 1.2.0"; exit 2
fi
if [ -z "$REPO" ]; then  # e.g. git@github.com:owner/linux-office-kiosk.git
  url="$(git -C "$DIR" remote get-url origin 2>/dev/null || true)"
  [[ "$url" =~ github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$ ]] && REPO="${BASH_REMATCH[1]%.git}"
  [ -n "$REPO" ] || REPO="$(cat "$DIR/UPDATE_REPO" 2>/dev/null || true)"
  [ -n "$REPO" ] || REPO="seankann/linux-office-kiosk"
fi
if [ -n "$REPO" ] && ! [[ "$REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
  echo "--repo must look like owner/name"; exit 2
fi

# Files that make up the app (anything else in the folder is local to this kiosk).
APP_FILES=(server.py requirements.txt config.example.json README.md
           install.sh update.sh kiosk-browser.sh make-package.sh set-password.sh start-kiosk.sh stop-kiosk.sh)
APP_DIRS=(static admin)

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
PKG="$STAGE/office-kiosk"
mkdir -p "$PKG"

echo "== Checking the app"
for f in "${APP_FILES[@]}"; do [ -f "$DIR/$f" ] || { echo "Missing $f"; exit 1; }; done
python3 -m py_compile "$DIR/server.py"
for f in "${APP_FILES[@]}"; do [[ "$f" == *.sh ]] && bash -n "$DIR/$f"; done

echo "== Copying files"
for f in "${APP_FILES[@]}"; do cp -p "$DIR/$f" "$PKG/"; done
for d in "${APP_DIRS[@]}"; do cp -rp "$DIR/$d" "$PKG/"; done
if [ "$WITH_CONFIG" = 1 ]; then
  python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$DIR/config.json"  # must be valid JSON
  cp -p "$DIR/config.json" "$PKG/"
  if [ -d "$DIR/media" ]; then
    mkdir -p "$PKG/media"
    find "$DIR/media" -maxdepth 1 -type f -regextype posix-extended \
      -regex '.*/[a-f0-9]{24}\.(png|jpg|gif|webp)' -exec cp -p {} "$PKG/media/" \;
  fi
fi

echo "== Bundling Python packages"
mkdir -p "$PKG/wheels"
PIP="$DIR/.venv/bin/pip"; [ -x "$PIP" ] || PIP="python3 -m pip"
$PIP download -q --disable-pip-version-check --only-binary=:all: --no-deps \
  -r "$DIR/requirements.txt" -d "$PKG/wheels"
want=$(grep -cE '^[A-Za-z0-9]' "$DIR/requirements.txt")
got=$(find "$PKG/wheels" -name '*.whl' | wc -l)
[ "$want" = "$got" ] || { echo "Expected $want packages, downloaded $got"; exit 1; }

[ -n "$VERSION" ] || VERSION="dev-$(date +%Y%m%d-%H%M)"
echo "$VERSION" > "$PKG/VERSION"
[ -z "$REPO" ] || echo "$REPO" > "$PKG/UPDATE_REPO"
chmod +x "$PKG"/*.sh "$PKG/server.py"

# Safety check: nothing private or machine-specific slipped in.
bad=$(cd "$STAGE" && find . \( -name 'admin_password.json' -o -name 'admin_tls_*' -o -name '*.bak' \
      -o -name '*.tmp' -o -name '.venv' -o -name '__pycache__' \) -print)
[ -z "$bad" ] || { echo "Refusing to package private files: $bad"; exit 1; }

echo "== Writing packages"
tar -czf "$OUT_DIR/office-kiosk.tar.gz" -C "$STAGE" office-kiosk
{
  cat <<'HEADER'
#!/usr/bin/env bash
# Office kiosk installer (self-extracting). Run as the kiosk user inside the desktop session:
#   bash office-kiosk-installer.sh [--yes] [--dir ~/office-kiosk] [--replace-config] [--no-system]
# Re-running it on an existing kiosk updates the app and keeps that kiosk's settings.
set -euo pipefail
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
LINE=$(awk '/^__PAYLOAD_BELOW__$/ { print NR + 1; exit }' "$0")
tail -n +"$LINE" "$0" | tar -xz -C "$TMP"
bash "$TMP/office-kiosk/install.sh" "$@"
exit $?
__PAYLOAD_BELOW__
HEADER
  cat "$OUT_DIR/office-kiosk.tar.gz"
} > "$OUT_DIR/office-kiosk-installer.sh"
chmod +x "$OUT_DIR/office-kiosk-installer.sh"

# Prove the installer unpacks to exactly what was staged.
CHECK="$(mktemp -d)"
LINE=$(awk '/^__PAYLOAD_BELOW__$/ { print NR + 1; exit }' "$OUT_DIR/office-kiosk-installer.sh")
tail -n +"$LINE" "$OUT_DIR/office-kiosk-installer.sh" | tar -xz -C "$CHECK"
diff -r "$PKG" "$CHECK/office-kiosk" >/dev/null || { rm -rf "$CHECK"; echo "Installer self-check failed"; exit 1; }
rm -rf "$CHECK"
(cd "$OUT_DIR" && sha256sum office-kiosk-installer.sh > office-kiosk-installer.sh.sha256)

echo
echo "Built version $VERSION ($(find "$PKG" -type f | wc -l) files)"
echo "  $OUT_DIR/office-kiosk-installer.sh  ($(du -h "$OUT_DIR/office-kiosk-installer.sh" | cut -f1))"
echo "  $OUT_DIR/office-kiosk.tar.gz"
if [ "$WITH_CONFIG" = 1 ]; then
  echo "Note: it contains this kiosk's settings, including the calendar (ICS) links, which act like passwords."
fi
if [ -n "$REPO" ]; then echo "Updates from: github.com/$REPO"; else
  echo "Note: no GitHub repo set (--repo owner/name), so kiosks installed from this won't self-update."; fi
echo "On the new machine:  bash office-kiosk-installer.sh"
