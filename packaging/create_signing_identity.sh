#!/usr/bin/env bash
# Crée une identité de signature de code auto-signée (défaut « Local Code Signing », ou SIGN_IDENTITY de app.conf),
# partageable entre toutes vos apps locales : signature stable entre rebuilds,
# donc permissions macOS/TCC conservées. Options : --remove pour la supprimer.
# Variables : KEYCHAIN (défaut : trousseau login), SKIP_TRUST=1 (saute l'étape de confiance).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
[ -f "$HERE/app.conf" ] && source "$HERE/app.conf"
NAME="${SIGN_IDENTITY:-Local Code Signing}"
KEYCHAIN="${KEYCHAIN:-$HOME/Library/Keychains/login.keychain-db}"

case "${1:-}" in
  "") ;;
  --remove)
    if ! security find-identity -p codesigning "$KEYCHAIN" | grep -q "$NAME"; then
      echo "Aucune identité « $NAME » dans $KEYCHAIN."; exit 0
    fi
    security delete-identity -c "$NAME" "$KEYCHAIN"
    echo "Identité « $NAME » supprimée de $KEYCHAIN."
    exit 0 ;;
  *) echo "Option inconnue : $1 (attendu : --remove)" >&2; exit 2 ;;
esac

if security find-identity -p codesigning "$KEYCHAIN" | grep -q "$NAME"; then
  echo "L'identité « $NAME » existe déjà dans $KEYCHAIN : rien à faire."
  exit 0
fi

# LibreSSL du système de préférence ; OpenSSL 3+ nécessite -legacy pour un p12 lisible par le trousseau.
OPENSSL=/usr/bin/openssl
[ -x "$OPENSSL" ] || OPENSSL="$(command -v openssl)"
LEGACY=()
if ! "$OPENSSL" version | grep -qi libressl; then LEGACY=(-legacy); fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
PW="$("$OPENSSL" rand -hex 16)"

cat > "$TMP/openssl.cnf" <<CNF
[req]
distinguished_name = dn
prompt = no
x509_extensions = ext
[dn]
CN = $NAME
[ext]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
CNF

echo "==> Génération de la clé RSA 2048 et du certificat (10 ans)"
"$OPENSSL" req -x509 -newkey rsa:2048 -nodes -days 3650 -config "$TMP/openssl.cnf" \
  -keyout "$TMP/key.pem" -out "$TMP/cert.pem" 2>/dev/null
"$OPENSSL" pkcs12 -export ${LEGACY[@]+"${LEGACY[@]}"} -inkey "$TMP/key.pem" -in "$TMP/cert.pem" \
  -name "$NAME" -out "$TMP/id.p12" -passout "pass:$PW"

echo "==> Import dans $KEYCHAIN"
security import "$TMP/id.p12" -k "$KEYCHAIN" -P "$PW" -T /usr/bin/codesign -T /usr/bin/security

# Évite l'invite « codesign veut utiliser la clé » ; nécessite le mot de passe du trousseau (vide ici = échec toléré).
if security set-key-partition-list -S apple-tool:,apple: -s -k "" "$KEYCHAIN" >/dev/null 2>&1; then
  echo "Liste de partitions de clé mise à jour."
else
  echo "Note : au premier codesign, macOS demandera l'accès à la clé : choisissez « Toujours autoriser »."
fi

if [[ "${SKIP_TRUST:-0}" == "1" ]]; then
  echo "SKIP_TRUST=1 : étape de confiance sautée (codesign signe quand même ; seul « find-identity -v » ne la listera pas)."
else
  echo "==> Confiance pour la signature de code"
  echo "macOS va demander votre mot de passe pour approuver le certificat « $NAME » (signature de code uniquement)."
  security add-trusted-cert -r trustRoot -p codeSign -k "$KEYCHAIN" "$TMP/cert.pem"
fi

echo "==> Identités de signature"
security find-identity -p codesigning "$KEYCHAIN" | grep "$NAME" || true
echo "Terminé. Relancez packaging/build_app.sh (ou le build_*.command) : l'identité sera utilisée automatiquement."
echo "Les permissions (Gestion des apps, notifications) devront être réaccordées UNE dernière fois ; ensuite elles persistent."
echo "Pour supprimer l'identité : bash packaging/create_signing_identity.sh --remove"
