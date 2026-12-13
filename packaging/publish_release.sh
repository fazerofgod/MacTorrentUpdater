#!/usr/bin/env bash
# Publie une version complète sur GitHub (jamais lancé automatiquement).
# Usage : bash packaging/publish_release.sh [--beta] [--notes-file F] [--yes] [--dry-run]
#                                           [--skip-tests] [--skip-build] [--no-git]
# Pipeline : vérifications (gh, visibilité du dépôt, release existante, CHANGELOG, git) -> tests (TEST_ARGS)
#   -> build (python : Apple Silicon puis Intel ; swiftpm : un .app universel) via packaging/build_app.sh
#   -> vérification des .dmg
#   -> SHA256SUMS.txt -> récapitulatif + confirmation -> tag annoté, push, release en brouillon,
#   upload des fichiers (--clobber), puis publication.
#   --beta        pré-version (« prerelease ») : proposée seulement au canal « beta » de l'app
#   --notes-file  notes de version (markdown) ; sinon RELEASE_NOTES.md, sinon la section « ## X.Y.Z » de
#                 CHANGELOG.md, sinon saisie au clavier
#   --yes         ne demande aucune confirmation (les situations risquées font alors échouer le script)
#   --dry-run     affiche toutes les commandes (git, gh) sans rien exécuter ni modifier (tests et build sautés)
#   --skip-tests  ne lance pas les tests       --skip-build  réutilise les .dmg déjà présents dans dist/
#   --no-git      ni commit, ni tag, ni push : gh crée le tag lui-même à la publication
# Reprise : si la release existe en brouillon (échec après sa création), relancer la même commande.
# Prérequis : `gh` (https://cli.github.com) installé et authentifié (`gh auth login`).
# Variables (tests) : PUBLISH_DIST=dossier des .dmg (défaut : dist/), PUBLISH_ROOT=racine du dépôt git/CHANGELOG.
# Noms des assets (sans espace, GitHub les remplacerait) : <AppSlug>-vX.Y.Z-arm64.dmg et -x86_64.dmg
#   (pile swiftpm : <AppSlug>-vX.Y.Z-universal.dmg).
# Clés app.conf : REPO (obligatoire ici), TEST_ARGS (défaut « -m pytest -q tests »), TEST_REQUIREMENTS
#   (défaut requirements-dev.txt s'il existe), PY_BUILD_PYTHON.
set -euo pipefail

case "${1:-}" in -h|--help) sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; exit 0 ;; esac
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ROOT="$(cd "$HERE/.." && pwd)"
ROOT="${PUBLISH_ROOT:-$APP_ROOT}"
# shellcheck source=/dev/null
source "$HERE/app.conf"
: "${APP_NAME:?APP_NAME manquant dans app.conf}" "${VERSION:?VERSION manquant dans app.conf}"
APP_SLUG="$(printf '%s' "$APP_NAME" | tr -cd '[:alnum:]')"
STACK="${STACK:-python}"
if [[ -z "${REPO:-}" ]]; then
  echo "Erreur : REPO n'est pas défini dans packaging/app.conf : publication refusée." >&2
  echo "  Créez le dépôt GitHub puis renseignez REPO=\"compte/depot\" (ligne commentée dans app.conf)." >&2
  exit 1
fi
DIST="${PUBLISH_DIST:-$APP_ROOT/dist}"
TAG="v$VERSION"

BETA=0; YES=0; DRY=0; NOTES_FILE=""; SKIP_TESTS=0; SKIP_BUILD=0; NO_GIT=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --beta) BETA=1 ;;
    --yes) YES=1 ;;
    --dry-run) DRY=1 ;;
    --skip-tests) SKIP_TESTS=1 ;;
    --skip-build) SKIP_BUILD=1 ;;
    --no-git) NO_GIT=1 ;;
    --notes-file) shift; NOTES_FILE="${1:-}"; [[ -n "$NOTES_FILE" ]] || { echo "--notes-file demande un fichier." >&2; exit 2; } ;;
    *) echo "Option inconnue : $1 (attendu : --beta, --notes-file F, --yes, --dry-run, --skip-tests, --skip-build, --no-git)" >&2; exit 2 ;;
  esac
  shift
