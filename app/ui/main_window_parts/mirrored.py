"""Pastilles d'installation communes aux tableaux Updates et Search."""


class MirroredDelegates:
    """Relaie les pastilles d'une installation de l'inventaire (clé
    `path:...`) vers le délégué d'Updates et celui de Search.

    Le second ne peint que les lignes de recherche qui portent cette clé
    (`install_key`) : les autres l'ignorent. Toute lecture (`row_state`, ...)
    interroge le délégué principal.
    """

    _MIRRORED = frozenset(
        {"set_row_progress", "clear_row_progress", "set_row_error"}
    )

    def __init__(self, primary, mirror, wanted=lambda key: True):
        self._primary = primary
        self._mirror = mirror
        # `wanted(clé)` : une ligne de recherche porte-t-elle cette clé ?
        # (évite d'activer des pastilles sans ligne dans l'autre tableau).
        self._wanted = wanted

    def __getattr__(self, name):
        target = getattr(self._primary, name)
        if name not in self._MIRRORED:
            return target
        mirrored = getattr(self._mirror, name)

        def call(*args, **kwargs):
            result = target(*args, **kwargs)
            key = args[0] if args else None
            if name == "clear_row_progress" or self._wanted(key):
                mirrored(*args, **kwargs)
            return result

        return call
