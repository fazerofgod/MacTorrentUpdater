# MacTorrentUpdater 1.0

Application macOS (Python / PySide6) qui inventorie les applications installées
et détecte leurs mises à jour sur plusieurs sources, sans jamais modifier les apps.

## Fonctionnalités

- **Inventaire local** : scan de `/Applications` (version, build, icône, flux Sparkle).
- **Sources officielles** : flux Sparkle, puis App Store en repli.
- **Sources intégrées** : TorrentMac, MacAppDownload, Homebrew Cask, GitHub Releases.
- **Sources personnalisées** : ajout d'un site par son URL de recherche (`{query}`),
  avec **analyse automatique de la structure** des pages de résultats (XPath) et
  test intégré. Les sources intégrées sont aussi modifiables. Une case
  « Est-ce un site torrent ? » donne la priorité à ces sites.
- **Correspondance prudente** : comparaison stricte des noms et des versions
  (`>`), refus des betas et des résultats ambigus.
- **Vue standard** : une colonne par source, avec des badges d'état
  (MAJ disponible, à jour, introuvable, erreur, non vérifié).
- **Vue compacte** : uniquement les apps à mettre à jour, avec la meilleure
  version et la source retenue.
- **Liens** : ouverture directement sur la zone de téléchargement de la page
  quand elle est détectable (`#id` ou fragment de texte).
- **Langue** : Français ou English, au choix dans Actions > Langue (appliqué tout de suite, sans redémarrage).
- **Confort** : thème clair, journal détachable, annulation des traitements,
  réglages persistés, traitements réseau hors thread UI.

## Prérequis

- macOS
- Python 3.12 (recommandé)

## Installation et lancement

```bash
git clone https://github.com/fazerofgod/MacTorrentUpdater.git
cd MacTorrentUpdater
./run.sh
```

`run.sh` crée l'environnement virtuel `.venv`, installe les dépendances de
`requirements.txt` (PySide6, requests, lxml) et lance l'application.
`MacTorrentUpdater.command` permet de la lancer d'un double-clic depuis le Finder.

## Générer l'application (.app)

```bash
./Generate_App.command
```

Le script crée `dist/MacTorrentUpdater.app` (icône, `Info.plist`, signature ad hoc),
sans Terminal ni dépendance supplémentaire. Pour tester : `open dist/MacTorrentUpdater.app`
(les journaux sont dans `data/logs/launcher.log`).

Limite : le `.app` reste lié au dossier du projet et à son `.venv` (il lance `run.sh`).
Il n'est pas déplaçable ; si le dossier change de place, relancer `Generate_App.command`.
Pour une icône personnalisée, déposer une image 1024x1024 dans `assets/AppIcon.png`.
La version du bundle provient du fichier `VERSION`.

## Utilisation

1. **Options → Rescanner les applications** pour construire l'inventaire.
2. **Vérifier les versions** pour interroger les sources. Les apps sont vérifiées en parallèle
   (réglage « Vérifications simultanées », de 1 à 12, défaut 6 ; fenêtre glissante suivant l'ordre affiché).
3. **+ Ajouter une source** pour gérer les sites : coller l'URL de recherche,
   cliquer **Analyser la page**, choisir la structure détectée, puis **Tester**.
4. Basculer en **Vue compacte** pour ne voir que les mises à jour disponibles.

## Mise à jour automatique

Le bouton **Mettre à jour** (remplace la flèche de téléchargement) n'est actif que si une
nouvelle version est détectée et qu'un torrent plus récent existe chez TorrentMac ou C411 (la version la plus haute
est utilisée, TorrentMac à égalité).