done

NOTES=""; STAGE=""; PUBLISHING=0
cleanup() {
  local rc=$?
  [[ -n "$NOTES" ]] && rm -f "$NOTES"
  [[ -n "$STAGE" ]] && rm -rf "$STAGE"
  if [[ $rc -ne 0 && $PUBLISHING -eq 1 ]]; then
    echo "La publication s'est arrêtée en cours de route : la release $TAG est restée en brouillon." >&2
    echo "Il suffit de relancer la même commande : le brouillon sera repris (fichiers renvoyés puis publiés)." >&2
  fi
}
trap cleanup EXIT
die() { echo "Erreur : $*" >&2; exit 1; }
ask() { local r=""; read -r -p "$1 (o/N) " r || true; [[ "$r" =~ ^[oOyY]$ ]]; }
# Exécute, ou affiche seulement avec --dry-run.
run() { if [[ $DRY -eq 1 ]]; then echo "  (--dry-run) $*"; else "$@"; fi; }
git_() { git -C "$ROOT" "$@"; }

# --- b. Vérifications préalables ---------------------------------------------------------------------
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]] || die "VERSION=\"$VERSION\" (app.conf) doit être X.Y.Z ou X.Y.Z-beta.N."
if [[ "$VERSION" == *-* && $BETA -eq 0 ]]; then die "VERSION $VERSION est une pré-version : ajoutez --beta."; fi
if [[ "$VERSION" != *-* && $BETA -eq 1 ]]; then die "--beta demande une VERSION de pré-version (X.Y.Z-beta.N), pas $VERSION."; fi

command -v gh >/dev/null 2>&1 || die "« gh » n'est pas installé (brew install gh), puis « gh auth login »."
gh auth status >/dev/null 2>&1 || die "« gh » n'est pas authentifié : lancez « gh auth login »."

VISIBILITY="$(gh repo view "$REPO" --json visibility --jq .visibility 2>/dev/null || true)"
VISIBILITY="$(printf '%s' "${VISIBILITY:-inconnue}" | tr '[:lower:]' '[:upper:]')"
if [[ "$VISIBILITY" == "PRIVATE" ]]; then
  echo "ATTENTION : le dépôt $REPO est PRIVÉ : les visiteurs et la mise à jour intégrée ne pourront pas télécharger cette release." >&2
  if [[ $YES -eq 0 ]]; then ask "Continuer malgré tout ?" || { echo "Annulé."; exit 1; }; fi
fi

RESUME=0
if REL_DRAFT="$(gh release view "$TAG" --repo "$REPO" --json isDraft --jq .isDraft 2>/dev/null)"; then
  if [[ "$REL_DRAFT" == "true" ]]; then
    RESUME=1; echo "Un brouillon $TAG existe déjà : reprise (fichiers renvoyés avec --clobber, puis publication)."
  else
    die "la release $TAG existe déjà et est publiée sur $REPO."
  fi
fi

if [[ -z "$NOTES_FILE" ]] && ! { [[ -f "$ROOT/CHANGELOG.md" ]] && grep -E "^## " "$ROOT/CHANGELOG.md" | grep -qF "$VERSION"; }; then
  echo "CHANGELOG.md n'a pas de section « ## … $VERSION » : le « [Non publié] » n'a pas été renommé." >&2
  if [[ $YES -eq 1 ]]; then
    die "renommez « ## [Non publié] » en « ## $VERSION — AAAA-MM-JJ » dans CHANGELOG.md, commitez, puis relancez (ou passez --notes-file)."
  fi
  ask "Publier quand même sans notes issues du CHANGELOG ?" || { echo "Annulé."; exit 1; }
fi

