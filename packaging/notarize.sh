# Signature Developer ID + notarisation Apple, sourcé par build_app.sh et setup_notarization.sh (app.conf déjà chargé).
#
# Pourquoi : une app téléchargée (Safari, NAS, AirDrop…) reçoit l'attribut de quarantaine ; macOS ne l'ouvre
# alors que si Apple l'a notarisée, sinon « Apple ne peut pas vérifier qu'il ne contient pas de logiciels
# malveillants ». La notarisation exige un certificat « Developer ID Application » (programme Apple Developer)
# et un profil notarytool : bash packaging/setup_notarization.sh les installe une fois pour toutes.
# Sans eux, le build signe localement (l'app marche sur ce Mac) et prévient que l'alerte apparaîtra ailleurs.

# Nom sans espace ni accent (build_<APP_SLUG>.command, signature_Apple_<APP_SLUG>.command).
APP_SLUG="${APP_SLUG:-$(printf '%s' "${APP_NAME:-app}" | tr -cd '[:alnum:]')}"
NOTARY_PROFILE="${NOTARY_PROFILE:-$(printf '%s' "$APP_SLUG" | tr '[:upper:]' '[:lower:]')-notary}"

# Identité « Developer ID Application » valide ; DEVELOPER_ID (app.conf ou environnement) prioritaire.
developer_id() {
  if [[ -n "${DEVELOPER_ID:-}" ]]; then printf '%s\n' "$DEVELOPER_ID"; return; fi
  security find-identity -v -p codesigning 2>/dev/null \
    | sed -n 's/.*"\(Developer ID Application: [^"]*\)".*/\1/p' | head -1
}

# Profil notarytool enregistré dans le trousseau et accepté par Apple.
notary_ready() {
  xcrun notarytool history --keychain-profile "$NOTARY_PROFILE" >/dev/null 2>&1
}

# Signe chaque binaire Mach-O (de l'intérieur vers l'extérieur), puis le bundle, avec le runtime renforcé
# et un horodatage Apple : les deux sont exigés par la notarisation.
sign_developer_id() {  # $1 app, $2 identité, $3 entitlements
  local app="$1" id="$2" ent="$3" f n=0
  while IFS= read -r -d '' f; do
    if file -b "$f" | grep -q "Mach-O"; then
      codesign --force --options runtime --timestamp --entitlements "$ent" --sign "$id" "$f" >/dev/null
      n=$((n + 1))
    fi
  done < <(find "$app/Contents" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0)
  codesign --force --deep --options runtime --timestamp --entitlements "$ent" --sign "$id" "$app"
  codesign --verify --deep --strict "$app"
  echo "    $n binaire(s) signé(s) avec le runtime renforcé."
}

# Envoie un .zip ou un .dmg à Apple et attend le verdict (quelques minutes). 0 si « Accepted ».
notarize() {  # $1 fichier
  local f="$1" out status id
  out="$(mktemp -t notary)"
  echo "    Envoi à Apple : $(basename "$f") (notarisation, quelques minutes)…"
  xcrun notarytool submit "$f" --keychain-profile "$NOTARY_PROFILE" --wait --output-format plist >"$out" 2>&1 || true
  status="$(plutil -extract status raw -o - "$out" 2>/dev/null || true)"
  id="$(plutil -extract id raw -o - "$out" 2>/dev/null || true)"
  if [[ "$status" != "Accepted" ]]; then
    echo "ERREUR : notarisation refusée (statut : ${status:-aucune réponse})." >&2
    if [[ -n "$id" ]]; then
      echo "  Rapport d'Apple :" >&2
      xcrun notarytool log "$id" --keychain-profile "$NOTARY_PROFILE" 2>&1 | head -80 >&2 || true
    else
      sed -n '1,20p' "$out" >&2
    fi
    rm -f "$out"
    return 1
  fi
  rm -f "$out"
  echo "    Notarisation acceptée par Apple."
}

# Notarise l'app puis agrafe le ticket dans l'app : Gatekeeper l'accepte même hors ligne.
notarize_app() {  # $1 app, $2 dossier de travail
  local app="$1" zip="$2/notarize-app.zip"
  rm -f "$zip"
  ditto -c -k --keepParent "$app" "$zip"
  notarize "$zip" || { rm -f "$zip"; return 1; }
  rm -f "$zip"
  xcrun stapler staple "$app" >/dev/null
  xcrun stapler validate "$app" >/dev/null
}

# Verdict de Gatekeeper, tel qu'un autre Mac le rendra après téléchargement.
gatekeeper_verdict() {  # $1 app ou dmg
  if [[ "$1" == *.dmg ]]; then
    spctl -a -t open --context context:primary-signature -vv "$1" 2>&1 | sed -n '1,2p'
  else
    spctl -a -t exec -vv "$1" 2>&1 | sed -n '1,2p'
  fi
}

not_notarized_warning() {
  cat >&2 <<TXT

  ⚠ APP NON NOTARISÉE PAR APPLE
    Sur ce Mac elle s'ouvre normalement. Sur un autre Mac, après un téléchargement (Safari, NAS…),
    macOS affichera « Apple ne peut pas vérifier qu'il ne contient pas de logiciels malveillants ».
    Pour que cela n'arrive plus : double-cliquez sur « signature_Apple_$APP_SLUG.command »
    (compte Apple Developer requis, une seule fois), puis relancez le build.
    En attendant, sur l'autre Mac : voir « Lisez-moi.txt » dans l'image disque.
TXT
}
