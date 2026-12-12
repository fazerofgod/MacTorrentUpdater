# Changelog

Toutes les modifications notables de ce projet sont documentées dans ce fichier.

Le format est basé sur [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/),
et ce projet adhère au [versionnage sémantique](https://semver.org/lang/fr/).

## [Non publié]

### Corrigé
- Torznab (C411) : une réponse non XML (ex. URL du site au lieu de `https://c411.org/api`) affiche « Réponse non
  Torznab : vérifiez l'URL de l'API » au lieu de `XMLSyntaxError`.
- Analyse : une source bloquée par une vérification anti-robot est ignorée après 3 blocages (disjoncteur existant),
  au lieu d'être interrogée pour chaque application.
- TorrentMac : un numéro de version à la fin du nom (« Bartender 6 ») n'est plus envoyé à la recherche, qui trouve
  désormais la version actuelle (« Bartender 7.0.4 »).
- Vérifier : la version installée est relue dans `Info.plist` avant la comparaison (plus de version locale périmée
  après une mise à jour faite hors de l'application).

### Ajouté
- Versionnage automatique : `VERSION` contient « majeure.mineure » et chaque commit incrémente le correctif
  (`app/core/app_version.py`, ex. 1.2.0, 1.2.1…). Version affichée dans le titre de la fenêtre et dans « Nouveautés » ;
  `Generate_App.command` produit `dist/MacTorrentUpdater <version>.app`.
- Menu Actions > « Nouveautés (journal des modifications)… » : affiche ce `CHANGELOG.md` dans l'application.
- Installation / mise à jour : l'étape en cours s'affiche à côté du nom de l'application, entre parenthèses et en
  italique, avec trois points animés (« Mole (décompression ...) ») ; le bouton ne porte plus que « Mise à jour N % ».
- Désinstallation : protections renforcées (application déplacée en premier, applications imbriquées, groupes
  partagés décochés, appariement par nom plus strict, annulation admin localisée, propriété des éléments corbeille).
- Désinstallation : les traces d'une autre application dont l'identifiant étend celui de l'application désinstallée
  (ex. `com.foo.App.Pro` pour `com.foo.App`) ne sont plus proposées à la corbeille.
- Désinstallation d'une application (clic droit > « Désinstaller… ») : recherche de ses traces (préférences, caches,
  support d'application, conteneurs, agents de lancement, reçus…), choix des éléments, mise à la corbeille (restaurable).
- Mode Search : bascule **Updates | Search** à gauche de l'en-tête, après le titre (dernier mode mémorisé, état de
  chaque vue conservé) ;
  - champ de recherche d'une ligne, identique au filtre d'Updates : **Entrée** (ou « Rechercher ») lance la recherche ;
    la saisie est une seule requête (la virgule n'est plus un séparateur) ; une saisie vide ne fait rien ;
  - chaque recherche **remplace** les résultats précédents (tableau vidé au lancement, lignes en cours d'installation
    conservées) ; dédoublonnage dans une même recherche (provider + URL, à défaut titre) ; ligne d'état unique dans la
    page (résultats, doublons, sources en erreur), boutons « Supprimer la sélection » (touche Suppr) et « Vider » ;
  - en mode Search, la ligne d'état et la barre de la fenêtre sont masquées (rétablies au retour sur Updates) ;
  - **progression réelle** sous le champ : barre déterminée (sources terminées / interrogées, libellé
    « TorrentMac ✓ · MacAppDownload… (2/3) »), état « Préparation des sources… » avant la première requête, bouton
    Annuler à côté ; `MultiProviderScraper.search_free` accepte `on_provider_done` ;
  - **filtre de pertinence** (`app/core/search_relevance.py`) appliqué à toutes les sources : chaque mot de la requête
    doit débuter un mot du titre (casse, accents, ponctuation ignorés) ; les écarts sont comptés dans les logs de debug ;
  - TorrentMac : le bouton est propre à chaque ligne : « Installer » (application absente), « Mettre à jour »
    (installée et résultat strictement plus récent ; mêmes clé, pastille et rechargement que dans Updates) ou « À jour »
    (grisé, version installée en infobulle). Rapprochement par nom de produit, inventaire d'Updates d'abord puis
    `/Applications` (lecture dans le thread du worker) ;
  - recherche annulable, exclusive avec le scan et la vérification (un seul traitement à la fois) ;
  - les résultats non TorrentMac (C411 notamment) s'ouvrent ou se copient via le chevron (page, lien torrent) ;
  - les clés d'API (`apikey`, `token`…) ne sont jamais affichées ni journalisées.
- Mise à jour automatique depuis l'application : chaîne asynchrone en 5 étapes, avec progression :
  1. torrent (récupération du torrent TorrentMac) ;
  2. téléchargement via aria2c ;
  3. extraction (zip, dmg, `.pkg`, `tar.*` ou `.app`) ;
  4. installation dans `/Applications` avec remplacement forcé (copie voisine + renommage atomique,
     restauration de l'ancienne version en cas d'échec) ;
  5. `xattr -drs com.apple.quarantine` sur l'app installée (le flag `-s` évite de suivre les liens symboliques).
- Prérequis aria2c (`brew install aria2`) ; un message d'aide s'affiche si l'outil est absent.
- Formats d'archive :
  - `.pkg` : extraction sans exécuter les scripts `preinstall`/`postinstall`, sans root, via `pkgutil --expand-full` ;
    la `.app` du paquet est copiée avec le flux habituel. Un paquet sans `.app` est refusé avec un message clair.
    Avertissement si le paquet contient des scripts non exécutés ou n'est pas signé.
  - `tar.*` : `.tar`, `.tar.gz`/`.tgz`, `.tar.bz2`/`.tbz2`, `.tar.xz`/`.txz` (zstd et lz4 non pris en charge).
  - Doubles empaquetages gérés (zip → tar.gz, dmg → pkg, tar → zip…), profondeur max 2.
  - Validation de la liste des entrées avant extraction (chemins absolus ou `..`, liens, périphériques, bombes) ;
    métadonnées AppleDouble et ACL ignorées.
- Mises à jour parallèles de plusieurs applications :
  - gestionnaire borné, réglage « Mises à jour simultanées » de 1 à 4 (défaut 2) ;
  - file d'attente (« En attente… ») et état isolé par application (pourcentage, étape, erreur, pastille verte par ligne) ;
  - un seul prompt administrateur à la fois ; verrou par cible `/Applications` ; réservation d'espace disque partagée ;
  - annulation par ligne ou globale ; agrégat dans la barre et la ligne d'état ;
  - scans et vérifications peuvent tourner en parallèle des installations (lignes en cours protégées).
- Vérification en fenêtre glissante suivant l'ordre affiché : lignes visibles d'abord, masquées ensuite, réordonnancement
  si le tri ou le filtre changent. Réglage « Vérifications simultanées » de 1 à 12.
- Journal enrichi : horodatage, application, étape, niveau (couleurs), commandes et durées/tailles clés,
  erreurs avec contexte. Texte jamais interprété comme HTML ; tampon et flush toutes les 100 ms hors thread UI ;
  plafond de 5000 lignes ; masquage des secrets ; bouton **Copier**.
- Vue compacte : SplitButton « Site · vX.Y.Z » (clic = page de téléchargement ; flèche = menu : autres sources,
  Ignorer les mises à jour). Le bouton **Mettre à jour** n'est affiché que si le torrent correspond à la dernière version,
  avec le même flux que la vue standard.
- Vérification des nouveautés en parallèle :
  - jusqu'à 6 apps simultanées par défaut (réglage « Vérifications simultanées », clé `max_parallel_apps`, de 1 à 12) ;
  - 3 requêtes maximum par site, timeout par site (60 s), erreurs isolées, annulation propagée ;
  - timeouts non mis en cache ;
  - sessions HTTP par thread ; verrou/créneau App Store ; FeedCache Sparkle.
  - Benchmark mesuré (`tools/bench_parallel_check.py`, 24 apps × 3 sites de 0,3 s) : 7,4 s en séquentiel
    → 2,5 s à 6 apps en parallèle (×3, plafonné par la limite de 3 requêtes par site ;
    ×5,9 si la limite par site est relevée à 8).
- Détection d'aria2 au lancement (hors thread UI). S'il est absent, une popin propose de l'installer :
  - « Oui » lance `brew install aria2` en arrière-plan (worker annulable, sortie dans le journal, barre indéterminée) ;
  - « Non » rend les mises à jour indisponibles et ajoute l'entrée de menu « Installer aria2 ».
  - Une fois installé : notification macOS et alerte dans l'app.
- Si Homebrew est absent, un message d'aide renvoie vers brew.sh. Homebrew n'est pas installé automatiquement.
- Pondération de la progression cumulée (0–100 %) : torrent 0–3 ; téléchargement aria2 3–70 ; décompressage 70–82 ;
  re-décompressage (archive imbriquée zip/dmg, profondeur max 2) 82–88, saut à 88 si inutile ;
  installation dans `/Applications` 88–95 ; réparation des droits et de la quarantaine 95–100.
- Étape finale « réparation », reprenant le fonctionnement de `macos_app_repair` (version Swift RepairKit) :
  - retrait de `com.apple.quarantine` sans suivre les liens ;
  - re-signature ad hoc (`codesign --force --deep --sign -`, avec `--preserve-metadata` et repli sans cette option)
    uniquement si la signature est invalide après `xattr -csr` ;
  - vérification ;
  - élévation administrateur via `osascript`, une seule fois et seulement en cas de refus de permission
    (pas de `sudo` manuel) ;
  - lot root validé (pas de lien symbolique, propriétaire, chemin), puis `chown` final ;
  - refus de l'invite = avertissement non bloquant.

### Modifié
- Le bouton « Mettre à jour » remplace la flèche de téléchargement. Il n'est actif que si une nouvelle
  version est détectée et qu'un torrent TorrentMac plus récent existe.
- Bouton de la ligne en cours : affiche « Mise à jour XX % » suivi de l'étape (Téléchargement, Décompressage,
  Re-décompressage, Installation, Vérification des droits). Loadbar verte, cohérente avec la loadbar de scan
  (ligne et barre globale).
- Vue compacte : la zone « Ignorer les mises à jour » et la pastille « Torrent » ne sont plus affichées dans la ligne
  (déplacées dans le menu du SplitButton).

### Sécurité
- Validation de l'archive zip, audit des liens symboliques sur le bundle, exécution sans shell,
  détachement du dmg garanti, contrôle du bundle id avant remplacement, purge des zones de travail
  résiduelles au démarrage.
- Budget cumulatif et contrôle d'espace disque à l'extraction ; noms de fichiers contenant des caractères
  de contrôle refusés.
- Annulation et fermeture de l'application sans gel de l'interface ; messages d'annulation distincts.
- Nettoyage fiable des dossiers de travail en mode `000` ; sauvegarde conservée sans transformer un succès en échec ;
  scan résistant à une ligne illisible.
- C411/Torznab : la clé d'API est masquée dans toute raison d'erreur (réponse `<error>` comprise) ; une clé collée
  dans l'URL est refusée ; supprimer la source efface URL et clé ; changer d'hôte exige de ressaisir la clé.
- Search : « Supprimer »/« Vider » conservent les lignes dont l'installation est en cours ; le préchauffage ne
  concerne plus que les sources de recherche libre ; écrans vides distincts (sources en erreur / aucune source) ;
  note « 50 premiers termes seulement (N ignorés) ».
- Installation depuis Search : si l'application cible existe déjà dans `/Applications`, l'installation n'a lieu que
  si la version extraite est **strictement supérieure** à la version installée (comparaison numérique des versions du
  bundle) ; sinon (version inférieure, égale, absente ou non numérique) elle est annulée avant toute sauvegarde ou
  remplacement, avec un message clair. Les mises à jour du mode Updates ne sont pas concernées.

## [1.1.0] - 2026-11-30

### Ajouté
- `Generate_App.command` : génère `dist/MacTorrentUpdater.app`, un bundle macOS léger
  (script launcher + `Info.plist` + icône, signature ad hoc) qui réutilise `.venv`
  et le dossier projet via `run.sh`.
- `tools/make_icon.py` : génération de l'icône `AppIcon.iconset` via PySide6 (QPainter) ;
  utilise `assets/AppIcon.png` (1024x1024) s'il est présent.
- Fichier `VERSION` comme source unique de la version du bundle.
- `CHANGELOG.md`.
- Section « Générer l'application (.app) » dans le `README.md`.

### Modifié
- `.gitignore` : ajout de `build/`, `dist/` et `*.app`.

## [1.0.0]

### Ajouté
- Première version : inventaire des applications, détection des mises à jour
  (Sparkle, App Store, sources intégrées et personnalisées), vues standard et compacte.
