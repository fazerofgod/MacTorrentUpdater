#!/bin/bash
# Installeur livré dans l'image disque (.dmg) : copie l'app dans Applications, retire la
# quarantaine posée par le téléchargement (l'app n'est pas notariée par Apple), puis l'ouvre.
# Rien d'autre n'est modifié sur le Mac.
HERE="$(cd "$(dirname "$0")" && pwd)"
APP_NAME="__APP_NAME__"
SRC="$HERE/$APP_NAME.app"

fail() { echo; echo "❌ $1"; read -r -p "Appuyez sur Entrée pour fermer…" _; exit 1; }

echo "Installation de $APP_NAME"
[ -d "$SRC" ] || fail "« $APP_NAME.app » est introuvable à côté de cet installeur."

# /Applications si on a le droit d'y écrire, sinon ~/Applications (aucun mot de passe demandé).
DEST_DIR="/Applications"
if [ ! -w "$DEST_DIR" ]; then DEST_DIR="$HOME/Applications"; mkdir -p "$DEST_DIR"; fi
DEST="$DEST_DIR/$APP_NAME.app"

if pgrep -fq "$APP_NAME.app/Contents/MacOS/"; then
  fail "$APP_NAME est ouvert : quittez-le puis relancez l'installeur."
fi

echo "→ Copie dans ${DEST_DIR}…"
rm -rf "$DEST" || fail "Impossible de remplacer l'ancienne version dans $DEST_DIR."
# ditto conserve les liens internes et la signature (un simple cp ou un zip naïf les casse).
ditto "$SRC" "$DEST" || fail "La copie a échoué (espace disque ?)."

echo "→ Retrait de la quarantaine…"
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true

if ! codesign --verify --deep --strict "$DEST" 2>/dev/null; then
  fail "L'application copiée est incomplète (signature invalide). Retéléchargez l'image disque."
fi

echo; echo "✅ Installé : $DEST"
open "$DEST"
sleep 1