# --- c. Git ------------------------------------------------------------------------------------------
BRANCH=""
if [[ $NO_GIT -eq 0 ]]; then
  git_ rev-parse --git-dir >/dev/null 2>&1 || die "$ROOT n'est pas un dépôt git (ou utilisez --no-git)."
  git_ remote get-url origin >/dev/null 2>&1 || die "le dépôt git n'a pas de remote « origin »."
  BRANCH="$(git_ symbolic-ref --short -q HEAD || true)"
  [[ -n "$BRANCH" ]] || die "HEAD détaché : placez-vous sur une branche."
  if [[ "$BRANCH" != "main" ]]; then
    echo "ATTENTION : la branche courante est « $BRANCH » (et non « main »)." >&2
    if [[ $YES -eq 0 ]]; then ask "Publier depuis « $BRANCH » ?" || { echo "Annulé."; exit 1; }; fi
  fi
  if [[ -n "$(git_ status --porcelain)" ]]; then
    echo "Modifications non commitées :"; git_ status --short
    if [[ $DRY -eq 1 ]]; then
      echo "  (--dry-run) git add -A && git commit -m \"Version $VERSION\""
    elif [[ $YES -eq 1 ]]; then
      die "des modifications ne sont pas commitées (liste ci-dessus) : commitez-les, ou lancez sans --yes pour les commiter en « Version $VERSION »."
    else
      ask "Tout commiter avec le message « Version $VERSION » ?" || { echo "Annulé."; exit 1; }
      git_ add -A && git_ commit -q -m "Version $VERSION"
    fi
  fi
  if git_ rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
    [[ "$(git_ rev-list -n1 "$TAG")" == "$(git_ rev-parse HEAD)" ]] || die "le tag $TAG existe déjà et ne pointe pas sur HEAD."
  fi
fi

# --- d. Tests ----------------------------------------------------------------------------------------
if [[ $SKIP_TESTS -eq 0 ]]; then
  if [[ "$STACK" == "swiftpm" ]]; then
    echo "==> Tests (swift test)"
    if [[ $DRY -eq 1 ]]; then echo "  (--dry-run) swift test"
    else (cd "$APP_ROOT/${SWIFT_PACKAGE_DIR:-.}" && swift test) || die "les tests échouent : publication abandonnée."; fi
  else
    TEST_ARGS="${TEST_ARGS:--m pytest -q tests}"
    TEST_REQ="${TEST_REQUIREMENTS:-}"
    [[ -n "$TEST_REQ" || ! -f "$APP_ROOT/requirements-dev.txt" ]] || TEST_REQ="requirements-dev.txt"
    echo "==> Tests (python $TEST_ARGS, venv dédié build/.venv-test)"
    TEST_VENV="$APP_ROOT/build/.venv-test"
    if [[ $DRY -eq 1 ]]; then
      echo "  (--dry-run) python3.12 -m venv $TEST_VENV && pip install -r ${PY_REQUIREMENTS:-requirements.txt} ${TEST_REQ}"
      echo "  (--dry-run) $TEST_VENV/bin/python $TEST_ARGS"
    else
      PYBIN=""
      for cand in "${PY_BUILD_PYTHON:-}" /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 "$(command -v python3.12 || true)"; do
        [[ -n "$cand" && -x "$cand" ]] && { PYBIN="$cand"; break; }
      done
      [[ -n "$PYBIN" ]] || die "Python 3.12 introuvable (installeur python.org) pour les tests."
      # Venv recréé si son Python n'est plus le bon (même logique que le build).
      if [[ -x "$TEST_VENV/bin/python" && "$("$TEST_VENV/bin/python" -c 'import sys; print(sys.base_prefix)')" != "$("$PYBIN" -c 'import sys; print(sys.base_prefix)')" ]]; then rm -rf "$TEST_VENV"; fi
      [[ -x "$TEST_VENV/bin/python" ]] || "$PYBIN" -m venv "$TEST_VENV" || die "création du venv de test impossible."
      for req in "${PY_REQUIREMENTS:-requirements.txt}" $TEST_REQ; do
        [[ -f "$APP_ROOT/$req" ]] || continue
        "$TEST_VENV/bin/python" -m pip install -q -r "$APP_ROOT/$req" || die "installation de $req impossible."
      done
      # shellcheck disable=SC2086
      (cd "$APP_ROOT" && "$TEST_VENV/bin/python" $TEST_ARGS) || die "les tests échouent : publication abandonnée."
    fi
  fi
fi

