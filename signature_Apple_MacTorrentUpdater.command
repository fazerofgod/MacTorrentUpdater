#!/usr/bin/env bash
# Double-clic, une seule fois : prépare la signature « Developer ID » et la notarisation Apple, pour que les
# apps construites par build_MacTorrentUpdater.command s'ouvrent sur tous les Mac sans alerte de sécurité.
cd "$(dirname "$0")" || exit 1
bash packaging/setup_notarization.sh; rc=$?
[[ $rc -eq 0 ]] || echo "❌ Configuration incomplète (code $rc)."
read -r -p "Appuyez sur Entrée pour fermer…" _
exit $rc
