#!/bin/bash
# Generate_App.command : génère dist/MacTorrentUpdater.app (bundle léger lié au dépôt).
#
# Le .app produit est un « script launcher » : il réutilise .venv et le dossier
# projet (via run.sh). Il n'est donc pas déplaçable ; si le dossier projet bouge,
# relancer ce script.
#
# Variables optionnelles :
#   GENERATE_APP_NO_PAUSE=1   ne pas attendre une touche à la fin (double-clic)
#
# Compatible bash 3.2 (macOS). Aucune dépendance supplémentaire.
set -Eeuo pipefail

TOTAL_STEPS=7
CURRENT_STEP=0

step() {
  CURRENT_STEP="$1"
  shift
  echo ""
  echo "[$CURRENT_STEP/$TOTAL_STEPS] $*"
}

die() {
  echo "ERREUR : $*" >&2
  exit 1
}

on_error() {
  local code=$?
  echo "" >&2
  echo "ERREUR : échec à l'étape [$CURRENT_STEP/$TOTAL_STEPS] (ligne $1, code $code)." >&2
  echo "Le bundle n'a pas été finalisé. Corrigez le problème puis relancez Generate_App.command." >&2
  exit "$code"
}
trap 'on_error $LINENO' ERR

# ---------------------------------------------------------------------------
# 1. Dossier projet
# ---------------------------------------------------------------------------
step 1 "Localisation du dossier projet"
cd "$(dirname "$0")"
PROJECT_DIR="$(pwd -P)"
echo "    Projet : $PROJECT_DIR"

APP_NAME="MacTorrentUpdater"
BUNDLE_ID="local.mactorrentupdater.app"
DIST_DIR="$PROJECT_DIR/dist"
BUILD_DIR="$PROJECT_DIR/build"
APP_PATH="$DIST_DIR/$APP_NAME.app"
VENV_PY="$PROJECT_DIR/.venv/bin/python"

# ---------------------------------------------------------------------------
# 2. Vérifications préalables
# ---------------------------------------------------------------------------
step 2 "Vérification de l'environnement"

[ "$(uname -s)" = "Darwin" ] || die "ce script ne fonctionne que sous macOS."

for tool in sips iconutil codesign xattr plutil clang; do
  command -v "$tool" >/dev/null 2>&1 || die "outil macOS manquant : $tool"
done

[ -f "$PROJECT_DIR/app/main.py" ] || die "app/main.py introuvable (dossier projet incorrect ?)."
[ -f "$PROJECT_DIR/run.sh" ] || die "run.sh introuvable."
[ -f "$PROJECT_DIR/tools/make_icon.py" ] || die "tools/make_icon.py introuvable."

if [ ! -x "$VENV_PY" ]; then
  echo "    .venv absent : tentative de création avec python3.12..."
  PY312="$(command -v python3.12 || true)"
  if [ -z "$PY312" ] && [ -x /opt/homebrew/bin/python3.12 ]; then
    PY312=/opt/homebrew/bin/python3.12
  fi
  if [ -z "$PY312" ]; then
    die ".venv/bin/python introuvable et python3.12 absent.
       Lancez d'abord ./MacTorrentUpdater.command (ou ./run.sh) une fois pour créer l'environnement,
       ou installez Python 3.12 (brew install python@3.12)."
  fi
  "$PY312" -m venv "$PROJECT_DIR/.venv"
  "$VENV_PY" -m pip install -r "$PROJECT_DIR/requirements.txt"
fi

if ! "$VENV_PY" -c "import PySide6" >/dev/null 2>&1; then
  die "PySide6 n'est pas importable dans .venv.
       Lancez d'abord ./run.sh une fois pour installer les dépendances
       (ou : .venv/bin/python -m pip install -r requirements.txt)."
fi
echo "    OK ($("$VENV_PY" -V 2>&1))"

# ---------------------------------------------------------------------------
# 3. Version
# ---------------------------------------------------------------------------
step 3 "Lecture de la version"
[ -f "$PROJECT_DIR/VERSION" ] || die "fichier VERSION introuvable."
# <VERSION>.<commits depuis le dernier changement de VERSION> (app/core/app_version.py)
APP_VERSION="$(cd "$PROJECT_DIR" && "$VENV_PY" -m app.core.app_version)"
case "$APP_VERSION" in
  ''|*[!0-9.]*) die "VERSION invalide : '$APP_VERSION' (attendu : 1.2.3)." ;;
esac
BUILD_NUMBER="$(git -C "$PROJECT_DIR" rev-list --count HEAD 2>/dev/null || true)"
case "$BUILD_NUMBER" in
  ''|*[!0-9]*) BUILD_NUMBER=1 ;;
