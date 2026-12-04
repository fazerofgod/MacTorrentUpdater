"""Désinstallation d'une application : recherche de ses traces et mise à la corbeille.

Inspiré d'AppCleaner. Appariement volontairement strict (un faux positif
supprime des données de l'utilisateur) : profondeur 1 sous chaque racine,
jamais de suivi de lien symbolique, corbeille uniquement (restaurable).
Aucun accès réseau ; toutes les racines sont injectables (tests).
"""

from __future__ import annotations

import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from app.core.installer import bundle_info

SYSTEM_LIBRARY = Path("/Library")
RECEIPTS_DIR = Path("/private/var/db/receipts")

# Dossiers d'éditeur partagés par plusieurs applications : jamais appariés par nom.
VENDOR_DENYLIST = frozenset(
    {
        "google", "microsoft", "adobe", "apple", "mozilla", "jetbrains",
        "oracle", "java", "steam", "cache", "caches", "logs", "tmp",
        "electron", "chromium", "helper", "main", "launcher", "updater",
        "crashpad", "sparkle",
    }
)
_NAME_KEYED = ("Application Support", "Caches", "Logs")
_UUID_PLIST = re.compile(r"\.[0-9a-f-]{36}\.plist$", re.IGNORECASE)


class UninstallError(Exception):
    """Refus de désinstaller (message français affichable)."""


@dataclass(frozen=True)
class Trace:
    path: Path
    category: str
    size_bytes: int = 0
    needs_admin: bool = False
    shared: bool = False  # groupe déclaré aussi par une autre application


@dataclass
class TrashResult:
    trashed: list = field(default_factory=list)
    failed: list = field(default_factory=list)  # (path, raison)


# --------------------------------------------------------------------------
# Racines de recherche
# --------------------------------------------------------------------------


def _search_dirs(home: Path, system_library: Path, receipts_dir: Path):
    """(dossier, catégorie, règle) ; règles : id, idname, group, diag, plist,
    byhost, receipt."""
    out = []
    for lib in (home / "Library", system_library):
        out += [
            (lib / "Preferences", "Préférences", "id"),
            (lib / "Preferences" / "ByHost", "Préférences", "byhost"),
            (lib / "Caches", "Caches", "idname"),
            (lib / "Application Support", "Support d'application", "idname"),
            (lib / "Containers", "Conteneur", "id"),
            (lib / "Group Containers", "Conteneur de groupe", "group"),
            (lib / "Saved Application State", "État sauvegardé", "id"),
            (lib / "Logs", "Journaux", "idname"),
            (lib / "Logs" / "DiagnosticReports", "Rapports de plantage", "diag"),
            (lib / "HTTPStorages", "Données web", "id"),
            (lib / "WebKit", "Données web", "id"),
            (lib / "Cookies", "Cookies", "id"),
            (lib / "Application Scripts", "Scripts", "id"),
            (lib / "LaunchAgents", "Agent/daemon de lancement", "plist"),
            (lib / "LaunchDaemons", "Agent/daemon de lancement", "plist"),
            (lib / "PrivilegedHelperTools", "Outil d'assistance", "id"),
        ]
    out.append((receipts_dir, "Reçu d'installation", "receipt"))
    return out


def _app_roots(home: Path):
    return (Path("/Applications"), home / "Applications")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _by_id(name: str, bid: str) -> bool:
    return bool(bid) and (name == bid or name.startswith(bid + "."))


def _matches(rule, name, bid, names, exe, groups) -> bool:
    low = name.lower()
    if rule == "id":
        return _by_id(low, bid)
    if rule == "idname":
        return _by_id(low, bid) or (
            _norm(name) in names and _norm(name) not in VENDOR_DENYLIST
        )
    if rule == "group":
        return low in groups or bool(bid and low.endswith("." + bid))
    if rule == "diag":
        return bool(exe) and re.match(re.escape(exe) + r"[_-]\d", low) is not None
    if rule == "plist":
        return low.endswith(".plist") and _by_id(low, bid)
    if rule == "byhost":
        return bool(bid) and low.startswith(bid + ".") and bool(_UUID_PLIST.search(low))
    if rule == "receipt":
        return _by_id(low, bid) and low.endswith((".bom", ".plist"))
    return False


# --------------------------------------------------------------------------
# Sécurité, état, tailles
# --------------------------------------------------------------------------