# --- e. Build ----------------------------------------------------------------------------------------
if [[ $SKIP_BUILD -eq 0 ]]; then
  if [[ "$STACK" == "swiftpm" ]]; then
    echo "==> Build universel"
    if [[ $DRY -eq 1 ]]; then echo "  (--dry-run) bash packaging/build_app.sh"
    else (cd "$APP_ROOT" && bash packaging/build_app.sh) || die "le build a échoué (détails ci-dessus)."; fi
  else
    echo "==> Build Apple Silicon puis Intel"
    if [[ $DRY -eq 1 ]]; then
      echo "  (--dry-run) bash packaging/build_app.sh"; echo "  (--dry-run) bash packaging/build_app.sh --intel"
    else
      if ! arch -x86_64 /usr/bin/true 2>/dev/null; then
        echo "Rosetta n'est pas installé : il permet de construire la version Intel sur ce Mac." >&2
        [[ $YES -eq 0 ]] || die "installez Rosetta : softwareupdate --install-rosetta --agree-to-license"
        ask "L'installer maintenant ?" || die "Rosetta est requis pour la version Intel."
        softwareupdate --install-rosetta --agree-to-license || die "installation de Rosetta impossible."
      fi
      (cd "$APP_ROOT" && bash packaging/build_app.sh) || die "le build Apple Silicon a échoué (détails ci-dessus)."
      (cd "$APP_ROOT" && bash packaging/build_app.sh --intel) || die "le build Intel a échoué (détails ci-dessus)."
    fi
  fi
fi

# --- f. Vérification des .dmg, noms d'assets, empreintes, notes ---------------------------------------
if [[ "$STACK" == "swiftpm" ]]; then
  LOCALS=("$DIST/$APP_NAME v$VERSION (Universel).dmg"); ASSETS=("$APP_SLUG-v$VERSION-universal.dmg")
else
  LOCALS=("$DIST/$APP_NAME v$VERSION (Apple Silicon).dmg" "$DIST/$APP_NAME v$VERSION (Intel).dmg")
  ASSETS=("$APP_SLUG-v$VERSION-arm64.dmg" "$APP_SLUG-v$VERSION-x86_64.dmg")
fi
VIRTUAL=0; [[ $DRY -eq 1 && $SKIP_BUILD -eq 0 ]] && VIRTUAL=1   # dry-run sans build : les .dmg n'existent pas encore

dmg_version() {
  local mnt v; mnt="$(mktemp -d /tmp/appbundle-pub.XXXX)"
  if ! hdiutil attach -quiet -readonly -nobrowse -mountpoint "$mnt" "$1" >/dev/null 2>&1; then rmdir "$mnt" 2>/dev/null; echo "?"; return; fi
  v="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$mnt/$APP_NAME.app/Contents/Info.plist" 2>/dev/null || echo "?")"
  hdiutil detach -quiet "$mnt" >/dev/null 2>&1 || true; rmdir "$mnt" 2>/dev/null || true
  echo "$v"
}

FILES=()
if [[ $VIRTUAL -eq 0 ]]; then
  for f in "${LOCALS[@]}"; do [[ -f "$f" ]] || die "image manquante : $f (lancez build_$APP_SLUG.command)."; done
  for f in "${LOCALS[@]}"; do
    v="$(dmg_version "$f")"
    [[ "$v" == "$VERSION" ]] || die "$(basename "$f") contient la version « $v » (app.conf : $VERSION). Reconstruisez les images."
  done
  # Dossier temporaire sur le même volume : liens physiques (repli : copie) aux noms d'assets.
  STAGE="$(mktemp -d "$DIST/.publish.XXXX")"
  for i in "${!LOCALS[@]}"; do
    ln "${LOCALS[$i]}" "$STAGE/${ASSETS[$i]}" 2>/dev/null || cp "${LOCALS[$i]}" "$STAGE/${ASSETS[$i]}"
  done
  ( cd "$STAGE" && shasum -a 256 "${ASSETS[@]}" ) > "$STAGE/SHA256SUMS.txt"
else
  STAGE="$(mktemp -d "${TMPDIR:-/tmp}/appbundle-pub.XXXX")"
  for a in "${ASSETS[@]}"; do printf '(calculées après le build)  %s\n' "$a"; done > "$STAGE/SHA256SUMS.txt"
