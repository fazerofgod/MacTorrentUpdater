# app/core/providers/__init__.py
from app.core.providers.torrentmac import TorrentMacProvider
from app.core.providers.macappdownload import MacAppDownloadProvider
from app.core.providers.homebrew import HomebrewCaskProvider
from app.core.providers.github import GitHubReleasesProvider

_homebrew = HomebrewCaskProvider()

# Homebrew puis GitHub en dernier : la priorité du repli historique ne change pas.
# GitHub déduit son dépôt de l'index Homebrew, qu'il partage.
DEFAULT_PROVIDERS = [
    TorrentMacProvider(),
    MacAppDownloadProvider(),
    _homebrew,
    GitHubReleasesProvider(_homebrew),
]
