#!/usr/bin/env bash
# Double-clic : construit « MacTorrentUpdater » puis son image disque (.dmg) dans dist/.
#  - pile python : les deux versions, l'une après l'autre (verrou commun dans build_app.sh) :
#    Apple Silicon dans build/, Intel sous Rosetta dans build-intel/ ;
#    résultat : dist/MacTorrentUpdater vX.Y.Z (Apple Silicon).dmg et dist/MacTorrentUpdater vX.Y.Z (Intel).dmg
#    (prérequis : Rosetta et un Python 3.12 universal2 de l'installeur python.org) ;
#  - pile swiftpm : un seul .app universel (arm64 + x86_64), pas de Rosetta ;
#    résultat : dist/MacTorrentUpdater vX.Y.Z (Universel).dmg.
# X.Y.Z : VERSION de packaging/app.conf. Options transmises à packaging/build_app.sh : --install, --no-dmg
# Signature Apple : si ce Mac a un certificat Developer ID et un profil de notarisation
# (signature_MacTorrentUpdater.command, une fois), l'app et le .dmg sont notarisés automatiquement.
cd "$(dirname "$0")" || exit 1
pause() { read -r -p "Appuyez sur Entrée pour fermer…" _; }
# shellcheck source=/dev/null
source packaging/app.conf

if [[ "${STACK:-python}" == "swiftpm" ]]; then
  labels=("Universel")
else
  labels=("Apple Silicon" "Intel")
  if ! arch -x86_64 /usr/bin/true 2>/dev/null; then
    echo "Rosetta n'est pas installé : il permet de construire la version Intel sur ce Mac."
    read -r -p "L'installer maintenant ? (o/N) " rep
    if [[ "$rep" =~ ^[oOyY]$ ]]; then
      softwareupdate --install-rosetta --agree-to-license || {
        echo; echo "❌ Installation de Rosetta impossible."; pause; exit 1; }
    else
      pause; exit 1
    fi
  fi
fi

status=()
if [[ ${#labels[@]} -eq 1 ]]; then
  echo "======== ${labels[0]} ========"
  bash packaging/build_app.sh "$@"; status+=($?)
else
  echo "======== Apple Silicon ========"
  bash packaging/build_app.sh "$@"; status+=($?)
  echo; echo "======== Intel (Rosetta) ========"
  bash packaging/build_app.sh --intel "$@"; status+=($?)
fi

echo
notarized=1
report() {  # $1 libellé, $2 statut
  local dmg="dist/$APP_NAME v$VERSION ($1).dmg"
  if [[ $2 -ne 0 ]]; then echo "❌ $1 : échec (code $2), détails ci-dessus."; return; fi
  # Même verdict que Gatekeeper sur un autre Mac après téléchargement.
  if spctl -a -t open --context context:primary-signature "$dmg" 2>/dev/null; then
    echo "✅ $1 : $dmg — notarisée par Apple, s'ouvre partout sans alerte."
  else
    notarized=0
    echo "⚠️  $1 : $dmg — NON notarisée : les autres Mac afficheront « Apple ne peut pas vérifier… »."
  fi
}
any_ok=0; all_ok=1; code127=0
for i in "${!labels[@]}"; do
  report "${labels[$i]}" "${status[$i]}"
  if [[ ${status[$i]} -eq 0 ]]; then any_ok=1; else all_ok=0; fi
  [[ ${status[$i]} -eq 127 ]] && code127=1
done
if [[ $any_ok -eq 1 ]]; then
  echo "   Transmettez le .dmg tel quel (jamais le .app seul : il arriverait « endommagé »)."
  if [[ $notarized -eq 0 ]]; then
    echo "   Pour supprimer l'alerte pour de bon : signature_Apple_MacTorrentUpdater.command (compte Apple"
    echo "   Developer requis, une seule fois), puis relancez ce build. En attendant : Lisez-moi.txt du .dmg."
  fi
  open dist 2>/dev/null || true
fi
if [[ $code127 -eq 1 ]]; then
  read -r -p "Ouvrir la page de téléchargement de Python (python.org) ? (o/N) " rep
  [[ "$rep" =~ ^[oOyY]$ ]] && open "https://www.python.org/downloads/macos/"
fi
pause
[[ $all_ok -eq 1 ]]
