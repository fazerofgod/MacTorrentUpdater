#!/usr/bin/env bash
# Construit « <APP_NAME>.app » à partir de packaging/app.conf, sans Xcode (Command Line Tools suffisent).
# Options : --native (swiftpm : arch de la machine seulement), --install (copie dans ~/Applications),
#           --dmg (image disque : faite par défaut ; --no-dmg pour l'éviter), --open (ouvre l'app à la fin),
#           --intel (pile python : app x86_64 pour Mac Intel, construite sous Rosetta dans build-intel/),
#           -h / --help (cette aide).
# Piles gérées (STACK) : swiftpm (un seul .app universel arm64+x86_64), python (PyInstaller : un build
# par architecture, arm64 natif puis --intel). Clés optionnelles de app.conf : voir SKILL.md (macos-app-bundle).
# Sortie : build/<APP_NAME>.app (build-intel/ pour --intel) et dist/<APP_NAME> v<VERSION> (<archi>).dmg.
set -euo pipefail

case "${1:-}" in -h|--help) sed -n '2,9p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;; esac

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
CONF="$HERE/app.conf"
[ -f "$CONF" ] || { echo "Fichier manquant : $CONF" >&2; exit 1; }
# shellcheck source=/dev/null
source "$CONF"
: "${APP_NAME:?APP_NAME manquant dans app.conf}" "${BUNDLE_ID:?BUNDLE_ID manquant}" "${STACK:?STACK manquant}"
VERSION="${VERSION:-1.0.0}"
# Numérotation sémantique X.Y.Z (pré-version : X.Y.Z-beta.N) : c'est ce que compare le système de mise à jour.
if ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]]; then
  echo "Erreur : VERSION=\"$VERSION\" (app.conf) doit être de la forme X.Y.Z ou X.Y.Z-beta.N." >&2; exit 2
fi
BUILD_NUMBER="${BUILD_NUMBER:-1}"
MIN_OS="${MIN_OS:-14.0}"
SIGN_IDENTITY="${SIGN_IDENTITY:-Local Code Signing}"
APP_SLUG="$(printf '%s' "$APP_NAME" | tr -cd '[:alnum:]')"   # nom des lanceurs build_<APP_SLUG>.command…
EXEC_NAME="${EXEC_NAME:-$APP_SLUG}"
CATEGORY="${CATEGORY:-public.app-category.utilities}"

NATIVE=0; INSTALL=0; DMG=1; OPEN=0; INTEL=0
for a in "$@"; do
  case "$a" in
    --native) NATIVE=1 ;;
    --install) INSTALL=1 ;;
    --dmg) DMG=1 ;;
    --no-dmg) DMG=0 ;;
    --open) OPEN=1 ;;
    --intel) INTEL=1 ;;
    -h|--help) ;;
    *) echo "Option inconnue : $a (attendu : --native, --install, --dmg, --no-dmg, --open, --intel, --help)" >&2; exit 2 ;;
  esac
done
if [[ $INTEL -eq 1 ]]; then
  [[ "$STACK" == "python" ]] || { echo "--intel ne vaut que pour la pile python." >&2; exit 2; }
  # Tout le build (pip, PyInstaller et leurs sous-processus) doit tourner en x86_64 : on se
  # relance sous Rosetta ; la préférence d'architecture est héritée par les processus enfants.
  if [[ "$(uname -m)" != "x86_64" ]]; then
    if ! arch -x86_64 /usr/bin/true 2>/dev/null; then
      echo "Erreur : Rosetta n'est pas installé." >&2
      echo "  Installez-le : softwareupdate --install-rosetta --agree-to-license" >&2
      exit 127
    fi
    exec arch -x86_64 /bin/bash "${BASH_SOURCE[0]}" "$@"
  fi
  BUILD="$ROOT/build-intel"
  # Sous Rosetta, les Command Line Tools (arm64 seulement) ne se chargent pas : relais en natif,
  # en tête du PATH pour servir aussi aux sous-processus de PyInstaller (lipo -thin…).
  if arch -arm64 /usr/bin/true 2>/dev/null; then
    shims="$BUILD/.clt-native"; mkdir -p "$shims"
    for t in swift otool lipo install_name_tool codesign_allocate strip xcrun; do
      printf '#!/bin/bash\nexec arch -arm64 /usr/bin/%s "$@"\n' "$t" > "$shims/$t"; chmod +x "$shims/$t"
    done
    export PATH="$shims:$PATH"
  fi