fi
SUMS="$STAGE/SHA256SUMS.txt"
for a in "${ASSETS[@]}"; do FILES+=("$STAGE/$a"); done
FILES+=("$SUMS")

NOTES="$(mktemp /tmp/appbundle-notes.XXXX)"
if [[ -n "$NOTES_FILE" ]]; then
  [[ -f "$NOTES_FILE" ]] || die "fichier de notes introuvable : $NOTES_FILE"
  cp "$NOTES_FILE" "$NOTES"
elif [[ -f "$ROOT/RELEASE_NOTES.md" ]]; then
  cp "$ROOT/RELEASE_NOTES.md" "$NOTES"
elif [[ -f "$ROOT/CHANGELOG.md" ]] && awk -v v="$VERSION" '
      /^## /{ if (on) exit; on = index($0, v) > 0; next } on{print}' "$ROOT/CHANGELOG.md" | grep -q .; then
  awk -v v="$VERSION" '/^## /{ if (on) exit; on = index($0, v) > 0; next } on{print}' "$ROOT/CHANGELOG.md" > "$NOTES"
elif [[ $YES -eq 0 && $DRY -eq 0 ]]; then
  echo "Notes de version (markdown ; terminez par une ligne vide) :"
  while IFS= read -r line && [[ -n "$line" ]]; do printf '%s\n' "$line" >> "$NOTES"; done
fi
[[ -s "$NOTES" ]] || echo "Release $TAG" > "$NOTES"
{ printf '\n\nEmpreintes SHA-256 :\n\n'; sed 's/^/    /' "$SUMS"; } >> "$NOTES"

# --- g. Récapitulatif et confirmation ----------------------------------------------------------------
TITLE="$APP_NAME $VERSION"
echo "==> Publication"
echo "Dépôt   : $REPO (visibilité : $VISIBILITY)"
echo "Tag     : $TAG$([[ $BETA -eq 1 ]] && echo '  (pré-version)')$([[ $NO_GIT -eq 1 ]] && echo '  (--no-git : créé par gh)')$([[ $RESUME -eq 1 ]] && echo '  (reprise du brouillon)')"
echo "Fichiers:"
for f in "${FILES[@]}"; do
  if [[ -e "$f" && $VIRTUAL -eq 0 ]]; then echo "  - $(basename "$f") ($(du -sh "$f" | cut -f1))"; else echo "  - $(basename "$f")"; fi
done
echo "Notes   :"; sed 's/^/  | /' "$NOTES"
if [[ $DRY -eq 0 && $YES -eq 0 ]]; then ask "Publier cette release sur GitHub ?" || { echo "Annulé."; exit 1; }; fi

# --- h. Publication ----------------------------------------------------------------------------------
[[ $DRY -eq 1 ]] && echo && echo "Commandes qui seraient exécutées :"
if [[ $NO_GIT -eq 0 ]]; then
  if ! git_ rev-parse -q --verify "refs/tags/$TAG" >/dev/null 2>&1; then
    run git -C "$ROOT" tag -a "$TAG" -m "$TITLE"
  fi
  run git -C "$ROOT" push origin "$BRANCH"
  run git -C "$ROOT" push origin "$TAG"
fi
PUBLISHING=1
if [[ $RESUME -eq 0 ]]; then
  CREATE=(gh release create "$TAG" --repo "$REPO" --draft --title "$TITLE" --notes-file "$NOTES")
  [[ $NO_GIT -eq 0 ]] && CREATE+=(--verify-tag)
  [[ $BETA -eq 1 ]] && CREATE+=(--prerelease)
  run "${CREATE[@]}"
fi
run gh release upload "$TAG" "${FILES[@]}" --repo "$REPO" --clobber
EDIT=(gh release edit "$TAG" --repo "$REPO" --draft=false)
[[ $BETA -eq 0 ]] && EDIT+=(--latest)
run "${EDIT[@]}"
PUBLISHING=0
if [[ $DRY -eq 1 ]]; then echo "(--dry-run) Rien n'a été exécuté."; exit 0; fi
echo "OK : release $TAG publiée : $(gh release view "$TAG" --repo "$REPO" --json url --jq .url 2>/dev/null || echo "https://github.com/$REPO/releases/tag/$TAG")"
