#!/usr/bin/env bash
# Double-clic : publie une version complète sur GitHub (lanceur fin de packaging/publish_release.sh).
# Pipeline : vérifications (gh, visibilité du dépôt, release existante, CHANGELOG, git) -> tests (TEST_ARGS de app.conf)
#   -> build (python : Apple Silicon + Intel ; swiftpm : universel) -> vérification des .dmg -> SHA256SUMS.txt -> récapitulatif + confirmation
#   -> tag annoté + push -> release en brouillon -> upload (--clobber) -> publication.
# Prérequis : `gh` authentifié (gh auth login) ; Rosetta et Python 3.12 universal2 pour le build
#   (pile python) ; REPO défini dans packaging/app.conf.
# Options transmises à publish_release.sh : --beta, --notes-file F, --yes, --dry-run,
#   --skip-tests, --skip-build (réutilise dist/), --no-git (ni commit, ni tag, ni push)
# En cas d'échec après la création du brouillon : relancer ce même lanceur (reprise).
cd "$(dirname "$0")" || exit 1
bash packaging/publish_release.sh "$@"
status=$?
echo
if [ $status -ne 0 ]; then
  echo "❌ La publication n'a pas abouti (code $status). Détails ci-dessus."
else
  echo "✅ Publication terminée."
fi
read -r -p "Appuyez sur Entrée pour fermer…" _
exit $status