else
  BUILD="$ROOT/build"
fi
APP="$BUILD/$APP_NAME.app"
mkdir -p "$BUILD"

# ---------------------------------------------------------------- Icône
make_icon() {
  echo "==> Icône"
  local iconset="$BUILD/AppIcon.iconset"
  rm -rf "$iconset"
  if [[ -n "${ICON:-}" && "$ICON" == *.icns ]]; then
    cp "$ROOT/$ICON" "$BUILD/AppIcon.icns"; return
  elif [[ -n "${ICON:-}" ]]; then
    # PNG carré (idéalement 1024×1024) → toutes les tailles via sips.
    mkdir -p "$iconset"
    for base in 16 32 128 256 512; do
      sips -z $base $base "$ROOT/$ICON" --out "$iconset/icon_${base}x${base}.png" >/dev/null
      sips -z $((base * 2)) $((base * 2)) "$ROOT/$ICON" --out "$iconset/icon_${base}x${base}@2x.png" >/dev/null
    done
    iconutil -c icns "$iconset" -o "$BUILD/AppIcon.icns"
  else
    # Icône par défaut : initiales de l'app sur dégradé.
    swift "$HERE/make_icon.swift" "$BUILD" "$APP_NAME"
  fi
  rm -rf "$iconset"
}

# ---------------------------------------------------------------- Info.plist
write_plist() {
  local p="$1"
  cat > "$p" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>$APP_NAME</string>
    <key>CFBundleDisplayName</key><string>$APP_NAME</string>
    <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
    <key>CFBundleExecutable</key><string>$EXEC_NAME</string>
    <key>CFBundleIconFile</key><string>AppIcon</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
    <key>CFBundleShortVersionString</key><string>$VERSION</string>
    <key>CFBundleVersion</key><string>$BUILD_NUMBER</string>
    <key>LSMinimumSystemVersion</key><string>$MIN_OS</string>
    <key>LSApplicationCategoryType</key><string>$CATEGORY</string>
    <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST
  # Clés supplémentaires propres au projet (packaging/Info.extra.plist, dict fusionné).
  if [[ -f "$HERE/Info.extra.plist" ]]; then
    /usr/libexec/PlistBuddy -c "Merge '$HERE/Info.extra.plist'" "$p" >/dev/null
  fi
  plutil -lint "$p" >/dev/null
}

