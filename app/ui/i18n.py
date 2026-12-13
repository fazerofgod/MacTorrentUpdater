"""Traduction FR/EN de l'interface fixe, appliquée à l'affichage seulement.

Le français est la valeur INTERNE (identifiants, payloads, constantes) : le
catalogue EN est indexé par le texte français et on ne traduit qu'au moment
de peindre (`t`) ou en réécrivant les propriétés Qt des widgets (`retranslate`).
"""

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QLineEdit

# shortcut: erreurs de app/core, journal et lignes d'état dynamiques restent en français ; étendre le catalogue + t() si besoin.
EN: dict[str, str] = {
    # Menu Actions
    "Actions et préférences": "Actions and preferences",
    "Rescanner les applications et rechercher les versions…": "Rescan applications and look up versions…",
    "Vérifier les versions": "Check versions",
    "Applications masquées et exclues…": "Hidden and excluded applications…",
    "Rescanner et vérifier les sources": "Rescan and check sources",
    "Vérifier les applications de l'inventaire": "Check inventory applications",
    "Afficher uniquement les mises à jour": "Show updates only",
    "Mises à jour uniquement : {state} ({count})": "Updates only: {state} ({count})",
    "activé": "on",
    "désactivé": "off",
    "Vue compacte": "Compact view",
    "Vue compacte ({n})": "Compact view ({n})",
    "Vue compacte : {n} mises à jour": "Compact view: {n} updates",
    "Vue standard": "Standard view",
    "Applications exclues": "Excluded applications",
    "Gérer les sources…": "Manage sources…",
    "Afficher la légende": "Show legend",
    "Afficher l'état des sources": "Show source status",
    "Ouvrir les liens sur la zone de téléchargement": "Open links on the download area",
    "Lancer l'application au clic sur son nom": "Launch the app when clicking its name",
    "Vider le cache et relancer": "Clear cache and relaunch",
    "Nouveautés (journal des modifications)…": "What's new (change log)…",
    "Installer aria2": "Install aria2",
    "Installe aria2 via Homebrew (nécessaire aux mises à jour automatiques)": "Installs aria2 via Homebrew (required for automatic updates)",
    "Mises à jour simultanées": "Simultaneous updates",
    "Vérifications simultanées": "Simultaneous checks",
    "Langue": "Language",
    # Fenêtre principale
    "Beta6 · Inventaire et recherche de mises à jour": "Beta6 · Inventory and update lookup",
    "Afficher le journal": "Show log",
    "Masquer le journal": "Hide log",
    "Journal des opérations": "Operations log",
    "Journal": "Log",
    "Copier le journal": "Copy log",
    "Effacer le journal": "Clear log",
    "Détacher le journal": "Detach log",
    "Rattacher le journal": "Attach log",
    "Inventaire des applications et mises à jour": "Application inventory and updates",
    "Recherche libre d'une application sur les sources": "Free search for an application across sources",
    "+ Ajouter une source": "+ Add a source",
    "Ajouter ou gérer les sources": "Add or manage sources",
    "Retour à l’inventaire": "Back to inventory",
    "← Retour à l’inventaire": "← Back to inventory",
    "Applications masquées et exclues · {n}": "Hidden and excluded applications · {n}",
    "Aucune mise à jour disponible": "No update available",
    "Légende": "Legend",
    "↑ MAJ disponible": "↑ Update available",
    "✓ À jour": "✓ Up to date",
    "— Introuvable": "— Not found",
    "! Erreur": "! Error",
    "… Non vérifié": "… Not checked",
    "? À confirmer": "? To confirm",
    "Rechercher les versions sur les sources configurées, sans rescanner le dossier Applications": "Look up versions on the configured sources without rescanning the Applications folder",
    "Rechercher les versions disponibles": "Look up available versions",
    "Annuler": "Cancel",
    "Interrompre la vérification en cours (les applications déjà traitées sont conservées) ou, sinon, les mises à jour en cours": "Stop the current check (applications already processed are kept) or, otherwise, the updates in progress",
    "Annuler le traitement en cours": "Cancel the current operation",
    "Options  ▾": "Options  ▾",
    "Revérifier cette installation": "Recheck this installation",
    "Annuler la mise à jour": "Cancel the update",
    "Ignorer les mises à jour": "Ignore updates",
    "Ouvrir le dossier parent": "Open parent folder",
    "Désinstaller…": "Uninstall…",
    "Remplacement en cours : trop tard.": "Replacement in progress: too late.",
    "Masquer la source « {label} »": "Hide source “{label}”",
    "Supprimer la colonne « {label} »": "Remove column “{label}”",
    "Supprimer la source": "Remove source",
    "Supprimer la source « {label} » ?": "Remove source “{label}”?",
    "Annulation demandée…": "Cancel requested…",
    "Annulation des mises à jour demandée…": "Update cancellation requested…",
    "Ouverture…": "Opening…",
    # Boîtes de dialogue
    "Termine ou annule la vérification en cours avant de modifier les sources.": "Finish or cancel the current check before changing sources.",
    "Termine ou annule les mises à jour en cours avant de modifier les sources.": "Finish or cancel the updates in progress before changing sources.",
    "Termine ou annule les mises à jour en cours avant de vider le cache.": "Finish or cancel the updates in progress before clearing the cache.",
    "Inventaire vide": "Empty inventory",
    "Lance d'abord un inventaire depuis Options → Rescanner les applications.": "Run an inventory first from Options → Rescan applications.",
    "Vider le cache": "Clear cache",
    "Supprimer le cache de recherche ?\nAucun scan ne sera lancé automatiquement.\nLes masquages et réglages seront conservés.": "Delete the search cache?\nNo scan will be started automatically.\nHidden items and settings will be kept.",
    "Cache non supprimé": "Cache not deleted",
    "Masquage impossible": "Cannot hide",
    "Mise à jour": "Update",
    "aria2 requis": "aria2 required",
    "aria2 est nécessaire pour les mises à jour automatiques. Voulez-vous l'installer maintenant ?": "aria2 is required for automatic updates. Install it now?",
    "aria2 est nécessaire pour mettre à jour. L'installer maintenant ?": "aria2 is required to update. Install it now?",
    "Mises à jour indisponibles": "Updates unavailable",
    "Les mises à jour automatiques sont indisponibles tant qu'aria2 n'est pas installé (menu ▸ Installer aria2).": "Automatic updates are unavailable until aria2 is installed (menu ▸ Install aria2).",
    "aria2 installé": "aria2 installed",
    "Installation d'aria2 impossible": "Cannot install aria2",
    "Installation impossible pour ce résultat.": "Cannot install this result.",
    "Aucune mise à jour disponible.": "No update available.",
    "Désinstallation en cours": "Uninstall in progress",
    "Attends la fin de la désinstallation avant de fermer.": "Wait for the uninstall to finish before closing.",
    "Mise à jour en cours": "Update in progress",
    "Remplacement en cours : attends la fin avant de fermer.": "Replacement in progress: wait for it to finish before closing.",
    "Téléchargement en cours": "Download in progress",
    "Attends la fin du téléchargement avant de fermer.": "Wait for the download to finish before closing.",
    "Mises à jour en cours": "Updates in progress",
    "Installation d'aria2 en cours": "aria2 installation in progress",
    "Annuler l'installation d'aria2 et fermer ?": "Cancel the aria2 installation and quit?",
    "Vérification en cours": "Check in progress",
    "Annuler la vérification et fermer ?\nLes applications déjà vérifiées sont conservées.": "Cancel the check and quit?\nApplications already checked are kept.",
    "Nouveautés — version {v}": "What's new — version {v}",
    "Désinstaller {name}": "Uninstall {name}",
    "Recherche des fichiers de {name}…": "Looking for files of {name}…",
    "Certains éléments n'ont pas pu être placés dans la corbeille :\n{lines}": "Some items could not be moved to the Trash:\n{lines}",
    "{name} désinstallée ({n} éléments placés dans la corbeille)": "{name} uninstalled ({n} items moved to the Trash)",
    "Les éléments cochés seront placés dans la corbeille (restaurables). Ceux marqués « admin » demandent le mot de passe administrateur.": "Checked items will be moved to the Trash (restorable). Those marked “admin” require the administrator password.",
    "Catégorie": "Category",
    "Chemin": "Path",
    "Taille": "Size",
    "Placer dans la corbeille": "Move to Trash",
    "{n} élément(s) · {size}": "{n} item(s) · {size}",
    " - partagé avec d'autres apps": " - shared with other apps",
    "Application": "Application",
    "Préférences": "Preferences",
    "Caches": "Caches",
    "Journaux": "Logs",
    "Conteneur": "Container",
    "Conteneur de groupe": "Group container",
    "Données web": "Web data",
    "Outil d'assistance": "Helper tool",
    "Rapports de plantage": "Crash reports",
    "Support d'application": "Application support",
    "État sauvegardé": "Saved state",
    "Agent/daemon de lancement": "Launch agent/daemon",
    # En-têtes
    "Version installée": "Installed version",
    "Version officielle": "Official version",
    "Installée": "Installed ver.",
    "Source disponible": "Available source",
    "Chemin / type": "Path / type",
    "Exclusion historique par nom": "Legacy exclusion by name",
    # Libellés, états, délégué
    "Installer": "Install",
    "Mettre à jour": "Update now",
    "À jour": "Up to date",
    "Installé": "Installed",
    "Ouvrir": "Open",
    "Introuvable": "Not found",
    "Erreur": "Error",
    "Échec": "Failed",
    "Non vérifié": "Not checked",
    "À confirmer": "To confirm",
    "Version inconnue": "Unknown version",
    "inconnue": "unknown",
    "À jour ✓": "Up to date ✓",
    "sources contradictoires": "conflicting sources",
    "mise à jour à confirmer": "update to confirm",
    "à revérifier": "to recheck",
    "En cours": "In progress",
    "En cours…": "In progress…",
    "En attente…": "Waiting…",
    "Téléchargement": "Download",
    "Décompressage": "Extracting",
    "Re-décompressage": "Extracting again",
    "Vérification des droits": "Checking permissions",
    "Récupération du torrent": "Fetching the torrent",
    "Torrent récupéré": "Torrent fetched",
    "Téléchargement terminé": "Download complete",
    "Application installée": "Application installed",
    "Mise à jour terminée": "Update complete",
    "Mise à jour annulée": "Update cancelled",
    "Ouvrir la page, ouvrir le lien torrent ou copier un lien": "Open the page, open the torrent link or copy a link",
    "Ouvrir la page de la source": "Open the source page",
    "remplace l'application installée": "replaces the installed application",
    "télécharge puis installe l'application": "downloads then installs the application",
    "{label} {name} vers {version} (torrent, aria2) — remplace l'application existante": "{label} {name} to {version} (torrent, aria2) — replaces the existing application",
    "Mettre à jour {name} vers {version} (torrent, aria2) — remplace l'application existante": "Update {name} to {version} (torrent, aria2) — replaces the existing application",
    "Aussi disponible sur :": "Also available on:",
    "Source {tag}": "{tag} source",
    "Cliquer pour ouvrir la page": "Click to open the page",
    "Pas de page de téléchargement connue": "No known download page",
    "Ouvrir la page de {source}": "Open the page of {source}",
    "Version {version} disponible sur {label}{hint}": "Version {version} available on {label}{hint}",
    "Version {version} sur {label} : pas de version plus récente{hint}": "Version {version} on {label}: no newer version{hint}",
    " — cliquer pour ouvrir la page": " — click to open the page",
    "Application introuvable sur {label}": "Application not found on {label}",
    "Erreur lors de la vérification sur {label}{detail}": "Error while checking {label}{detail}",
    "Pas encore vérifié sur {label}": "Not yet checked on {label}",
    "{path}\nSource : {source}\nDiagnostic : {diag}\nVérification UTC : {checked}\nRésultat mémorisé ; pas nécessairement vérifié à ce lancement.": "{path}\nSource: {source}\nDiagnostic: {diag}\nUTC check: {checked}\nStored result; not necessarily checked at this launch.",
    "non identifiée": "unidentified",
    "aucun": "none",
    "disponible": "available",
    "à jour selon le flux": "up to date per the feed",
    "installation plus récente": "newer installation",
    "Erreur de vérification": "Check error",
    "Non déterminée": "Undetermined",
    "Non vérifiée": "Not verified",
    "Aucun torrent installable (TorrentMac ou C411)": "No installable torrent (TorrentMac or C411)",
    "Application à jour": "Application up to date",
    "Aucun torrent plus récent que la version installée": "No torrent newer than the installed version",
    # Mode Search
    "Rechercher une application…": "Search for an application…",
    "Application à rechercher": "Application to search for",
    "Rechercher": "Find",  # pas « Search » : libellé du mode, jamais traduit
    "Lancer la recherche (Entrée)": "Start the search (Return)",
    "Supprimer la sélection": "Delete selection",
    "Retirer les lignes sélectionnées (Suppr)": "Remove selected rows (Delete)",
    "Vider": "Clear",
    "Retirer tous les résultats": "Remove all results",
    "Interrompre la recherche en cours": "Stop the current search",
    "Annuler la recherche": "Cancel the search",
    "Saisis le nom d'une application, puis lance la recherche (Entrée).\nChaque recherche remplace les résultats précédents.": "Type an application name, then start the search (Return).\nEach search replaces the previous results.",
    "Recherche en cours…": "Searching…",
    "Préparation des sources…": "Preparing sources…",
    "Aucune source disponible pour la recherche libre": "No source available for free search",
    "Recherche impossible : sources en erreur": "Search impossible: sources in error",
    "Saisis le nom d'une application à rechercher.": "Type the name of an application to search for.",
    "Un traitement est déjà en cours : attends sa fin ou annule-le.": "An operation is already running: wait for it to finish or cancel it.",
    "Recherche annulée": "Search cancelled",
    "Aucun résultat": "No results",
    "Aucun résultat pour « {query} »": "No results for “{query}”",
    "Aucun résultat de {label} pour cette ligne": "No result from {label} for this row",
    "résultat": "result",
    "résultats": "results",
    "doublon": "duplicate",
    "doublons": "duplicates",
    "source en erreur": "source in error",
    "sources en erreur": "sources in error",
    "ligne en cours d'installation conservée": "row being installed kept",
    "lignes en cours d'installation conservées": "rows being installed kept",
    "ligne supprimée": "row deleted",
    "lignes supprimées": "rows deleted",
    "ligne retirée": "row removed",
    "lignes retirées": "rows removed",
    "Sans recherche libre : ": "Without free search: ",
    "Rien supprimé : ": "Nothing deleted: ",
    "Rien retiré : ": "Nothing removed: ",
    "(annule l'installation d'abord)": "(cancel the installation first)",
    "Vider les résultats": "Clear results",
    "Retirer les {count} résultats de la liste ?": "Remove the {count} results from the list?",
    "Annuler l'installation": "Cancel the installation",
    "Supprimer de la liste": "Remove from list",
    "Source : {name}": "Source: {name}",
    "Taille : {size}": "Size: {size}",
    "Publié : {date}": "Published: {date}",
    "Trouvé pour : ": "Found for: ",
    "Installer {name} (torrent, aria2)": "Install {name} (torrent, aria2)",
    "Ouvrir {what} · {source}{where}": "Open {what} · {source}{where}",
    "Copier {what}": "Copy {what}",
    "la page": "the page",
    "le lien torrent": "the torrent link",
    "le téléchargement": "the download",
    "Aucun lien exploitable pour ce résultat": "No usable link for this result",
    "Installation automatique disponible uniquement pour TorrentMac et C411": "Automatic installation is only available for TorrentMac and C411",
    "Pas de torrent pour cette source : ouvrir sa page": "No torrent for this source: open its page",
    "Torrent C411 absent ou invalide": "C411 torrent missing or invalid",
    "Page TorrentMac absente ou invalide": "TorrentMac page missing or invalid",
    "Version installée : ": "Installed version: ",
    "{n} installations chargées depuis le cache. Aucune version revérifiée à ce lancement.": "{n} installations loaded from cache. No version rechecked at this launch.",
    "Aucun inventaire en cache. Options → Rescanner les applications pour commencer.": "No cached inventory. Options → Rescan applications to get started.",
    "Traitement terminé. Consulter le journal pour les éventuelles erreurs.": "Processing complete. Check the log for any errors.",
    "Un traitement est déjà en cours : attends sa fin ou annule-le avant de lancer une recherche.": "An operation is already running: wait for it to finish or cancel it before starting a search.",
    # Popin des sources
    "Gérer les sources": "Manage sources",
    "Active, modifie ou supprime les sources de recherche, ou ajoutes-en une nouvelle.": "Enable, edit or remove search sources, or add a new one.",
    "Ajouter une source": "Add a source",
    "+ ajouter une source": "+ add a source",
    "Restaurer les sources intégrées": "Restore built-in sources",
    "Éditer « {label} »": "Edit “{label}”",
    "Éditer": "Edit",
    "Aperçu pour « {app} » : ": "Preview for “{app}”: ",
    "Modification impossible : {exc}": "Cannot apply the change: {exc}",
    "Est-ce un site torrent ?": "Is it a torrent site?",
    "Application de test": "Test application",
    "Bloc (XPath)": "Block (XPath)",
    "Nom (relatif)": "Name (relative)",
    "Version (relatif)": "Version (relative)",
    "Lien (relatif)": "Link (relative)",
    "Nom": "Name",
    "Type de site": "Site type",
    "URL de recherche": "Search URL",
    "URL Torznab": "Torznab URL",
    "Clé API": "API key",
    "Catégories": "Categories",
    "Choisir…": "Choose…",
    "Numéros séparés par des virgules (défaut 4030 : applications Mac). « Choisir… » liste les catégories après un test de connexion réussi.": "Comma-separated numbers (default 4030: Mac applications). \"Choose…\" lists the categories after a successful connection test.",
    "Intégré": "Built-in",
    "Non configurée": "Not configured",
    "Afficher": "Show",
    "Désactiver": "Disable",
    "Supprimer": "Remove",
    "Enregistrer": "Save",
    "Tester": "Test",
    "Analyser la page": "Analyze the page",
    "Rétablir les valeurs par défaut": "Reset to defaults",
    "← Sources": "← Sources",
    "Avancé : afficher les champs XPath": "Advanced: show XPath fields",
    "Cette source intégrée n'a pas de page de recherche modifiable : seul son nom peut être changé.": "This built-in source has no editable search page: only its name can be changed.",
    "Le bloc est le XPath d'un résultat entier ; nom, version et lien sont relatifs à ce bloc (commencent par « . »). « Analyser la page » les remplit automatiquement.": "The block is the XPath of a whole result; name, version and link are relative to this block (starting with “.”). “Analyze the page” fills them in automatically.",
    "Stockée uniquement sur cet ordinateur ; jamais réaffichée après l'enregistrement.": "Stored only on this computer; never shown again after saving.",
    "URL Torznab complète, copiée depuis Prowlarr ou Jackett (« Copier l'URL du flux Torznab »). Ne colle pas la clé API dans cette URL.": "Full Torznab URL, copied from Prowlarr or Jackett (“Copy Torznab feed URL”). Do not paste the API key into this URL.",
    "{query} sera remplacé par le nom de l'application": "{query} will be replaced by the application name",
    "Site accessible — ": "Site reachable — ",
    "Accès non confirmé — ": "Access not confirmed — ",
    "Délai de réponse dépassé": "Response timed out",
    "Connexion impossible ou erreur TLS/DNS": "Connection failed or TLS/DNS error",
    "Pas encore vérifié": "Not yet checked",
    "Vérification en cours": "Check in progress",
    "URL HTTPS exploitable non configurée": "No usable HTTPS URL configured",
    "Contrôle : {stamp}": "Checked: {stamp}",
    "Ce contrôle ne valide pas les résultats du scraper.": "This check does not validate the scraper results.",
    "Retester les sites": "Recheck sites",
    "Version installée inconnue : mise à jour non proposée": "Installed version unknown: update not offered",
}
_REVERSE = {v: k for k, v in EN.items()}
_PROPERTIES = (
    "text", "title", "toolTip", "placeholderText", "windowTitle", "statusTip",
)
_lang = "fr"


def language() -> str:
    return _lang


def set_language(code: str) -> None:
    global _lang
    if code in ("fr", "en"):
        _lang = code


def t(text, **kw):
    s = text
    if _lang == "en":
        s = EN.get(text)
        if s is None:
            # « Libellé : valeur dynamique » : seul le préfixe est traduit.
            s = text
            for sep in (" : ", " — "):
                head, found, tail = text.partition(sep)
                if found and head + found in EN:
                    s = EN[head + found] + tail
                    break
    return s.format(**kw) if kw else s


def retranslate(root) -> None:
    """Réécrit les textes connus de `root` et de ses enfants (sans état)."""
    for obj in [root, *root.findChildren(QObject)]:
        meta = obj.metaObject()
        for name in _PROPERTIES:
            if meta.indexOfProperty(name) < 0:
                continue
            cur = obj.property(name)
            # Une saisie utilisateur n'est jamais traduite.
            if not isinstance(cur, str) or (
                name == "text" and isinstance(obj, QLineEdit)
            ):
                continue
            if cur in EN:
                source = cur
            elif cur in _REVERSE:
                source = _REVERSE[cur]
            else:
                continue
            new = t(source)
            if new != cur:
                obj.setProperty(name, new)
