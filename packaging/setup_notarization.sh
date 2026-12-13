#!/usr/bin/env bash
# Prépare ce Mac, une seule fois, à produire des apps notarisées par Apple (plus jamais d'alerte
# « Apple ne peut pas vérifier… » sur les autres Mac). Interactif ; rien n'est envoyé sans votre accord.
#
# Prérequis : être membre du programme Apple Developer (https://developer.apple.com/programs/, payant).
# Étapes : 1. certificat « Developer ID Application » dans le trousseau ;
#          2. profil notarytool (identifiant Apple + équipe + mot de passe d'app) dans le trousseau.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$HERE/app.conf"
# shellcheck source=notarize.sh
source "$HERE/notarize.sh"
KEYCHAIN="$HOME/Library/Keychains/login.keychain-db"
WORK="$HOME/Library/Application Support/$APP_SLUG/signature"
G2_URL="https://www.apple.com/certificateauthority/DeveloperIDG2CA.cer"

ask() { local r; read -r -p "$1 " r; printf '%s' "$r"; }

echo "=== 1/2 Certificat « Developer ID Application » ==="
dev="$(developer_id)"
if [[ -n "$dev" ]]; then
  echo "✅ Déjà présent : $dev"
else
  echo "Aucun certificat Developer ID dans le trousseau."
  echo "Il s'obtient avec un compte Apple Developer (programme payant). Voulez-vous le créer maintenant ?"
  [[ "$(ask '(o/N)')" =~ ^[oOyY]$ ]] || { echo "Abandon : rien n'a été modifié."; exit 1; }
  mkdir -p "$WORK"; chmod 700 "$WORK"
  key="$WORK/developer_id.key"; csr="$WORK/developer_id.csr"
  if [[ ! -f "$key" ]]; then
    email="$(ask 'Adresse e-mail de votre compte Apple Developer :')"
    name="$(ask 'Votre nom (tel qu'"'"'enregistré chez Apple) :')"
    # Clé privée générée et gardée sur ce Mac uniquement ; seule la demande (CSR) part chez Apple.
    openssl req -new -newkey rsa:2048 -nodes -keyout "$key" -out "$csr" \
      -subj "/emailAddress=$email/CN=$name/C=FR" 2>/dev/null
    chmod 600 "$key"
  fi
  echo
  echo "Demande de certificat créée : $csr"
  echo "Sur la page qui s'ouvre : « Developer ID Application » > Continue > choisissez le fichier .csr ci-dessus"
  echo "(il est sélectionné dans le Finder) > Continue > Download."
  open -R "$csr" || true
  open "https://developer.apple.com/account/resources/certificates/add" || true
  cer="$(ask 'Glissez ici le fichier .cer téléchargé, puis Entrée :')"
  cer="${cer%\"}"; cer="${cer#\"}"; cer="${cer//\\ / }"; cer="${cer% }"
  [[ -f "$cer" ]] || { echo "❌ Fichier introuvable : $cer"; exit 1; }
  # Autorité intermédiaire d'Apple (sans elle, le certificat n'est pas reconnu comme valide).
  curl -fsSL "$G2_URL" -o "$WORK/DeveloperIDG2CA.cer"
  security import "$WORK/DeveloperIDG2CA.cer" -k "$KEYCHAIN" >/dev/null 2>&1 || true
  security import "$key" -k "$KEYCHAIN" -T /usr/bin/codesign >/dev/null
  security import "$cer" -k "$KEYCHAIN" -T /usr/bin/codesign >/dev/null
  dev="$(developer_id)"
  [[ -n "$dev" ]] || { echo "❌ Certificat importé mais non reconnu comme valide : vérifiez qu'il s'agit bien"
                        echo "   d'un « Developer ID Application » (pas « Apple Development »)."; exit 1; }
  rm -f "$key"                              # désormais dans le trousseau
  echo "✅ Certificat installé : $dev"
fi

echo
echo "=== 2/2 Accès à la notarisation (profil « $NOTARY_PROFILE ») ==="
if notary_ready; then
  echo "✅ Déjà configuré."
else
  echo "Il faut un « mot de passe pour app » (pas celui de votre compte Apple) :"
  echo "  https://account.apple.com > Connexion et sécurité > Mots de passe pour app > +"
  echo "et votre identifiant d'équipe (Team ID, 10 caractères) : https://developer.apple.com/account > Membership."
  open "https://account.apple.com/account/manage" || true
  # notarytool demande lui-même identifiant Apple, Team ID et mot de passe d'app, et les range dans le trousseau.
  xcrun notarytool store-credentials "$NOTARY_PROFILE"
  notary_ready || { echo "❌ Profil enregistré mais refusé par Apple : vérifiez les trois valeurs."; exit 1; }
  echo "✅ Profil enregistré."
fi

echo
echo "C'est prêt : chaque build (build_$APP_SLUG.command) signera, notarisera et agrafera"
echo "automatiquement l'app et son image disque. Plus aucune alerte de sécurité sur les autres Mac."