# ---------------------------------------------------------------- Pile Swift (SwiftPM)
build_swiftpm() {
  : "${SWIFT_PRODUCT:?SWIFT_PRODUCT manquant dans app.conf}"
  local pkg="$ROOT/${SWIFT_PACKAGE_DIR:-.}"
  local archs stage="$BUILD/stage"
  if [[ $NATIVE -eq 1 ]]; then archs=("$(uname -m)"); else archs=(arm64 x86_64); fi
  echo "==> Compilation Swift (release : ${archs[*]})"
  rm -rf "$stage"; mkdir -p "$stage"
  local prods=("$SWIFT_PRODUCT")
  # shellcheck disable=SC2206
  if [[ -n "${EXTRA_SWIFT_PRODUCTS:-}" ]]; then prods+=($EXTRA_SWIFT_PRODUCTS); fi
  for prod in "${prods[@]}"; do
    local slices=()
    for a in "${archs[@]}"; do
      # Un build par triple + scratch dédié (--arch multiple exige XCBuild, absent avec les CLT).
      local triple="$a-apple-macosx$MIN_OS" scr="$BUILD/.scratch-$a"
      (cd "$pkg" && swift build -c release --product "$prod" --triple "$triple" --scratch-path "$scr")
      local bin
      bin="$(cd "$pkg" && swift build -c release --product "$prod" --triple "$triple" --scratch-path "$scr" --show-bin-path)/$prod"
      cp "$bin" "$stage/$prod.$a"; slices+=("$stage/$prod.$a")
    done
    if [[ ${#slices[@]} -eq 1 ]]; then cp "${slices[0]}" "$stage/$prod"; else lipo -create "${slices[@]}" -output "$stage/$prod"; fi
  done

  make_icon
  echo "==> Assemblage"
  rm -rf "$APP"
  mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
  cp "$stage/$SWIFT_PRODUCT" "$APP/Contents/MacOS/$EXEC_NAME"
  if [[ -n "${EXTRA_SWIFT_PRODUCTS:-}" ]]; then
    mkdir -p "$APP/Contents/Resources/bin"
    for prod in $EXTRA_SWIFT_PRODUCTS; do cp "$stage/$prod" "$APP/Contents/Resources/bin/$prod"; done
  fi
  # Ressources SwiftPM (bundles *.bundle générés par les cibles avec resources:).
  find "$BUILD/.scratch-${archs[0]}" -path "*/release/*.bundle" -maxdepth 4 -type d 2>/dev/null \
    | while read -r b; do ditto "$b" "$APP/Contents/Resources/$(basename "$b")"; done
  cp "$BUILD/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
  write_plist "$APP/Contents/Info.plist"
  rm -rf "$stage"
}

# ---------------------------------------------------------------- Pile Python (PyInstaller)
build_python() {
  : "${PY_ENTRY:?PY_ENTRY manquant dans app.conf (script principal)}"
  local py="" venv="$BUILD/.venv-build" cand v
  # Python universal2 python.org (Tk 8.6) de préférence : seul capable de produire les deux architectures
  # (le Python Homebrew est compilé pour la version de macOS de cette machine et n'a qu'une architecture).
  # Ordre : PYTHON (forcé, environnement) > PY_BUILD_PYTHON (app.conf) > python.org 3.12 à 3.10 > Homebrew.
  local want_arch; want_arch="$([[ $INTEL -eq 1 ]] && echo x86_64 || uname -m)"
  local cands=("${PYTHON:-}" "${PY_BUILD_PYTHON:-/Library/Frameworks/Python.framework/Versions/3.12/bin/python3}")
  for v in 3.12 3.11 3.10; do cands+=("/Library/Frameworks/Python.framework/Versions/$v/bin/python$v"); done
  if [[ $INTEL -eq 0 ]]; then
    for v in python3.12 python3.11 python3.10; do cands+=("$(command -v "$v" 2>/dev/null || true)"); done
  else
    cands+=(/usr/local/bin/python3.12 /usr/local/bin/python3.11 /usr/local/bin/python3.10)   # Homebrew Intel
  fi
  for cand in "${cands[@]}"; do
    [[ -n "$cand" && -x "$cand" ]] || continue
    # Sous Rosetta (--intel), un Python arm64 seul ne tourne pas : on ne retient que celui qui rend x86_64.
    [[ "$("$cand" -c 'import platform; print(platform.machine())' 2>/dev/null)" == "$want_arch" ]] || continue
    py="$cand"; break
  done
  if [[ -z "$py" ]]; then
    echo "Erreur : aucun Python 3.10 à 3.12 utilisable pour l'architecture $want_arch." >&2
    echo "  Installez Python 3.12 « macOS 64-bit universal2 installer » depuis" >&2
    echo "  https://www.python.org/downloads/macos/ puis relancez ce build (ou renseignez PY_BUILD_PYTHON)." >&2
    exit 127
  fi
  # base_prefix distingue aussi deux Python de même version (Homebrew / python.org).
  local want; want="$("$py" -c 'import sys; print(sys.base_prefix)')"
  echo "==> Environnement de build Python ($("$py" --version 2>&1), $want)"
  if [[ -x "$venv/bin/python" ]] && \
     [[ "$("$venv/bin/python" -c 'import sys; print(sys.base_prefix)' 2>/dev/null)" != "$want" ]]; then
    echo "    (environnement de build créé avec un autre Python : recréé)"
    rm -rf "$venv"
  fi
  [[ -x "$venv/bin/python" ]] || "$py" -m venv "$venv"
  "$venv/bin/python" -m pip install -q --upgrade pip pyinstaller
  local req="${PY_REQUIREMENTS:-requirements.txt}"
  if [[ -f "$ROOT/$req" ]]; then
    # Roues choisies pour MIN_OS et non pour le macOS de cette machine : sinon pip prend p. ex. le
    # numpy « macOS 14 » et l'app ne démarre plus sur les Mac plus anciens.
    local wh="$BUILD/wheels-$(uname -m)"
    rm -rf "$wh"
    "$venv/bin/python" -m pip download -q --only-binary :all: --platform "macosx_${MIN_OS/./_}_$(uname -m)" \
      -d "$wh" -r "$ROOT/$req"
    "$venv/bin/python" -m pip install -q --no-index --find-links "$wh" -r "$ROOT/$req"
    rm -rf "$wh"
  fi

  make_icon
  echo "==> PyInstaller (arch : $(uname -m) ; l'universel exige un Python universal2)"
  local args=(--noconfirm --clean --windowed --name "$APP_NAME" --osx-bundle-identifier "$BUNDLE_ID"
              --icon "$BUILD/AppIcon.icns" --distpath "$BUILD/pyi-dist" --workpath "$BUILD/pyi-work"
              --specpath "$BUILD/pyi-spec")
  # PY_DATA="src:dest src2:dest2" → --add-data (chemins relatifs à la racine du projet).
  for d in ${PY_DATA:-}; do args+=(--add-data "$ROOT/${d%%:*}:${d#*:}"); done
  for m in ${PY_HIDDEN_IMPORTS:-}; do args+=(--hidden-import "$m"); done
  for m in ${PY_COLLECT_ALL:-}; do args+=(--collect-all "$m"); done
  (cd "$ROOT" && "$venv/bin/pyinstaller" "${args[@]}" "$ROOT/$PY_ENTRY")
  rm -rf "$APP"
  mv "$BUILD/pyi-dist/$APP_NAME.app" "$APP"
  rm -rf "$BUILD/pyi-dist" "$BUILD/pyi-work" "$BUILD/pyi-spec"
  local p="$APP/Contents/Info.plist"
  /usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" "$p"
  /usr/libexec/PlistBuddy -c "Add :CFBundleVersion string $BUILD_NUMBER" "$p" 2>/dev/null \
    || /usr/libexec/PlistBuddy -c "Set :CFBundleVersion $BUILD_NUMBER" "$p"
  /usr/libexec/PlistBuddy -c "Add :LSApplicationCategoryType string $CATEGORY" "$p" 2>/dev/null || true
  /usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string $MIN_OS" "$p" 2>/dev/null \
    || /usr/libexec/PlistBuddy -c "Set :LSMinimumSystemVersion $MIN_OS" "$p"
  if [[ -f "$HERE/Info.extra.plist" ]]; then /usr/libexec/PlistBuddy -c "Merge '$HERE/Info.extra.plist'" "$p" >/dev/null; fi
  plutil -lint "$p" >/dev/null
}

# ---------------------------------------------------------------- Dépendances (toutes piles)
check_dependencies() {
  echo "==> Dépendances"
  # Toute bibliothèque liée doit venir du système ou de l'intérieur du bundle (@rpath/@loader_path/@executable_path).
  local bad="" n=0
  while IFS= read -r -d '' f; do
    file -b "$f" | grep -q "Mach-O" || continue
    n=$((n + 1))
    # rpaths vers la toolchain de dev : inutiles hors de cette machine.
    otool -l "$f" | awk '/LC_RPATH/{getline; getline; print $2}' | { grep -E "^/(Library/Developer|Applications/Xcode)" || true; } \
      | sort -u | while read -r rp; do install_name_tool -delete_rpath "$rp" "$f" 2>/dev/null || true; done
    local deps
    deps=$(otool -arch all -L "$f" | grep -E '^[[:space:]]' | awk '{print $1}' \
      | grep -vE '^(/System/Library/|/usr/lib/|@rpath/|@loader_path/|@executable_path/)' || true)
    if [[ -n "$deps" ]]; then bad+="${f#"$APP/"} → $deps"$'\n'; fi
  done < <(find "$APP/Contents" -type f -print0)
  if [[ -n "$bad" ]]; then
    echo "ERREUR : dépendances hors système et hors bundle :" >&2; printf '%s' "$bad" >&2; exit 1
  fi
  echo "OK : $n binaire(s) Mach-O, archs de l'exécutable : $(lipo -archs "$APP/Contents/MacOS/$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$APP/Contents/Info.plist")")"
}

# ---------------------------------------------------------------- Version minimale de macOS
check_min_os() {
  echo "==> Version minimale de macOS (MIN_OS=$MIN_OS)"
  # Un binaire compilé pour un macOS plus récent que MIN_OS empêche l'app de démarrer sur les Mac plus anciens.
  local bad="" worst="$MIN_OS" m
  while IFS= read -r -d '' f; do
    file -b "$f" | grep -q "Mach-O" || continue
    for m in $(otool -arch all -l "$f" | awk '/LC_BUILD_VERSION/{b=1} b&&$1=="minos"{print $2; b=0}' | sort -u); do
      if [[ "$(printf '%s\n' "$MIN_OS" "$m" | sort -V | tail -1)" != "$MIN_OS" ]]; then
        bad+="  macOS $m : ${f#"$APP/"}"$'\n'
        worst="$(printf '%s\n' "$worst" "$m" | sort -V | tail -1)"
      fi
    done
  done < <(find "$APP/Contents" -type f -print0)
  if [[ -n "$bad" ]]; then
    echo "ERREUR : binaires exigeant un macOS plus récent que $MIN_OS (jusqu'à macOS $worst) :" >&2
    printf '%s' "$bad" | sort -V | tail -15 >&2
    echo "  Python Homebrew ? Installez Python 3.12 « universal2 » depuis https://www.python.org/downloads/macos/" >&2
    echo "  Sinon : figer une version plus ancienne du paquet fautif dans requirements.txt." >&2
    exit 1
  fi
  echo "OK : tous les binaires tournent sur macOS $MIN_OS et plus récent."
}

# ---------------------------------------------------------------- Signature
# shellcheck source=notarize.sh
source "$HERE/notarize.sh"
SIGNED_DEV=""; NOTARIZED=0

sign_app() {
  echo "==> Signature"
  local dev
  dev="$(developer_id)"
  if [[ -n "$dev" ]]; then
    echo "Identité « $dev » : signature pour la distribution (runtime renforcé)."
    sign_developer_id "$APP" "$dev" "$HERE/entitlements.plist"
    SIGNED_DEV="$dev"
    if notary_ready; then
      echo "==> Notarisation Apple de l'app"
      # Refus d'Apple = build en échec : mieux vaut aucun fichier qu'une app que les autres Macs bloqueront.
      notarize_app "$APP" "$BUILD" || exit 1
      NOTARIZED=1
      echo "Ticket agrafé : Gatekeeper accepte l'app même hors ligne."
    else
      echo "Profil de notarisation « $NOTARY_PROFILE » absent ou refusé : app signée mais NON notarisée."
      echo "  Pour le créer : signature_Apple_$APP_SLUG.command (ou bash packaging/setup_notarization.sh)."
    fi
    return
  fi
  local id="-"
  # Sans -v : une identité auto-signée non approuvée signe quand même ; signature stable = permissions TCC conservées.
  if security find-identity -p codesigning | grep -q "\"$SIGN_IDENTITY\""; then
    id="$SIGN_IDENTITY"; echo "Identité « $id »."
  else
    echo "Signature ad-hoc (les permissions macOS seront à réaccorder après chaque build)."
  fi
  if [[ -d "$APP/Contents/Resources/bin" ]]; then
    find "$APP/Contents/Resources/bin" -type f -perm -u+x -exec codesign --force --sign "$id" --timestamp=none {} \;
  fi
  codesign --force --deep --sign "$id" --timestamp=none "$APP"
  codesign --verify --deep --strict "$APP"
  echo "Signature vérifiée."
}

# Un seul build à la fois : deux PyInstaller --clean se vident mutuellement leur cache
# (~/Library/Application Support/pyinstaller) et échouent sur un fichier « introuvable ».
# Verrou commun aux builds Apple Silicon et Intel (même cache PyInstaller).
LOCK="$ROOT/build/.build.lock"
mkdir -p "$ROOT/build"
if ! mkdir "$LOCK" 2>/dev/null; then
  other="$(cat "$LOCK/pid" 2>/dev/null || true)"
  if [[ -n "$other" ]] && kill -0 "$other" 2>/dev/null; then
    echo "Erreur : un autre build est déjà en cours (processus $other). Attendez sa fin." >&2
    exit 3
  fi
  echo "    (verrou d'un build interrompu retiré)"
  rm -rf "$LOCK"; mkdir "$LOCK"
fi
echo $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK"' EXIT

case "$STACK" in
  swiftpm) build_swiftpm ;;
  python) build_python ;;
  *) echo "STACK inconnue : $STACK (swiftpm | python)" >&2; exit 2 ;;