def is_running(app_path: Path) -> bool:
    exe = bundle_info(app_path).get("CFBundleExecutable")
    if not isinstance(exe, str) or not exe:
        return False
    target = str(Path(app_path) / "Contents" / "MacOS" / exe)
    try:
        done = subprocess.run(
            ["pgrep", "-f", "--", re.escape(target)],
            capture_output=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def read_app_groups(app_path: Path) -> list[str]:
    """Groupes d'applications des droits (codesign) ; [] au moindre échec."""
    try:
        done = subprocess.run(
            ["codesign", "-d", "--entitlements", ":-", str(app_path)],
            capture_output=True, timeout=15, check=False,
        )
        start = done.stdout.find(b"<?xml")
        data = plistlib.loads(done.stdout[start:]) if start >= 0 else {}
        groups = data.get("com.apple.security.application-groups", [])
        return [g for g in groups if isinstance(g, str)]
    except Exception:  # noqa: BLE001 - droits illisibles : pas de groupes
        return []


def _under_root(app: Path, home) -> bool:
    return any(root in app.parents for root in _app_roots(home))


def check_removable(app_path, *, home, running=is_running) -> Path:
    app = Path(os.path.normpath(os.path.abspath(app_path)))
    info = bundle_info(app)
    bid = str(info.get("CFBundleIdentifier") or "")
    name = app.stem
    if app.suffix != ".app" or str(app).startswith("/System/"):
        raise UninstallError("Cette application ne peut pas être désinstallée.")
    if bid.lower().startswith("com.apple."):
        raise UninstallError("Les applications Apple ne peuvent pas être désinstallées.")
    if not _under_root(app, home):
        raise UninstallError(
            "Seules les applications de /Applications ou ~/Applications "
            "peuvent être désinstallées."
        )
    own = os.path.realpath(sys.executable) + os.sep
    if own.startswith(os.path.realpath(app) + os.sep):
        raise UninstallError("MacTorrentUpdater ne peut pas se désinstaller lui-même.")
    if running(app):
        raise UninstallError(f"Quittez {name} avant de la désinstaller.")
    return app


def installed_groups(home: Path = None, exclude=None, reader=read_app_groups) -> set[str]:
    """Groupes d'applications déclarés par les applications installées (hors `exclude`)."""
    home = Path.home() if home is None else Path(home)
    skip = os.path.normpath(str(exclude)) if exclude else None
    groups = set()
    for root in _app_roots(home):
        try:
            names = os.listdir(root)
        except OSError:
            continue
        for name in names:
            path = root / name
            if name.endswith(".app") and os.path.normpath(str(path)) != skip:
                groups |= {g.lower() for g in reader(path)}
    return groups


def _tree_size(path: Path) -> int:
    try:
        st = path.lstat()
        total = st.st_size
        if path.is_symlink() or not path.is_dir():
            return total
        for base, dirs, files in os.walk(path, followlinks=False):
            for entry in dirs + files:
                try:
                    total += os.lstat(os.path.join(base, entry)).st_size
                except OSError:
                    pass
        return total
    except OSError:
        return 0


def _needs_admin(path: Path) -> bool:
    try:
        return path.lstat().st_uid != os.getuid() or not os.access(
            path.parent, os.W_OK
        )
    except OSError:
        return True


def _trace(path: Path, category: str) -> Trace:
    return Trace(path, category, _tree_size(path), _needs_admin(path))


# --------------------------------------------------------------------------
# Recherche
# --------------------------------------------------------------------------


def installed_bundle_ids(home: Path = None) -> set[str]:
    """Identifiants des applications de /Applications et ~/Applications."""
    home = Path.home() if home is None else Path(home)
    ids = set()
    for root in _app_roots(home):
        try:
            names = os.listdir(root)
        except OSError:
            continue
        for name in names:
            if name.endswith(".app"):
                bid = str(bundle_info(root / name).get("CFBundleIdentifier") or "")
                if bid.strip():
                    ids.add(bid.strip().lower())
    return ids


def find_traces(
    app_path,
    *,
    other_bundle_ids=(),
    home: Path = None,
    system_library: Path = SYSTEM_LIBRARY,
    receipts_dir: Path = RECEIPTS_DIR,
    app_groups: list[str] | None = None,
    other_groups=(),
    running: Callable[[Path], bool] = is_running,
) -> list[Trace]:
    home = Path.home() if home is None else Path(home)
    app = check_removable(app_path, home=home, running=running)
    info = bundle_info(app)
    bid = str(info.get("CFBundleIdentifier") or "").strip().lower()
    if len(bid) < 3:
        bid = ""
    names = {
        _norm(str(info.get(key) or ""))
        for key in ("CFBundleDisplayName", "CFBundleName")
    } | {_norm(app.stem)}
    names = {n for n in names if len(n) >= 3}
    exe = str(info.get("CFBundleExecutable") or "").strip().lower()
    if len(exe) < 3:
        exe = ""
    groups = {
        g.lower()
        for g in (read_app_groups(app) if app_groups is None else app_groups)
    }
    shared_groups = {str(g).lower() for g in other_groups}

    # Traces d'une autre application dont l'id étend le nôtre (com.foo.App.Pro).
    others = tuple(
        o for o in (str(b).strip().lower() for b in other_bundle_ids)
        if bid and len(o) > len(bid) and o.startswith(bid + ".")
    )

    traces = [_trace(app, "Application")]
    seen = {app}
    for directory, category, rule in _search_dirs(home, system_library, receipts_dir):
        try:
            if directory.is_symlink() or not directory.is_dir():
                continue
            entries = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in entries:
            path = directory / name
            if path in seen or not _matches(rule, name, bid, names, exe, groups):
                continue
            if name.lower().startswith(others):
                continue
            seen.add(path)
            shared = (
                rule == "group" and name.lower() in groups & shared_groups
                and not (bid and name.lower().endswith("." + bid))
            )
            traces.append(replace(_trace(path, category), shared=shared))
    return traces


# --------------------------------------------------------------------------
# Corbeille
# --------------------------------------------------------------------------


def applescript_admin_command(shell_command: str) -> str:
    """Source AppleScript exécutant `shell_command` avec privilèges (échappée)."""
    escaped = shell_command.replace("\\", "\\\\").replace('"', '\\"')
    return f'do shell script "{escaped}" with administrator privileges'


def run_admin(shell_command: str) -> tuple[int, str]:
    try:
        done = subprocess.run(
            ["osascript", "-e", applescript_admin_command(shell_command)],
            capture_output=True, text=True, timeout=300, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return done.returncode, done.stderr


def _unique_destination(trash_dir: Path, name: str, taken: set) -> Path:
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        stem, ext = name, ""
    else:
        ext = "." + ext
    candidate, n = trash_dir / name, 1
    while os.path.lexists(candidate) or candidate in taken:
        n += 1
        candidate = trash_dir / f"{stem} {n}{ext}"
    taken.add(candidate)
    return candidate


def _is_allowed(path: Path, home, system_library, receipts_dir, is_app=False) -> bool:
    if not path.is_absolute() or ".." in path.parts:
        return False
    if is_app:
        if path.suffix != ".app" or path.is_symlink() or not path.is_dir():
            return False
        try:
            check_removable(path, home=home)  # Apple, système, soi-même, en cours
        except UninstallError:
            return False
        return True
    dirs = {d for d, _c, _r in _search_dirs(home, system_library, receipts_dir)}
    return (
        path.parent in dirs and path not in dirs
        and not path.name.lower().startswith("com.apple.")
    )


def _cancelled(err: str) -> bool:
    return "-128" in err or "cancel" in err.lower()  # AppleScript est localisé


def _move_batch(items, trash_dir, taken, check, admin_runner) -> TrashResult:
    """items : (chemin, needs_admin, is_app). Un seul appel privilégié."""
    result, admin = TrashResult(), []
    for path, needs_admin, is_app in items:
        if not check(path, is_app):
            result.failed.append((path, "Chemin non autorisé"))
        elif not os.path.lexists(path):
            result.failed.append((path, "Introuvable"))
        elif needs_admin:
            admin.append((path, _unique_destination(trash_dir, path.name, taken)))
        else:
            dest = _unique_destination(trash_dir, path.name, taken)
            try:
                shutil.move(str(path), str(dest))  # lien déplacé comme lien
                result.trashed.append(path)
            except OSError as exc:
                result.failed.append((path, exc.strerror or str(exc)))
    if admin:
        owner = f"{int(os.getuid())}:{int(os.getgid())}"
        command = "; ".join(
            f"mv -f -- {shlex.quote(str(s))} {shlex.quote(str(d))}; "
            f"chown -hR {owner} {shlex.quote(str(d))}"
            for s, d in admin
        )
        code, err = admin_runner(command)
        for src, _dst in admin:
            if not os.path.lexists(src):
                result.trashed.append(src)
            elif code != 0 and _cancelled(err):
                result.failed.append((src, "Autorisation refusée"))
            else:
                result.failed.append((src, "Déplacement impossible"))
    return result


def move_to_trash(
    traces,
    *,
    home: Path = None,
    system_library: Path = SYSTEM_LIBRARY,
    receipts_dir: Path = RECEIPTS_DIR,
    trash_dir: Path = None,
    admin_runner: Callable[[str], tuple[int, str]] = run_admin,
) -> TrashResult:
    """L'application d'abord : si elle reste en place, rien d'autre n'est supprimé."""
    home = Path.home() if home is None else Path(home)
    trash_dir = home / ".Trash" if trash_dir is None else Path(trash_dir)
    trash_dir.mkdir(parents=True, exist_ok=True)

    def check(path, is_app):
        return _is_allowed(path, home, system_library, receipts_dir, is_app)

    taken = set()
    apps = [t for t in traces if t.category == "Application"][:1]
    others = [t for t in traces if t not in apps]
    items = lambda ts: [(Path(t.path), t.needs_admin, t in apps) for t in ts]  # noqa: E731
    result = _move_batch(items(apps), trash_dir, taken, check, admin_runner)
    if apps and result.failed:
        result.failed += [
            (Path(t.path), "Application non déplacée : rien d'autre n'a été supprimé")
            for t in others
        ]
        return result
    rest = _move_batch(items(others), trash_dir, taken, check, admin_runner)
    result.trashed += rest.trashed
    result.failed += rest.failed
    return result