- **Prérequis** : `aria2c` (`brew install aria2`). Un message d'aide s'affiche si l'outil est absent.
- **Déroulé** (asynchrone, avec progression) : 1) torrent, 2) téléchargement via aria2c,
  3) extraction (zip, dmg, `.pkg`, `tar.*` ou `.app`), 4) installation dans `/Applications` avec remplacement de l'app
  existante (restauration en cas d'échec), 5) suppression de l'attribut de quarantaine
  (`xattr -drs com.apple.quarantine`) sur l'app installée.
- **Formats** : `.zip`, `.dmg`, `.pkg`, `.tar`, `.tar.gz`/`.tgz`, `.tar.bz2`/`.tbz2`, `.tar.xz`/`.txz`
  (zstd et lz4 non pris en charge). Les `.pkg` sont extraits avec `pkgutil --expand-full`, sans exécuter
  les scripts `preinstall`/`postinstall` et sans root. Un paquet sans `.app` est refusé ; un avertissement
  s'affiche si le paquet contient des scripts non exécutés ou n'est pas signé.
- **Parallélisme** : plusieurs mises à jour peuvent être lancées en même temps (réglage « Mises à jour simultanées »,
  de 1 à 4, défaut 2) ; les autres apps attendent (« En attente… »). Un seul prompt administrateur est affiché à la fois.
  Chaque ligne affiche sa progression et peut être annulée individuellement ; un bouton d'annulation globale est aussi disponible.
- **Droits** : l'installation se fait sans `sudo`, directement dans `/Applications`. Si macOS refuse
  l'écriture, autoriser MacTorrentUpdater dans **Réglages Système → Confidentialité et sécurité →
  Gestion des apps**, ou accorder **Accès complet au disque**.
- **aria2** : vérifié au lancement. S'il manque, une popin propose de l'installer (`brew install aria2`).
  En cas de refus, les mises à jour sont indisponibles ; l'entrée de menu **Installer aria2** permet de relancer l'installation.
- **Progression** : le bouton affiche « Mise à jour XX % — étape » (Téléchargement, Décompressage,
  Re-décompressage, Installation, Vérification des droits), avec une barre verte.
- **Double archive** : une archive imbriquée (zip, dmg, pkg ou tar, profondeur 2 max) est décompressée automatiquement.
- **Réparation des droits** : d'après `macos_app_repair` (version Swift RepairKit). Le mot de passe
  administrateur n'est demandé que si nécessaire (refus de permission) ; un refus n'est qu'un avertissement.
- **Vue compacte** : le bouton « Site · vX.Y.Z » ouvre la page de téléchargement ; sa flèche donne accès aux autres
  sources et à **Ignorer les mises à jour**. **Mettre à jour** n'apparaît que si le torrent est à la dernière version.
- **Journal** : horodatage, application, étape et niveau (couleurs), avec bouton **Copier**. Les secrets sont masqués
  et le journal est limité à 5000 lignes.
- **Limites** : Homebrew est requis pour l'installation automatique d'aria2.

## Désinstallation

Clic droit sur une application d'Updates > « Désinstaller… » : la popin liste l'application et ses traces
(préférences, caches, support d'application, conteneurs, agents de lancement, reçus…), toutes cochées. Les éléments
sont placés dans la corbeille (restaurables) ; ceux de `/Library` demandent le mot de passe administrateur (une seule
fois). L'application doit être quittée ; les applications Apple et hors `/Applications` sont refusées.

## Mode Search

Le bouton **Updates | Search**, à gauche de l'en-tête (juste après le titre), bascule entre la vue des mises à jour
et la recherche libre. Le dernier mode utilisé est mémorisé, et l'état de chaque vue est conservé. En mode Search,
la ligne d'état de la fenêtre (messages de cache et d'inventaire) est masquée : la page a la sienne.

- **Saisie** : un champ d'une ligne, identique au filtre d'Updates. **Entrée** (ou **Rechercher**) lance la recherche.
  Toute la saisie est UNE requête (espaces réduits ; la virgule n'est pas un séparateur). Une saisie vide ne fait rien :
  le tableau est conservé et la ligne d'état donne un indice.
- **Résultats remplacés** : chaque nouvelle recherche vide le tableau au lancement (les lignes dont l'installation est
  en cours sont conservées), puis le remplit. Les doublons d'une même recherche sont retirés (même source et même URL,
  à défaut même titre). La ligne d'état indique le nombre de résultats, les doublons et les sources en erreur ; « Aucun
  résultat pour « X » » s'affiche si rien n'est trouvé (message distinct si toutes les sources ont échoué).
- **Progression réelle** : sous le champ, une barre déterminée avance à mesure que chaque source termine
  (« TorrentMac ✓ · MacAppDownload… (2/3) »), avec un état « Préparation des sources… » avant la première requête.
  Le bouton **Annuler** est à côté de la barre. La recherche ne tourne jamais en même temps qu'un scan ou une vérification.
- **Pertinence** : un résultat n'est gardé que si chaque mot de la requête débute un mot de son titre (casse, accents et
  ponctuation ignorés) : « mole » trouve « Mole 1.22.0 for Mac » mais pas « SnapGene 8.2.3 ». Le filtre s'applique à
  toutes les sources, C411 comprise.
- **Gestion** : **Supprimer la sélection** (touche Suppr) retire les lignes choisies ; **Vider** efface tous les résultats.
- **Actions** : pour TorrentMac, le bouton dépend de l'application installée : **Installer** (absente de `/Applications`),
  **Mettre à jour** (installée et résultat strictement plus récent ; même flux que dans Updates, la pastille de progression
  apparaît dans les deux vues) ou **À jour** (grisé, la version installée est dans l'infobulle). L'installée est reconnue
  par nom de produit, d'abord dans l'inventaire d'Updates, sinon dans `/Applications`. C411 se comporte de la même
  façon. Les autres résultats s'ouvrent ou se copient via le bouton scindé (chevron : page, lien torrent).
- **Secrets** : les clés d'API (`apikey`, `token`…) ne sont jamais affichées ni journalisées.

## Source C411 (Torznab)

C411 est interrogée via un point d'accès Torznab (Prowlarr, Jackett ou tout indexeur compatible).

1. Ouvrir **Options → Gérer les sources…**, puis sélectionner **C411**.
2. Coller l'URL Torznab complète (« Copier l'URL du flux Torznab » dans Prowlarr ou Jackett) et renseigner la **Clé API**.
   La clé ne doit pas figurer dans l'URL.
3. Cliquer **Tester** pour vérifier la connexion, puis **Enregistrer**.
4. Champ **Catégories** (défaut `4030`, applications Mac) : après un test réussi, **Choisir…** liste les catégories
   de l'indexeur.

- La clé est stockée localement, dans `~/Library/Application Support/MacTorrentUpdater/data/settings.json`
  (mode 0600 ; le `data/` du projet est copié là au premier lancement).
- Tant que l'URL ou la clé n'est pas renseignée, la source reste inactive.

## Données locales

Réglages, cache, journaux et téléchargements sont stockés dans `data/`.
Ce dossier n'est pas versionné : il est créé au premier lancement.

## Tests

```bash
.venv/bin/python -m pip install pytest
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests -q
```

## Structure

```
app/
  core/        scan, cache, réglages, providers et moteur de recherche
  ui/          fenêtre principale, modèle de table, thème, popin des sources
tests/         tests unitaires et d'interface (hors réseau)
tools/         utilitaires de développement
```