esac
check_dependencies
if [[ "${CHECK_MIN_OS:-1}" == "1" ]]; then check_min_os; fi
sign_app

if [[ $INSTALL -eq 1 ]]; then
  echo "==> Installation dans ~/Applications"
  DEST="$HOME/Applications/$APP_NAME.app"
  mkdir -p "$HOME/Applications"; rm -rf "$DEST"; ditto "$APP" "$DEST"
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$DEST"
  echo "Installé : $DEST"
fi
# ---------------------------------------------------------------- Image disque à partager
# Une app .app transférée telle quelle (dossier servi par un NAS, zip naïf) perd ses liens internes :
# signature invalide → « endommagé » chez le destinataire. L'image disque les conserve ; elle contient
# l'app, un installeur (copie + retrait de la quarantaine), un raccourci Applications et un mode d'emploi.
make_dmg() {
  echo "==> Image disque à partager"
  local exe archs label stage dmg mnt
  exe="$APP/Contents/MacOS/$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$APP/Contents/Info.plist")"
  archs="$(lipo -archs "$exe")"
  case "$archs" in
    x86_64) label="Intel" ;;
    arm64) label="Apple Silicon" ;;
    *) label="Universel" ;;
  esac
  stage="$BUILD/dmg-stage"; rm -rf "$stage"; mkdir -p "$stage"
  ditto "$APP" "$stage/$APP_NAME.app"
  sed "s|__APP_NAME__|$APP_NAME|g" "$HERE/installer.command" > "$stage/Installer $APP_NAME.command"
  chmod +x "$stage/Installer $APP_NAME.command"
  ln -s /Applications "$stage/Applications"
  if [[ $NOTARIZED -eq 1 ]]; then
    cat > "$stage/Lisez-moi.txt" <<TXT