esac
echo "    Version $APP_VERSION (build $BUILD_NUMBER)"
APP_PATH="$DIST_DIR/$APP_NAME $APP_VERSION.app"

# ---------------------------------------------------------------------------
# 4. Icône
# ---------------------------------------------------------------------------
step 4 "Génération de l'icône"
ICON_WORK="$BUILD_DIR/icon"
ICNS_FILE="$BUILD_DIR/AppIcon.icns"
rm -rf "$ICON_WORK"
mkdir -p "$ICON_WORK"
QT_QPA_PLATFORM=offscreen "$VENV_PY" "$PROJECT_DIR/tools/make_icon.py" "$ICON_WORK"
iconutil -c icns "$ICON_WORK/AppIcon.iconset" -o "$ICNS_FILE"
[ -s "$ICNS_FILE" ] || die "AppIcon.icns vide ou absent."
echo "    $ICNS_FILE"

# ---------------------------------------------------------------------------
# 5. Bundle
# ---------------------------------------------------------------------------
step 5 "Construction du bundle"

# Garde avant suppression : le chemin doit être exactement <projet>/dist/MacTorrentUpdater <version>.app
case "$APP_PATH" in
  */dist/"$APP_NAME $APP_VERSION.app") ;;
  *) die "chemin de bundle inattendu, suppression refusée : $APP_PATH" ;;
esac
[ -n "$PROJECT_DIR" ] && [ "$PROJECT_DIR" != "/" ] || die "dossier projet invalide."
[ "$APP_PATH" = "$PROJECT_DIR/dist/$APP_NAME $APP_VERSION.app" ] || die "incohérence de chemin : $APP_PATH"

if [ -e "$APP_PATH" ] || [ -L "$APP_PATH" ]; then
  rm -rf "$APP_PATH"
fi
mkdir -p "$APP_PATH/Contents/MacOS" "$APP_PATH/Contents/Resources"

cp "$ICNS_FILE" "$APP_PATH/Contents/Resources/AppIcon.icns"
printf '%s\n' "$PROJECT_DIR" > "$APP_PATH/Contents/Resources/project_path"

# Le script de lancement vit dans Resources/ ; l'exécutable du bundle (Contents/MacOS)
# est un petit binaire natif qui le lance en processus fils (voir plus bas).
LAUNCH_SCRIPT="$APP_PATH/Contents/Resources/launch.sh"
cat > "$LAUNCH_SCRIPT" <<'LAUNCHER_EOF'
#!/bin/bash
# Script de lancement de MacTorrentUpdater.app (généré par Generate_App.command).
# Un .app lancé depuis le Finder a pour CWD « / » et un PATH minimal.
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
PATH_FILE="$SELF_DIR/project_path"

PROJECT_DIR=""
if [ -f "$PATH_FILE" ]; then
  IFS= read -r PROJECT_DIR < "$PATH_FILE" || true
fi

if [ -z "$PROJECT_DIR" ] || [ ! -d "$PROJECT_DIR" ] || [ ! -x "$PROJECT_DIR/run.sh" ]; then
  MSG="Dossier projet introuvable : ${PROJECT_DIR:-(non défini)}

Relancez Generate_App.command depuis le dossier du projet pour régénérer l'application."
  osascript -e 'on run argv' \
            -e 'display dialog (item 1 of argv) with title "MacTorrentUpdater" buttons {"OK"} default button "OK" with icon stop' \
            -e 'end run' "$MSG" >/dev/null 2>&1 || true
  exit 1
fi

cd "$PROJECT_DIR" || exit 1

# Accès au dossier projet refusé (ex. protection macOS de ~/Documents) : on
# prévient l'utilisateur au lieu d'échouer silencieusement.
if ! mkdir -p data/logs 2>/dev/null || ! : >> data/logs/launcher.log 2>/dev/null; then
  MSG="Impossible d'écrire dans :
$PROJECT_DIR/data/logs

macOS bloque probablement l'accès à ce dossier. Autorisez MacTorrentUpdater dans Réglages Système > Confidentialité et sécurité > Fichiers et dossiers (ou Accès complet au disque), ou déplacez le projet hors de Documents puis relancez Generate_App.command."
  osascript -e 'on run argv' \
            -e 'display dialog (item 1 of argv) with title "MacTorrentUpdater" buttons {"OK"} default button "OK" with icon stop' \
            -e 'end run' "$MSG" >/dev/null 2>&1 || true
  exit 1
fi
exec ./run.sh >> data/logs/launcher.log 2>&1
LAUNCHER_EOF
chmod +x "$LAUNCH_SCRIPT"

