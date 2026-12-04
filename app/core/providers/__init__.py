# app/core/providers/__init__.py
from app.core.providers.torrentmac import TorrentMacProvider
from app.core.providers.macappdownload import MacAppDownloadProvider
from app.core.providers.homebrew import HomebrewCaskProvider
from app.core.providers.github import GitHubReleasesProvider
from app.core.providers.torznab import TorznabProvider

_homebrew = HomebrewCaskProvider()

# Homebrew puis GitHub en dernier : la priorité du repli historique ne change pas.
# GitHub déduit son dépôt de l'index Homebrew, qu'il partage.
# Torznab (C411) est en dernier et inactif tant qu'il n'est pas configuré.
DEFAULT_PROVIDERS = [
    TorrentMacProvider(),
    MacAppDownloadProvider(),
    _homebrew,
    GitHubReleasesProvider(_homebrew),
    TorznabProvider(),
]
