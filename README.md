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

## Utilisation

1. **Options → Rescanner les applications** pour construire l'inventaire.
2. **Vérifier les versions** pour interroger les sources.
3. **+ Ajouter une source** pour gérer les sites : coller l'URL de recherche,
   cliquer **Analyser la page**, choisir la structure détectée, puis **Tester**.
4. Basculer en **Vue compacte** pour ne voir que les mises à jour disponibles.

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