# Exécutable natif du bundle. Pourquoi : si l'exécutable était un script bash, macOS
# attribuerait les accès protégés (~/Documents...) à /bin/bash et non au .app, donc
# l'autorisation « Accès complet au disque » donnée au bundle n'aurait aucun effet.
# Le binaire reste vivant comme processus parent (pas de exec) afin que le bundle
# soit le « processus responsable » de bash puis de Python.
LAUNCHER="$APP_PATH/Contents/MacOS/$APP_NAME"
LAUNCHER_C="$BUILD_DIR/launcher.c"
cat > "$LAUNCHER_C" <<'C_EOF'
#include <errno.h>
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <signal.h>
#include <spawn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
static volatile pid_t child_pid = 0;

static void forward_signal(int sig) {
    if (child_pid > 0) kill(child_pid, sig);
}

int main(void) {
    char exe[PATH_MAX];
    uint32_t size = sizeof(exe);
    if (_NSGetExecutablePath(exe, &size) != 0) return 1;
    char real[PATH_MAX];
    if (!realpath(exe, real)) return 1;
    char *macos_dir = dirname(real); /* .../Contents/MacOS */

    char script[PATH_MAX];
    if (snprintf(script, sizeof(script), "%s/../Resources/launch.sh", macos_dir) >= (int)sizeof(script)) return 1;

    char *argv[] = {"/bin/bash", script, NULL};
    signal(SIGTERM, forward_signal);
    signal(SIGINT, forward_signal);
    signal(SIGHUP, forward_signal);

    pid_t pid;
    if (posix_spawn(&pid, "/bin/bash", NULL, NULL, argv, environ) != 0) return 1;
    child_pid = pid;

    int status = 0;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) return 1;
    }
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    return 1;
}
C_EOF
clang -O2 -o "$LAUNCHER" "$LAUNCHER_C" || die "échec de compilation du lanceur natif."
chmod +x "$LAUNCHER"

cat > "$APP_PATH/Contents/Info.plist" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>$APP_NAME</string>
    <key>CFBundleDisplayName</key>
    <string>$APP_NAME</string>
    <key>CFBundleIdentifier</key>
    <string>$BUNDLE_ID</string>
    <key>CFBundleVersion</key>
    <string>$BUILD_NUMBER</string>
    <key>CFBundleShortVersionString</key>
    <string>$APP_VERSION</string>
    <key>CFBundleExecutable</key>
    <string>$APP_NAME</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>LSMinimumSystemVersion</key>
    <string>12.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>LSApplicationCategoryType</key>
    <string>public.app-category.utilities</string>
    <key>NSDocumentsFolderUsageDescription</key>
    <string>MacTorrentUpdater stocke ses données, son cache et ses journaux dans le dossier du projet.</string>
    <key>NSAppleEventsUsageDescription</key>
    <string>MacTorrentUpdater utilise AppleScript pour afficher des informations système (menu À propos).</string>
</dict>
</plist>
PLIST_EOF
plutil -lint "$APP_PATH/Contents/Info.plist"

# ---------------------------------------------------------------------------
# 6. Signature ad hoc et quarantaine
# ---------------------------------------------------------------------------
step 6 "Signature ad hoc et nettoyage des attributs étendus"
xattr -cr "$APP_PATH"
codesign --force --deep --sign - "$APP_PATH"
codesign --verify --deep --strict "$APP_PATH"
echo "    Signature vérifiée"

# ---------------------------------------------------------------------------
# 7. Résumé
# ---------------------------------------------------------------------------
step 7 "Terminé"
echo "    Application : $APP_PATH"
echo "    Version     : $APP_VERSION (build $BUILD_NUMBER)"
echo "    Tester      : open \"$APP_PATH\""
echo "    Logs        : $PROJECT_DIR/data/logs/launcher.log"
echo ""
echo "    Limite : l'application dépend de .venv et du dossier projet ci-dessus."
echo "    Si le dossier est déplacé, relancez Generate_App.command."

# Révéler dans le Finder uniquement en session interactive.
if [ -t 1 ]; then
  open -R "$APP_PATH" || true
fi

# Pause uniquement si lancé par double-clic (processus parent = login du Terminal).
if [ -t 0 ] && [ -t 1 ] && [ -z "${GENERATE_APP_NO_PAUSE:-}" ]; then
  PARENT_COMM="$(ps -o comm= -p "$PPID" 2>/dev/null || true)"
  case "$PARENT_COMM" in
    *login)
      echo ""
      read -r -n 1 -s -p "Appuyez sur une touche pour fermer..." || true
      echo ""
      ;;
  esac
fi
