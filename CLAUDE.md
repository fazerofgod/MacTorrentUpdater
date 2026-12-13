# CLAUDE.md — MacTorrentUpdater (Beta6)

Carte d'architecture pour les sessions futures : la consulter avant d'explorer le dépôt.

**Le `~/CLAUDE.md` du dossier personnel décrit un autre projet (Jaunt) : il ne s'applique pas ici.**

## Objet

Application macOS (Python 3, PySide6) qui inventorie les applications de `/Applications`,
détecte leurs mises à jour sur plusieurs sources, recherche des torrents (mode Search)
et installe une mise à jour TorrentMac via aria2.

## Version

`VERSION` = « majeure.mineure » (modifié à la main) ; correctif = nombre de commits depuis le dernier changement de
`VERSION` (`app/core/app_version.py`, `python -m app.core.app_version`). Titre de fenêtre, « Nouveautés » et nom du
bundle construit (`dist/MacTorrentUpdater <version>.app`) l'utilisent.

## Tests

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests -q -p no:cacheprovider
```

- Lancer **un seul pytest à la fois** : les exécutions en parallèle se bloquent.
- Tests hors réseau (voir `tests/conftest.py`).

## Carte du code

### `app/core/` (logique métier, sans Qt)
- `providers/` : un module par source (`base.py` contrat commun, `torrentmac.py`,
  `macappdownload.py`, `homebrew.py`, `github.py`, `custom.py`, `custom_structure.py`,
  `torznab.py` pour C411 : `cat=4030` par défaut (champ `categories` de la popin) + titre citant macOS, titres à points normalisés, 3,5 s entre deux requêtes car HTTP 429 au-delà de ~20/min).
- `scraper.py` : `MultiProviderScraper` ; `search(...)` (vérification par application)
  et `search_free(...)` (recherche libre, providers `supports_free_search` seulement).
- `sources.py` : `build_providers(sources_config)` instancie les providers ;
  `describe_sources(sources_config)` produit la description affichée dans la popin.
- `paths.py` : `use_support_dir()` (appelé en tête de `app/main.py`) fait de
  `~/Library/Application Support/MacTorrentUpdater` le dossier courant ; tous les chemins `data/...` y pointent
  (copie unique de `data/` du projet au premier lancement, hors `logs`/`downloads`). Les tests ne l'appellent pas.
- `settings_manager.py` : `SettingsManager`, persistance dans `data/settings.json` (option `language` : `fr`/`en`).
- `uninstaller.py` : désinstallation (`find_traces`, `move_to_trash`, `UninstallError`), racines injectables.
- `installer.py` : extraction sûre (zip, dmg, pkg, tar), validation des entrées,
  copie et remplacement dans `/Applications`, réparation des droits.
- `aria2_client.py` : pilotage d'aria2c (RPC secret, fichier de conf 0600).
- `torrentmac_download.py` : page TorrentMac -> fichier `.torrent`.
- `search_relevance.py` : `clean_query`, `filter_hits` (un mot de la requête = début d'un mot du titre ;
  appliqué à tous les providers dans `search_free`).
- `installed_match.py` : `InstalledIndex` (résultat -> application installée, inventaire puis `/Applications`).
- `search_terms.py` : `parse_terms` (ancienne saisie multi-termes ; **plus utilisé** par le mode Search, conservé).
- `app_scanner.py`, `app_store.py`, `sparkle.py`, `version_utils.py`, `cache_manager.py`,
  `http_utils.py`, `installation_identity.py`, `link_anchor.py`, `query_template.py`, `logger.py`.

### `app/ui/` (Qt)
- `main_window.py` (~2330 lignes) : **modifications ciblées uniquement**. Tout nouveau code
  va dans `main_window_parts/` ou dans un module dédié.
- `main_window_parts/` :
  - `view_factory.py` (construction des vues, bascule `updates`/`search`, à gauche de l'en-tête) ;
  - `search_field.py` (champ commun Updates/Search, `QLineEdit#search`) ; `gated.py` (`status_line` et `progress`
    de la fenêtre, suspendus en mode Search) ; `mirrored.py` (pastilles d'une installation d'inventaire dans
    les deux délégués) ;
  - `segmented.py` (contrôle segmenté) ;
  - `language.py` (`apply_language(window, code, save=True)` : change la langue à chaud, appelé au démarrage et par
    le sous-menu Actions > Langue) ;
  - `results_table.py` ; `mode_controller.py` (`ModeController`, mode courant et mémorisation) ;
  - `search_controller.py` (`SearchController`, lancement, lignes, actions, menu) ;
  - `uninstall_controller.py` (menu « Désinstaller… ») ; `app/ui/uninstall_dialog.py`, `uninstall_worker.py` ;
  - `table_handlers.py` ; `exclusions.py` ; `about_handler.py` ; `actions.py`.
- `i18n.py` : `t(texte, **kw)`, `retranslate(racine)` et catalogue `EN` indexé par le français. Le français reste la
  valeur INTERNE (identifiants, constantes, payloads) : on ne traduit qu'à l'affichage (`t()` au moment de peindre,
  `retranslate` pour les propriétés Qt text/title/toolTip/placeholderText/windowTitle). Erreurs de `app/core`,
  journal et lignes d'état dynamiques restent en français.
  **Règle** : tout nouveau texte affiché passe par `t()` ou est couvert par `retranslate`, et doit avoir son entrée EN
  (`tests/test_language.py` échoue sinon pour la fenêtre et les popins ; les valeurs EN doivent rester uniques).