$APP_NAME — version $label (macOS $MIN_OS minimum)

Installation : glissez « $APP_NAME » sur « Applications », puis ouvrez-la.
L'app est notarisée par Apple : macOS l'ouvre sans avertissement.
(L'installeur « Installer $APP_NAME.command » fait la même chose en un double-clic.)

Ne partagez pas l'app .app seule (zip, NAS…) : transmettez cette image disque.
TXT
  else
    cat > "$stage/Lisez-moi.txt" <<TXT
$APP_NAME — version $label (macOS $MIN_OS minimum)

Cette app n'est pas notarisée par Apple : après un téléchargement, macOS affiche
« Apple ne peut pas vérifier qu'il ne contient pas de logiciels malveillants ».
Elle n'en contient pas ; pour l'ouvrir quand même :

Méthode 1 (la plus simple) — Terminal, une seule commande :
  1. Glissez « $APP_NAME » sur « Applications ».
  2. Ouvrez Terminal (Applications > Utilitaires) et collez :
       xattr -dr com.apple.quarantine "/Applications/$APP_NAME.app"
  3. Ouvrez l'app normalement.

Méthode 2 — sans Terminal :
  1. Double-cliquez sur « Installer $APP_NAME.command » ; macOS refuse : cliquez sur OK.
  2. Réglages Système > Confidentialité et sécurité > en bas : « Ouvrir quand même », puis
     confirmez avec le mot de passe du Mac. (macOS 14 et avant : clic droit > Ouvrir > Ouvrir.)
  3. L'installeur copie l'app dans Applications, retire la quarantaine et l'ouvre.

Ne partagez pas l'app .app seule (zip, NAS…) : transmettez cette image disque.
TXT
  fi
  # Toutes les images à partager au même endroit, version et plateforme dans le nom :
  # dist/<App> v<VERSION> (Intel|Apple Silicon).dmg (même nom que core.updater.dmg_name).
  mkdir -p "$ROOT/dist"
  dmg="$ROOT/dist/$APP_NAME v$VERSION ($label).dmg"
  rm -f "$dmg" "$ROOT/dist/$APP_NAME ($label).dmg"     # ancienne image sans version : évite de la transmettre par erreur
  hdiutil create -quiet -volname "$APP_NAME v$VERSION ($label)" -srcfolder "$stage" -ov -format UDZO "$dmg"
  rm -rf "$stage"
  if [[ -n "$SIGNED_DEV" ]]; then
    codesign --force --sign "$SIGNED_DEV" --timestamp "$dmg"
    if [[ $NOTARIZED -eq 1 ]]; then
      echo "==> Notarisation Apple de l'image disque"
      notarize "$dmg" || exit 1
      xcrun stapler staple "$dmg" >/dev/null
    fi
  fi
  # Contrôle : l'app de l'image se vérifie et garde ses liens internes.
  mnt="$(mktemp -d /tmp/appbundle-dmg.XXXX)"
  hdiutil attach -quiet -readonly -nobrowse -mountpoint "$mnt" "$dmg"
  local ok=1
  codesign --verify --deep --strict "$mnt/$APP_NAME.app" 2>/dev/null || ok=0
  [[ "$(find "$mnt/$APP_NAME.app" -type l | wc -l)" -eq "$(find "$APP" -type l | wc -l)" ]] || ok=0
  hdiutil detach -quiet "$mnt" || true
  rmdir "$mnt" 2>/dev/null || true
  [[ $ok -eq 1 ]] || { echo "ERREUR : l'app contenue dans l'image disque ne se vérifie pas." >&2; exit 1; }
  echo "Image : $dmg ($(du -sh "$dmg" | cut -f1)) — à transmettre telle quelle"
  if [[ $NOTARIZED -eq 1 ]]; then
    echo "Verdict Gatekeeper (comme sur un autre Mac) : $(gatekeeper_verdict "$dmg" | tr '\n' ' ')"
  fi
}
if [[ $DMG -eq 1 ]]; then make_dmg; fi
echo "OK : $APP ($(du -sh "$APP" | cut -f1))"
if [[ $NOTARIZED -eq 1 ]]; then
  echo "✅ Notarisée par Apple : aucun Mac n'affichera d'alerte à l'ouverture."
else
  not_notarized_warning
fi
if [[ $OPEN -eq 1 ]]; then
  pkill -x "$EXEC_NAME" 2>/dev/null || true
  open "$APP"
fi