- `search_page.py` : page du mode Search (champ d'une ligne, barre de progression et Annuler sous le champ,
  ligne d'état unique, `summarize`) ; `begin_run` vide le tableau (hors lignes protégées).
- `search_model.py` : `SearchResultsModel` (dédoublonnage, `row_from_hit`, `hit_key`, libellé d'action par ligne :
  `action_label`/`action_enabled`/`action_reason`, `install_key`).
- `search_worker.py` : `SearchWorker` (UNE requête, annulable, `own_ui`, `progress(message, %, faits, total)`,
  rapprochement des installées dans le thread).
- `table_model.py` : `ApplicationTableModel` et helpers de vue compacte.
- `provider_cell_delegate.py` : `ProviderCellDelegate` (étape d'installation à côté du nom via `stage_suffix`, pilule sans texte d'étape ; `action_label` par défaut, libellé de ligne
  `action_label` de la charge utile, `search_mode`, bouton scindé « action | chevron »).
- `workers.py` : `CancellableWorker`, `ScanWorker`, `UpdateWorker`.
- `install_manager.py` (`InstallManager`, file et verrous) ; `install_worker.py`
  (`AppInstallWorker`, étapes) ; `aria2_install_worker.py`.
- `row_key.py` : clés de ligne (`path:...` inventaire, `search:<provider>:<sha1>` recherche).
- `sources_dialog.py` : popin des sources (intégrées, personnalisées, champs Torznab).
- `log_events.py` : journal, `redact(text)` (masquage des secrets).

## Concepts clés

### Contrat provider
- `search(app_name) -> dict` : obligatoire (vérification d'une application).
- `search_results(query, limit=20) -> list[dict]` et `supports_free_search = True` :
  optionnels (recherche libre).
- Hit : `{provider, title, version, page_url, torrent_url, downloads, size, seeders,
  published, guid}`. Les échecs réseau lèvent `FreeSearchError` (motif assaini, sans URL).

### Modes Updates / Search
- Bascule dans l'en-tête (`view_factory.py`), mode mémorisé dans les réglages (`app_mode`).
- `main_window.py` garde `_result_views` : map `vue -> (proxy, modèle)`.
  `_resolve_view_row(view, index)` retrouve la ligne source, `_on_row_action(view, index)`
  déclenche l'action, `_delegate_for(key)` renvoie le délégué de la ligne.
- Les lignes Search ont des clés `search:<provider>:<sha1>` ; une clé `search:` est
  gérée par `search_controller.find_row`, pas par le tableau d'inventaire.
- Une saisie = UNE requête (virgule non séparatrice). Chaque recherche remplace les résultats (tableau vidé au
  lancement sauf lignes en cours d'installation) ; dédoublonnage dans une recherche (provider + URL, à défaut titre).
- Un worker `own_ui` (recherche) n'affiche ni la barre, ni la ligne d'état, ni le bouton Annuler de la fenêtre : la
  page a les siens. En mode Search, `status_line` et `progress` de la fenêtre sont suspendus (`gated.py`) et
  rétablis en revenant sur Updates.
- Ligne TorrentMac : « Installer » (absente), « Mettre à jour » (installée et résultat plus récent : clé
  d'inventaire `install_key`, chemin d'Updates via `_on_row_action`) ou « À jour » (grisé).
- Recherche et scan/vérification sont exclusifs (un seul traitement à la fois).

### Installation (v1)
- Flux TorrentMac et C411 : torrent -> aria2 -> extraction -> remplacement. TorrentMac : page_url -> `.torrent`
  (`torrentmac_download`). C411 : `torrent_id` (infohash, seul champ stocké) -> `TorznabProvider.download_torrent`
  (`t=get` + clé reconstruits dans le provider, créneau de débit partagé) ; `InstallManager._route_fetch` choisit
  selon `provider` de l'action (`provider_resolver` = provider courant de `scraper.providers`).
- Updates : `table_model.update_action` prend la plus haute version entre TorrentMac et C411 (`c411_candidate`,
  TorrentMac à égalité) ; une entrée sans `torrent_id` n'est jamais installable.
- Clé `search:` seulement : si la cible existe, `AppInstallWorker._refuse_unless_newer` (après
  `resolve_target`, avant `replace`) exige une version extraite strictement supérieure (sinon `InstallError`
  étape `install`). Les installations Updates ne sont pas concernées.
- Les autres résultats s'ouvrent ou se copient via le chevron.
- `search_free(query, cancel=None, on_provider_done=None)` : `on_provider_done(nom, nb | erreur)` à chaque provider
  terminé ; filtre de pertinence dans `_query_free` (tous les providers, Torznab compris).

## Règles de sécurité
- Désinstallation : appariement strict (id de bundle + point, jamais com.apple.*, profondeur 1), corbeille
  uniquement, éléments admin en UN seul prompt osascript (chemins `shlex.quote` puis échappés AppleScript) ; les
  tests injectent toutes les racines (jamais le vrai ~/Library). L'application est déplacée EN PREMIER (échec =
  rien d'autre supprimé) ; groupes partagés avec d'autres apps décochés ; dossiers de recherche eux-mêmes refusés.
- La clé API C411 (`apikey`, `token`…) n'apparaît jamais dans les logs, tooltips
  ou messages d'erreur. Passer les textes affichés ou journalisés par `app.ui.log_events.redact`.
- La clé est stockée dans `data/settings.json` (écriture atomique, mode 0600). `data/` n'est
  pas versionné (`.gitignore`).
- `describe_sources` (`sources.py`) n'expose jamais la clé (`has_api_key` seulement).
- Ne jamais coller la clé dans l'URL Torznab. Notes de version : `CHANGELOG.md` (`[Non publié]`).
