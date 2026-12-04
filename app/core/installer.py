"""Extraction, montage et remplacement d'une application téléchargée.

Le contenu téléchargé n'est pas fiable : tout appel système utilise une liste
d'arguments, des chemins absolus et un délai ; aucun shell, aucun sudo, aucun
script téléchargé n'est exécuté.
"""

from __future__ import annotations

import logging
import os
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

try:  # normalisation de nom partagée avec les providers
    from app.core.providers.base import product_key
except ImportError:  # pragma: no cover - repli sans dépendance
    def product_key(value: str) -> str:
        return "".join(c for c in value.casefold() if c.isalnum())

DITTO = "/usr/bin/ditto"
HDIUTIL = "/usr/bin/hdiutil"
XATTR = "/usr/bin/xattr"
PGREP = "/usr/bin/pgrep"
CODESIGN = "/usr/bin/codesign"
FIND = "/usr/bin/find"
OSASCRIPT = "/usr/bin/osascript"
SH = "/bin/sh"
TAR = "/usr/bin/tar"
PKGUTIL = "/usr/sbin/pkgutil"  # pas /usr/bin : vérifié sur macOS 26

log = logging.getLogger(__name__)

ZIP_MAGIC = b"PK\x03\x04"
XAR_MAGIC = b"xar!"  # paquet .pkg « à plat »
GZIP_MAGIC = b"\x1f\x8b"
BZIP2_MAGIC = b"BZh"
XZ_MAGIC = b"\xfd7zXZ\x00"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
LZ4_MAGIC = b"\x04\x22\x4d\x18"
TAR_MAGIC_OFFSET = 257  # « ustar » dans l'en-tête d'une archive tar
TAR_SUFFIXES = (
    ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz",
)
PKG_SUFFIXES = (".pkg", ".mpkg")
# Reconnus seulement pour être refusés clairement (binaire externe requis).
UNSUPPORTED_SUFFIXES = (".zst", ".tzst", ".lz4")
MAX_ZIP_ENTRIES = 50_000
MAX_ZIP_BYTES = 40 * 2**30
MAX_ZIP_RATIO = 1000
MAX_SEARCH_DEPTH = 3
MAX_NESTED = 2  # archives imbriquées (zip/tar/dmg/pkg dans une archive)
PKG_SEARCH_DEPTH = 6  # profondeur de recherche du .app sous Payload/
PKG_ESTIMATE_FACTOR = 3  # espace libre exigé : 3 × la taille du .pkg
PKG_WATCH_INTERVAL = 1.0  # secondes entre deux mesures pendant l'expansion
PKG_DISK_MARGIN = 256 * 2**20  # espace libre minimal pendant l'expansion
TAR_LIST_MAX_BYTES = 64 * 2**20  # sortie de `tar -t` plafonnée (mémoire)
TAR_MAX_NAME_BYTES = 1024  # PATH_MAX : un nom plus long est refusé
TAR_MAX_DEPTH = 64  # composantes d'un chemin d'archive
TAR_CANCEL_EVERY = 500  # lignes entre deux contrôles d'annulation
# Désactive la fusion des entrées AppleDouble « ._x » (copyfile) : le
# listing montre alors chaque entrée avec sa vraie taille, et aucune ACL ni
# aucun attribut ne peut être appliqué par la bibliothèque à l'extraction.
TAR_RAW_ENTRIES = ["--options", "!mac-ext"]
DITTO_TIMEOUT = 3600
HDIUTIL_TIMEOUT = 600
TAR_TIMEOUT = 3600
PKGUTIL_TIMEOUT = 1800
SHORT_TIMEOUT = 60


class InstallCancelled(Exception):
    """Commande externe interrompue à la demande de l'utilisateur."""


class InstallError(Exception):
    """Échec d'installation ; `message` est destiné à l'utilisateur."""

    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage
        self.message = message


# --------------------------------------------------------------------------
# Utilitaires
# --------------------------------------------------------------------------


def _text(data) -> str:
    if isinstance(data, bytes):
        data = data.decode("utf-8", "replace")
    return (data or "").strip()


def _human(size: float) -> str:
    """Taille lisible pour le journal (o, Ko, Mo, Go)."""
    for unit in ("o", "Ko", "Mo", "Go"):
        if size < 1024 or unit == "Go":
            return f"{size:.0f} o" if unit == "o" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} Go"  # pragma: no cover - inatteignable


def _printable(text: str, limit: int = 120) -> str:
    """Texte sûr pour un message ou un journal : pas de contrôle, borné."""
    clean = "".join("?" if ord(c) < 32 or ord(c) == 127 else c for c in text)
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _is_tar_name(name: str) -> bool:
    return name.lower().endswith(TAR_SUFFIXES)


def _archive_stem(path: Path) -> str:
    """Nom sans extension, y compris les suffixes composés (.tar.gz…)."""
    name = Path(path).name
    lower = name.lower()
    for suffix in sorted(TAR_SUFFIXES, key=len, reverse=True):
        if lower.endswith(suffix):
            return name[: -len(suffix)]
    return Path(path).stem


CANCEL_POLL = 0.2
KILL_GRACE = 5.0


def _run_cancellable(
    cmd: list[str],
    *,
    timeout: float,
    input: bytes | None,
    is_cancelled: Callable[[], bool],
    watch: Callable[[], None] | None = None,
) -> subprocess.CompletedProcess:
    """Popen + sondage : termine la commande dès que l'annulation est demandée.

    `watch`, s'il est fourni, est appelé à chaque sondage ; une exception
    qu'il lève termine la commande puis est propagée (plafonds en cours
    d'exécution).
    """
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + timeout

    def stop() -> None:
        proc.terminate()
        try:
            proc.communicate(timeout=KILL_GRACE)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()

    pending_input = input
    while True:
        if is_cancelled():
            stop()
            raise InstallCancelled()
        if time.monotonic() >= deadline:
            stop()
            raise subprocess.TimeoutExpired(cmd, timeout)
        if watch is not None:
            try:
                watch()
            except BaseException:
                stop()
                raise
        try:
            out, err = proc.communicate(pending_input, timeout=CANCEL_POLL)
            return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            pending_input = None
        except BaseException:
            proc.kill()
            proc.communicate()
            raise


def _run(
    run: Callable,
    cmd: list[str],
    *,
    stage: str,
    timeout: float,
    input: bytes | None = None,
    check: bool = True,
    what: str = "",
    is_cancelled: Callable[[], bool] | None = None,
    watch: Callable[[], None] | None = None,
):
    """Exécute une commande (liste, sans shell) et traduit les erreurs.

    Avec `is_cancelled` (ou `watch`) et le `run` par défaut, la commande est
    sondée et interrompue à l'annulation (InstallCancelled) ou quand `watch`
    lève une exception. Un `run` injecté est appelé tel quel (tests), après
    un contrôle d'annulation.
    """
    kwargs = {"capture_output": True, "timeout": timeout}
    if input is not None:
        kwargs["input"] = input
    try:
        if (is_cancelled is not None or watch is not None) and (
            run is subprocess.run
        ):
            result = _run_cancellable(
                cmd, timeout=timeout, input=input,
                is_cancelled=is_cancelled or (lambda: False), watch=watch,
            )
        else:
            if is_cancelled is not None and is_cancelled():
                raise InstallCancelled()
            result = run(cmd, **kwargs)
    except subprocess.TimeoutExpired:
        raise InstallError(
            stage, f"{what or Path(cmd[0]).name} : délai dépassé."
        )
    except OSError as exc:
        raise InstallError(
            stage, f"{what or Path(cmd[0]).name} impossible : {exc}"
        )
    if check and result.returncode != 0:
        detail = _text(getattr(result, "stderr", b""))[:300]
        if "permission denied" in detail.lower() or (
            "operation not permitted" in detail.lower()
        ):
            raise InstallError(
                stage,
                "Droits insuffisants pour écrire à cet endroit "
                f"({what or Path(cmd[0]).name}).",
            )
        raise InstallError(
            stage,
            f"{what or Path(cmd[0]).name} a échoué "
            f"(code {result.returncode})"
            + (f" : {detail}" if detail else "."),
        )
    return result


def chmod_no_follow(target) -> None:
    """chmod u+rwx sans suivre les liens ; ignoré sur un lien symbolique."""
    if os.path.islink(target):
        return
    try:
        if os.chmod in os.supports_follow_symlinks:
            os.chmod(target, stat.S_IRWXU, follow_symlinks=False)
        else:
            os.chmod(target, stat.S_IRWXU)
    except NotImplementedError:
        os.chmod(target, stat.S_IRWXU)


def _call_rmtree(path, on_error: Callable[[BaseException], None]) -> None:
    """shutil.rmtree avec un gestionnaire d'erreurs indépendant de la version.

    Python 3.12 appelle `onexc(func, chemin, exception)` avec `func` valant
    os.open, os.scandir, os.rmdir… : réessayer `func(chemin)` y est invalide
    (TypeError). Ici le gestionnaire ne fait que consigner l'exception.
    """
    def collect(_func, _target, exc):
        if isinstance(exc, tuple):  # `onerror` : (type, valeur, trace)
            exc = exc[1]
        on_error(exc)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=collect)
    else:  # pragma: no cover - dépend de la version de Python
        shutil.rmtree(path, onerror=collect)


def _unlock_tree(root) -> None:
    """chmod u+rwx des dossiers d'une arborescence, sans suivre les liens.

    Au mieux : une erreur sur un élément n'interrompt pas le parcours.
    """
    pending = [os.fspath(root)]
    while pending:
        current = pending.pop()
        try:
            chmod_no_follow(current)
        except OSError:
            pass
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue


def remove_tree(path) -> None:
    """Supprime un dossier, y compris en lecture seule ou de mode 000.

    Première passe sans modifier les droits ; en cas d'échec, les dossiers
    sont déverrouillés (chmod u+rwx, jamais à travers un lien symbolique)
    puis la suppression est reprise. Lève OSError si un reste subsiste.
    """
    first: list[BaseException] = []
    _call_rmtree(path, first.append)
    if not first:
        return
    _unlock_tree(path)
    again: list[BaseException] = []
    _call_rmtree(path, again.append)
    if again:
        exc = again[0]
        if isinstance(exc, OSError):
            raise exc
        raise OSError(str(exc))


_rmtree = remove_tree


def bundle_info(app_path: Path) -> dict:
    """Lit Info.plist ; dictionnaire vide si illisible."""
    try:
        with (Path(app_path) / "Contents" / "Info.plist").open("rb") as fh:
            info = plistlib.load(fh)
    except Exception:  # noqa: BLE001 - plist illisible ou absent
        return {}
    return info if isinstance(info, dict) else {}


def bundle_id(app_path: Path) -> str | None:
    value = bundle_info(app_path).get("CFBundleIdentifier")
    return value.strip() if isinstance(value, str) and value.strip() else None


# --------------------------------------------------------------------------
# Détection et validation
# --------------------------------------------------------------------------


def _unsupported_compression(extension: str, name: str, stage: str):
    return InstallError(
        stage,
        f"Archives {extension} non prises en charge : {_printable(name)}. "
        "Décompresse-la manuellement.",
    )


def detect_kind(path: Path, stage: str = "extract") -> str:
    """Retourne « app », « dmg », « zip », « tar » ou « pkg ».

    Les octets magiques priment sur le suffixe (sauf .dmg : une image UDBZ
    commence par « BZh »). Un .zst/.lz4 est refusé explicitement : bsdtar ne
    les lit qu'avec un binaire externe absent de la chaîne de confiance.
    Inconnu : erreur.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    name = path.name.lower()
    if path.is_dir() and not path.is_symlink():
        if suffix == ".app":
            return "app"
        if suffix in PKG_SUFFIXES:
            return "pkg"  # paquet en dossier (ancien format)
    if path.is_file():
        try:
            with path.open("rb") as handle:
                head = handle.read(TAR_MAGIC_OFFSET + 5)
        except OSError as exc:
            raise InstallError(stage, f"Lecture impossible : {exc}")
        if head[:4] == ZIP_MAGIC:
            return "zip"
        if suffix == ".dmg":
            return "dmg"
        if head[:4] == XAR_MAGIC:
            return "pkg"
        if head[:4] == ZSTD_MAGIC or name.endswith((".zst", ".tzst")):
            raise _unsupported_compression(".zst", path.name, stage)
        if head[:4] == LZ4_MAGIC or name.endswith(".lz4"):
            raise _unsupported_compression(".lz4", path.name, stage)
        if (
            head[:2] == GZIP_MAGIC
            or (head[:3] == BZIP2_MAGIC and head[3:4].isdigit())
            or head[:6] == XZ_MAGIC
            or head[TAR_MAGIC_OFFSET:TAR_MAGIC_OFFSET + 5] == b"ustar"
        ):
            return "tar"
        # Magie ambiguë (tar ancien sans « ustar », paquet tronqué) : suffixe.
        if suffix in PKG_SUFFIXES:
            return "pkg"
        if _is_tar_name(name):
            return "tar"
    raise InstallError(
        stage,
        f"Format de téléchargement non reconnu : {_printable(path.name)}",
    )


def validate_zip(
    path: Path,
    *,
    max_entries: int = MAX_ZIP_ENTRIES,
    max_bytes: int = MAX_ZIP_BYTES,
    max_ratio: int = MAX_ZIP_RATIO,
    stage: str = "extract",
    stats: dict | None = None,
) -> int:
    """Refuse chemins dangereux, bombes et archives trop nombreuses.

    Retourne le nombre d'entrées ; `stats`, si fourni, reçoit aussi
    « entries » et « bytes » (taille décompressée annoncée).
    """
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise InstallError(stage, f"Archive zip illisible : {exc}")

    with archive:
        infos = archive.infolist()
        if len(infos) > max_entries:
            raise InstallError(
                stage, f"Archive suspecte : {len(infos)} entrées."
            )

        total = 0
        for info in infos:
            name = info.filename
            parts = re.split(r"[\\/]", name)
            if (
                "\x00" in name
                or name.startswith(("/", "\\"))
                or re.match(r"^[A-Za-z]:", name)
                or ".." in parts
            ):
                raise InstallError(
                    stage, f"Archive refusée : chemin dangereux « {name} »."
                )
            total += info.file_size
            if (
                info.compress_size > 0
                and info.file_size > 10 * 2**20
                and info.file_size / info.compress_size > max_ratio
            ):
                raise InstallError(
                    stage, f"Archive refusée : taux de compression suspect "
                    f"({name})."
                )
            if total > max_bytes:
                raise InstallError(
                    stage,
                    "Archive refusée : taille décompressée excessive.",
                )
    if stats is not None:
        stats.update(entries=len(infos), bytes=total)
    return len(infos)


def audit_symlinks(root: Path, stage: str = "extract") -> None:
    """Refuse tout lien symbolique dont la cible sort de `root`."""
    root_real = os.path.realpath(root)
    for current, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = os.path.join(current, name)
            if not os.path.islink(path):
                continue
            target = os.readlink(path)
            if not os.path.isabs(target):
                target = os.path.join(current, target)
            real = os.path.realpath(target)
            if real != root_real and not real.startswith(root_real + os.sep):
                raise InstallError(
                    stage,
                    "Contenu refusé : lien symbolique sortant "
                    f"({name} → {os.readlink(path)}).",
                )


# --------------------------------------------------------------------------
# Archives tar (tar, tar.gz, tar.bz2, tar.xz) : validation par listing
# --------------------------------------------------------------------------

_BSDTAR_ESCAPES = {
    "n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f",
    "v": "\v", "\\": "\\",
}


def _unescape_bsdtar(text: str) -> str:
    """Inverse de l'échappement de `tar -t` (\\n, \\t, \\\\, \\ooo).

    bsdtar n'affiche jamais un caractère de contrôle brut : un saut de ligne
    dans un nom devient « \\n ». Les octets non ASCII sont aussi écrits en
    octal selon la locale. Séquence inconnue : refus (fail closed).
    """
    out = bytearray()
    index = 0
    while index < len(text):
        char = text[index]
        if char != "\\":
            out += char.encode("utf-8", "replace")
            index += 1
            continue
        octal = text[index + 1:index + 4]
        if len(octal) == 3 and all(c in "01234567" for c in octal):
            out.append(int(octal, 8) & 0xFF)
            index += 4
        elif text[index + 1:index + 2] in _BSDTAR_ESCAPES:
            out += _BSDTAR_ESCAPES[text[index + 1]].encode()
            index += 2
        else:
            raise ValueError(text)
    return out.decode("utf-8", "replace")


def _stream_tar_listing(
    cmd: list[str],
    *,
    stage: str,
    timeout: float,
    is_cancelled: Callable[[], bool] | None,
    max_lines: int,
    max_bytes: int,
) -> tuple[int, bytes, bytes]:
    """Lance `tar -t` en flux : tue le processus si la sortie dépasse un plafond.

    Une bombe de millions d'entrées vides tient dans quelques Mo compressés ;
    sans plafond, `capture_output` la matérialiserait en mémoire.
    """
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    chunks: list[bytes] = []
    errors: list[bytes] = []
    state = {"lines": 0, "bytes": 0, "over": ""}

    def pump_out() -> None:
        try:
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    return
                state["bytes"] += len(chunk)
                state["lines"] += chunk.count(b"\n")
                if state["lines"] > max_lines:
                    state["over"] = "lines"
                elif state["bytes"] > max_bytes:
                    state["over"] = "bytes"
                if state["over"]:
                    proc.kill()
                    return
                chunks.append(chunk)
        except (OSError, ValueError):
            return

    def pump_err() -> None:
        kept = 0
        try:
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    return
                if kept < 65536:
                    errors.append(chunk)
                    kept += len(chunk)
        except (OSError, ValueError):
            return

    threads = [
        threading.Thread(target=pump_out, daemon=True),
        threading.Thread(target=pump_err, daemon=True),
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                proc.wait(timeout=CANCEL_POLL)
                break
            except subprocess.TimeoutExpired:
                pass
            if is_cancelled is not None and is_cancelled():
                raise InstallCancelled()
            if time.monotonic() >= deadline:
                raise InstallError(stage, "Lecture de l'archive tar : délai dépassé.")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for thread in threads:
            thread.join(timeout=KILL_GRACE)
        for pipe in (proc.stdout, proc.stderr):
            try:
                pipe.close()
            except OSError:
                pass
    if state["over"] == "lines":
        raise InstallError(
            stage, f"Archive suspecte : plus de {max_lines} entrées."
        )
    if state["over"] == "bytes":
        raise InstallError(
            stage, "Archive suspecte : listing du contenu trop volumineux."
        )
    return proc.returncode, b"".join(chunks), b"".join(errors)


def _tar_listing(
    archive: Path,
    *,
    long: bool,
    run: Callable,
    stage: str,
    is_cancelled: Callable[[], bool] | None,
    max_lines: int,
) -> list[str]:
    """Lignes de `tar -tvf` (long) ou `tar -tf` ; jamais d'extraction."""
    cmd = [TAR, "-tvf" if long else "-tf", str(archive)]
    if long:
        cmd.append("--numeric-owner")  # pas de nom d'utilisateur libre
    cmd += TAR_RAW_ENTRIES
    what = "Lecture de l'archive tar"
    if run is subprocess.run:
        code, out, err = _stream_tar_listing(
            cmd, stage=stage, timeout=TAR_TIMEOUT, is_cancelled=is_cancelled,
            max_lines=max_lines, max_bytes=TAR_LIST_MAX_BYTES,
        )
    else:
        result = _run(
            run, cmd, stage=stage, timeout=TAR_TIMEOUT, check=False,
            what=what, is_cancelled=is_cancelled,
        )
        code, out = result.returncode, result.stdout or b""
        err = getattr(result, "stderr", b"")
        if isinstance(out, str):
            out = out.encode("utf-8", "replace")
    if code != 0:
        detail = _text(err)[:300]
        raise InstallError(
            stage,
            "Archive tar illisible ou corrompue"
            + (f" : {detail}" if detail else "."),
        )
    lines = out.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    if len(lines) > max_lines:
        raise InstallError(
            stage, f"Archive suspecte : plus de {max_lines} entrées."
        )
    return [line.decode("utf-8", "replace") for line in lines]


def _fold_parts(name: str) -> list[str]:
    """Composantes normalisées (casse et Unicode repliés) sans « . » ni vide."""
    return [
        unicodedata.normalize("NFD", part).casefold()
        for part in name.split("/")
        if part not in ("", ".")
    ]


_LONG_LINE = re.compile(
    r"(\S+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+\S+\s+\S+\s+\S+ (.*)\Z",
    re.DOTALL,
)


def _prefixes(parts: list[str]):
    """Préfixes cumulés « a », « a/b »… construits en temps linéaire."""
    prefix = ""
    for part in parts:
        prefix = f"{prefix}/{part}" if prefix else part
        yield prefix


def validate_tar(
    archive: Path,
    *,
    stats: dict | None = None,
    run: Callable = subprocess.run,
    max_entries: int = MAX_ZIP_ENTRIES,
    max_bytes: int = MAX_ZIP_BYTES,
    max_ratio: int = MAX_ZIP_RATIO,
    stage: str = "extract",
    is_cancelled: Callable[[], bool] | None = None,
) -> int:
    """Valide une archive tar par son listing (aucune extraction).

    Deux listings (`tar -tvf --numeric-owner` : types et tailles ; `tar -tf` :
    noms exacts), tous deux avec les entrées AppleDouble « ._x » non fusionnées
    (sinon bsdtar les masque et leur taille n'est pas comptée), sont recoupés
    ligne à ligne ; tout écart, toute ligne non reconnue ou tout nom ambigu est
    un refus. Les colonnes de la ligne longue sont fixes (propriétaire
    numérique) : le nom exact connu par `-tf` est cherché juste après, ce qui
    rend le découpage « nom -> cible » non ambigu. Refuse : chemins absolus ou
    avec « .. », noms de plus de TAR_MAX_NAME_BYTES octets ou de plus de
    TAR_MAX_DEPTH composantes, caractères de contrôle, périphériques/tubes,
    liens physiques ou symboliques absolus (les liens symboliques relatifs
    sont ré-audités après extraction), écriture à travers un lien de
    l'archive, trop d'entrées, taille décompressée excessive, taux de
    compression suspect. L'annulation est contrôlée pendant l'analyse.
    Retourne le nombre d'entrées ; `stats` reçoit « entries » et « bytes ».
    """
    archive = Path(archive).absolute()
    started = time.monotonic()
    common = dict(
        run=run, stage=stage, is_cancelled=is_cancelled, max_lines=max_entries
    )
    long_lines = _tar_listing(archive, long=True, **common)
    name_lines = _tar_listing(archive, long=False, **common)
    if len(long_lines) != len(name_lines):
        raise InstallError(
            stage,
            "Archive refusée : listings incohérents (noms de fichiers "
            "ambigus).",
        )

    def refuse(reason: str, name: str) -> InstallError:
        return InstallError(
            stage, f"Archive refusée : {reason} « {_printable(name)} »."
        )

    def bounded(raw: str, what: str) -> None:
        # chaque octet occupe au plus 4 caractères (\ooo) dans le listing
        if len(raw) > 4 * TAR_MAX_NAME_BYTES:
            raise refuse(f"{what} trop long", raw[:40])

    total = 0
    symlinks: set[str] = set()
    for index, (raw_name, line) in enumerate(zip(name_lines, long_lines)):
        if (
            is_cancelled is not None
            and index % TAR_CANCEL_EVERY == 0
            and is_cancelled()
        ):
            raise InstallCancelled()
        if not raw_name or not line:
            raise InstallError(stage, "Archive refusée : entrée sans nom.")
        bounded(raw_name, "nom")
        try:
            name = _unescape_bsdtar(raw_name)
        except ValueError:
            raise refuse("nom illisible", raw_name)
        if len(name.encode("utf-8", "replace")) > TAR_MAX_NAME_BYTES:
            raise refuse("nom trop long", name[:40])
        if "\x00" in name or _has_control_chars(name):
            raise refuse("caractères de contrôle dans le nom", raw_name)
        if name.startswith("/"):
            raise refuse("chemin absolu", name)
        if ".." in name.split("/"):
            raise refuse("chemin dangereux", name)

        kind = line[0]
        if kind not in "-dlh":
            raise refuse("entrée spéciale (périphérique, tube) interdite", name)
        match = _LONG_LINE.match(line)
        if match is None:
            raise refuse("listing illisible pour", name)
        size_text, rest = match.group(5), match.group(6)
        if kind == "l":
            marker = " -> "
        elif kind == "h":
            marker = " link to "
        else:
            marker = None
        if marker is None:
            if rest != raw_name:
                raise refuse("listing incohérent pour", name)
            link_raw = None
        else:
            head = raw_name + marker
            if not rest.startswith(head):
                raise refuse("listing incohérent pour", name)
            link_raw = rest[len(head):]
            bounded(link_raw, "cible de lien")
        total += int(size_text)
        if total > max_bytes:
            raise InstallError(
                stage, "Archive refusée : taille décompressée excessive."
            )

        parts = _fold_parts(name)
        if len(parts) > TAR_MAX_DEPTH:
            raise refuse("chemin trop profond", name[:40])
        for prefix in _prefixes(parts[:-1]):
            if prefix in symlinks:
                raise refuse("écriture à travers un lien symbolique", name)
        if link_raw is not None:
            try:
                link = _unescape_bsdtar(link_raw)
            except ValueError:
                raise refuse("cible de lien illisible", name)
            if len(link.encode("utf-8", "replace")) > TAR_MAX_NAME_BYTES:
                raise refuse("cible de lien trop longue", name)
            if "\x00" in link or _has_control_chars(link):
                raise refuse("caractères de contrôle dans la cible du lien", name)
            if link.startswith("/"):
                raise refuse("lien vers un chemin absolu", name)
            if kind == "h":
                if ".." in link.split("/"):
                    raise refuse("lien physique vers l'extérieur", name)
                link_parts = _fold_parts(link)
                if len(link_parts) > TAR_MAX_DEPTH:
                    raise refuse("chemin trop profond", name[:40])
                for prefix in _prefixes(link_parts):
                    if prefix in symlinks:
                        raise refuse("lien physique à travers un lien", name)
            else:
                symlinks.add("/".join(parts))

    entries = len(name_lines)
    try:
        packed = archive.stat().st_size
    except OSError as exc:
        raise InstallError(stage, f"Lecture impossible : {exc}")
    if total > 10 * 2**20 and packed > 0 and total / packed > max_ratio:
        raise InstallError(
            stage,
            "Archive refusée : taux de compression suspect "
            f"({_human(total)} pour {_human(packed)}).",
        )
    if stats is not None:
        stats.update(entries=entries, bytes=total)
    log.info(
        "Archive tar %s validée : %d entrées, %s décompressés pour %s "
        "(%.1f s)",
        shlex.quote(archive.name), entries, _human(total), _human(packed),
        time.monotonic() - started,
    )
    return entries


def audit_tree(
    root: Path, stage: str = "extract", *, hardlinks: bool = True
) -> tuple[int, int]:
    """Contrôle d'une arborescence extraite : (entrées, octets).

    Refuse périphériques, tubes et sockets ; avec `hardlinks`, refuse un
    fichier dont des liens physiques existent hors de `root` (nombre de liens
    supérieur à celui vu dans l'arborescence). Les octets comptent une fois
    chaque inode. Un dossier illisible est un refus (rien ne doit échapper
    à l'audit).
    """
    def unreadable(exc: OSError) -> None:
        raise InstallError(
            stage, f"Contenu refusé : dossier illisible ({exc.filename})."
        )

    entries = size = 0
    seen: dict[tuple[int, int], list[int]] = {}
    for current, dirs, files in os.walk(
        root, followlinks=False, onerror=unreadable
    ):
        for name in dirs + files:
            path = os.path.join(current, name)
            entries += 1
            try:
                info = os.lstat(path)
            except OSError as exc:
                raise InstallError(
                    stage, f"Contenu refusé : {_printable(name)} illisible ({exc})."
                )
            mode = info.st_mode
            if stat.S_ISLNK(mode) or stat.S_ISDIR(mode):
                continue
            if not stat.S_ISREG(mode):
                raise InstallError(
                    stage,
                    "Contenu refusé : entrée spéciale "
                    f"(périphérique, tube) « {_printable(name)} ».",
                )
            key = (info.st_dev, info.st_ino)
            if key in seen:
                seen[key][1] += 1
                continue
            seen[key] = [info.st_nlink, 1]
            size += info.st_size
    if hardlinks:
        for nlink, count in seen.values():
            if nlink > count:
                raise InstallError(
                    stage,
                    "Contenu refusé : lien physique vers un fichier hors de "
                    "l'archive.",
                )
    return entries, size


# --------------------------------------------------------------------------
# Extraction
# --------------------------------------------------------------------------


def _existing_ancestor(path: Path) -> Path:
    path = Path(path).absolute()
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


class _ExtractBudget:
    """Budget CUMULÉ (tous niveaux imbriqués) et contrôle d'espace disque.

    Les limites par archive de `validate_zip` ne bornent pas une chaîne de
    zips imbriqués : chaque niveau consomme ici le même plafond global
    (MAX_ZIP_ENTRIES / MAX_ZIP_BYTES) avant tout `ditto`.
    """

    def __init__(
        self,
        *,
        disk_usage: Callable = shutil.disk_usage,
        max_entries: int | None = None,
        max_bytes: int | None = None,
    ):
        self.disk_usage = disk_usage
        self.max_entries = MAX_ZIP_ENTRIES if max_entries is None else max_entries
        self.max_bytes = MAX_ZIP_BYTES if max_bytes is None else max_bytes
        self.entries = 0
        self.bytes = 0
        self.charged: dict[str, tuple[int, int]] = {}  # arbre pkg développé

    def reserve(self, entries: int, size: int, dest: Path, stage: str) -> None:
        self.entries += entries
        self.bytes += size
        self._check_limits(stage)
        try:
            free = self.disk_usage(_existing_ancestor(dest)).free
        except OSError:
            return  # contrôle impossible : ditto signalera lui-même l'échec
        if free < size:
            raise InstallError(
                stage,
                "Espace disque insuffisant : "
                f"{_mega(size)} nécessaires, {_mega(free)} disponibles.",
            )

    def adjust(self, entries: int, actual: int, estimate: int, stage: str) -> None:
        """Remplace une estimation par la mesure réelle (après coup).

        Pas de contrôle d'espace disque : les octets sont déjà écrits.
        """
        self.entries += entries
        self.bytes += actual - estimate
        self._check_limits(stage)

    def charge_tree(self, root: Path, entries: int, size: int) -> None:
        """Note ce que coûte l'arborescence développée `root` (un .pkg)."""
        self.charged[os.fspath(root)] = (entries, size)

    def release_tree(self, root: Path) -> None:
        """Libère ce coût (idempotent) : l'arbre est copié ou supprimé.

        Sans cela, le bundle d'un .pkg serait compté deux fois (arbre
        développé puis copie) et un paquet de plus de la moitié du plafond
        serait refusé à tort.
        """
        entries, size = self.charged.pop(os.fspath(root), (0, 0))
        self.entries -= entries
        self.bytes -= size

    def _check_limits(self, stage: str) -> None:
        if self.entries > self.max_entries:
            raise InstallError(
                stage,
                "Archive suspecte : trop d'entrées au total "
                f"({self.entries}) sur l'ensemble des archives imbriquées.",
            )
        if self.bytes > self.max_bytes:
            raise InstallError(
                stage,
                "Archive refusée : taille décompressée cumulée excessive "
                "sur l'ensemble des archives imbriquées.",
            )


def _mega(value: float) -> str:
    return f"{value / 2**20:.0f} Mo"


def _tree_size(root: Path) -> tuple[int, int]:
    """(nombre d'entrées, octets) d'une arborescence, liens non suivis."""
    entries = size = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            entries += 1
            try:
                info = os.lstat(os.path.join(current, name))
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                size += info.st_size
    return entries, size


def extract_zip(
    zip_path: Path,
    dest_dir: Path,
    *,
    run: Callable = subprocess.run,
    stage: str = "extract",
    is_cancelled: Callable[[], bool] | None = None,
    budget: _ExtractBudget | None = None,
) -> Path:
    stats: dict = {}
    validate_zip(zip_path, stage=stage, stats=stats)
    dest_dir = Path(dest_dir).absolute()
    if budget is not None:
        budget.reserve(stats["entries"], stats["bytes"], dest_dir, stage)
    dest_dir.mkdir(parents=True, exist_ok=True)
    log.info(
        "Extraction zip : ditto -x -k %s (%d entrées, %s)",
        shlex.quote(Path(zip_path).name), stats["entries"],
        _human(stats["bytes"]),
    )
    started = time.monotonic()
    _run(
        run,
        [DITTO, "-x", "-k", str(Path(zip_path).absolute()), str(dest_dir)],
        stage=stage,
        timeout=DITTO_TIMEOUT,
        what="Extraction de l'archive",
        is_cancelled=is_cancelled,
    )
    audit_symlinks(dest_dir, stage)
    log.info(
        "Extraction zip terminée en %.1f s", time.monotonic() - started
    )
    return dest_dir


def _prepare_fresh_dir(dest: Path, stage: str) -> None:
    """Crée (0700) un dossier d'extraction neuf ; refuse de réutiliser du contenu."""
    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        raise InstallError(stage, "Dossier d'extraction invalide.")
    if dest.exists():
        try:
            if any(dest.iterdir()):
                raise InstallError(
                    stage, "Dossier d'extraction déjà utilisé : refus d'écraser."
                )
        except OSError as exc:
            raise InstallError(stage, f"Dossier d'extraction illisible : {exc}")
        return
    dest.mkdir(mode=0o700, parents=True)


def _purge_appledouble(root: Path) -> int:
    """Supprime les fichiers « ._* » (AppleDouble) d'une arborescence extraite.

    Liens non suivis ; un vrai dossier nommé « ._x » est conservé. Au mieux :
    un dossier illisible sera refusé par l'audit qui suit.
    """
    removed = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            if not name.startswith("._"):
                continue
            path = os.path.join(current, name)
            try:
                if stat.S_ISDIR(os.lstat(path).st_mode):
                    continue
                os.unlink(path)
                removed += 1
            except OSError:
                log.debug("Fichier « ._ » non supprimé", exc_info=True)
    return removed


def extract_tar(
    archive: Path,
    dest_dir: Path,
    *,
    run: Callable = subprocess.run,
    stage: str = "extract",
    is_cancelled: Callable[[], bool] | None = None,
    budget: _ExtractBudget | None = None,
) -> Path:
    """Extrait une archive tar (.tar/.gz/.bz2/.xz) dans un dossier neuf.

    validate_tar (listing seul) → budget → mkdir 0700 → bsdtar → audits.
    Options : `--no-same-owner --no-acls --no-fflags --no-mac-metadata -k`
    et `--options !mac-ext`, jamais -P/-p/-U (bsdtar garde alors ses
    protections : chemins absolus, « .. » et écriture à travers un lien
    refusés). `-k` interdit tout écrasement (entrées en double ignorées).

    Métadonnées Mac : sur macOS, bsdtar fusionne les entrées AppleDouble
    « ._x » de l'archive et les applique par copyfile, ce qui rétablit des
    ACL malgré `--no-acls` (dossier impossible à supprimer, droits d'écriture
    ouverts aux autres comptes une fois l'app installée) et masque leur
    taille au listing. `!mac-ext` désactive cette fusion : les « ._x » sont
    extraits comme de simples fichiers (déjà comptés par validate_tar) puis
    supprimés ici. Compromis : les attributs étendus de l'archive (dont la
    quarantaine) sont abandonnés ; vérifié sur de vraies apps signées, la
    signature (`codesign --verify --strict`) reste identique à celle de la
    source une fois les « ._x » retirés — leur présence, elle, l'invalide.
    Les ACL ne sont pas retirées après coup : `chmod -N` suit les liens
    symboliques et modifierait des fichiers hors de la zone ; comme aucune
    ACL n'est jamais appliquée, ce n'est pas nécessaire.
    """
    archive = Path(archive).absolute()
    stats: dict = {}
    validate_tar(
        archive, stats=stats, run=run, stage=stage, is_cancelled=is_cancelled
    )
    dest_dir = Path(dest_dir).absolute()
    if budget is not None:
        budget.reserve(stats["entries"], stats["bytes"], dest_dir, stage)
    _prepare_fresh_dir(dest_dir, stage)
    log.info(
        "Extraction tar : %s → %s (%d entrées, %s)",
        shlex.quote(archive.name), shlex.quote(dest_dir.name),
        stats["entries"], _human(stats["bytes"]),
    )
    started = time.monotonic()
    _run(
        run,
        [
            TAR, "-x", "--no-same-owner", "--no-acls", "--no-fflags",
            "--no-mac-metadata", *TAR_RAW_ENTRIES, "-k",
            "-f", str(archive), "-C", str(dest_dir),
        ],
        stage=stage,
        timeout=TAR_TIMEOUT,
        what="Extraction de l'archive tar",
        is_cancelled=is_cancelled,
    )
    removed = _purge_appledouble(dest_dir)
    if removed:
        log.info("Métadonnées Mac « ._ » ignorées : %d fichier(s)", removed)
    try:
        audit_symlinks(dest_dir, stage)
        entries, size = audit_tree(dest_dir, stage)
        if size > (budget.max_bytes if budget else MAX_ZIP_BYTES):
            raise InstallError(
                stage, "Archive refusée : taille décompressée excessive."
            )
    except InstallError as exc:
        log.warning("Extraction tar refusée à l'audit : %s", exc.message)
        try:
            _rmtree(dest_dir)
        except OSError:
            log.debug("Dossier refusé non supprimé", exc_info=True)
        raise
    log.info(
        "Extraction tar terminée : %d éléments, %s en %.1f s",
        entries, _human(size), time.monotonic() - started,
    )
    return dest_dir


# --------------------------------------------------------------------------
# Paquets .pkg : extraction sans exécuter aucun script
# --------------------------------------------------------------------------

PKG_NO_APP_MESSAGE = (
    "Ce paquet .pkg n'installe pas d'application (.app) : les outils en "
    "ligne de commande, pilotes et extensions système ne sont pas pris en "
    "charge automatiquement. Ouvre le paquet manuellement."
)
PKG_SCRIPTS_WARNING = (
    "Les scripts d'installation du paquet n'ont pas été exécutés "
    "(extraction sans privilèges)."
)
PKG_SIGNATURE_WARNING = "Signature du paquet absente ou non fiable."
_PKG_SCRIPT_NAMES = {"preinstall", "postinstall", "preflight", "postflight"}


def _pkg_size(pkg: Path) -> int:
    if pkg.is_dir():
        return _tree_size(pkg)[1]
    return pkg.stat().st_size


def _measure_tree(root: Path, max_entries: int) -> tuple[int, int]:
    """(entrées, octets) d'un arbre en cours d'écriture, arrêt au plafond.

    Liens non suivis, erreurs ignorées (l'arbre bouge pendant la mesure).
    """
    entries = size = 0
    pending = [os.fspath(root)]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as scan:
                for entry in scan:
                    entries += 1
                    if entries > max_entries:
                        return entries, size
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(entry.path)
                    elif stat.S_ISREG(info.st_mode):
                        size += info.st_size
        except OSError:
            continue
    return entries, size


class _ExpansionWatch:
    """Surveille la taille du dossier pendant `pkgutil --expand-full`.

    Le listing d'un paquet n'indique pas la taille décompressée du Payload ;
    la destination est donc mesurée en cours de route et pkgutil est arrêté
    dès qu'un plafond est franchi : octets, entrées, taux de compression
    (comme pour les archives tar/zip) ou espace disque sous la marge.
    """

    def __init__(
        self,
        expanded: Path,
        packed: int,
        *,
        max_bytes: int,
        max_entries: int,
        disk_usage: Callable,
        stage: str,
        interval: float | None = None,
    ):
        self.expanded = expanded
        self.packed = packed
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.disk_usage = disk_usage
        self.stage = stage
        self.interval = PKG_WATCH_INTERVAL if interval is None else interval
        self.last = 0.0

    def __call__(self) -> None:
        now = time.monotonic()
        if now - self.last < self.interval:
            return
        self.last = now
        entries, size = _measure_tree(self.expanded, self.max_entries)
        if entries > self.max_entries or size > self.max_bytes:
            raise InstallError(
                self.stage, "Paquet refusé : contenu décompressé excessif."
            )
        if (
            size > 10 * 2**20
            and self.packed > 0
            and size / self.packed > MAX_ZIP_RATIO
        ):
            raise InstallError(
                self.stage,
                "Paquet refusé : taux de compression suspect "
                f"({_human(size)} pour {_human(self.packed)}).",
            )
        try:
            free = self.disk_usage(_existing_ancestor(self.expanded)).free
        except OSError:
            return
        if free < PKG_DISK_MARGIN:
            raise InstallError(
                self.stage,
                "Espace disque insuffisant pendant la décompression du "
                f"paquet ({_mega(free)} disponibles).",
            )


def expand_pkg(
    pkg: Path,
    dest_parent: Path,
    *,
    run: Callable = subprocess.run,
    stage: str = "extract",
    is_cancelled: Callable[[], bool] | None = None,
    budget: _ExtractBudget | None = None,
) -> Path:
    """Développe un .pkg à plat avec `pkgutil --expand-full` (sans root).

    Rien n'est exécuté : ni `installer`, ni preinstall/postinstall. La
    destination `<dest_parent>/expanded` ne doit pas exister (exigence de
    pkgutil). Espace libre exigé : PKG_ESTIMATE_FACTOR × la taille du
    paquet (via le budget). Pendant l'expansion, la destination est mesurée
    (`_ExpansionWatch`) : pkgutil est arrêté et le dossier supprimé si les
    octets, les entrées, le taux de compression ou l'espace libre franchissent
    leur plafond. L'arborescence obtenue est ensuite mesurée une dernière
    fois (MAX_ZIP_BYTES / MAX_ZIP_ENTRIES).
    """
    pkg = Path(pkg).absolute()
    dest_parent = Path(dest_parent).absolute()
    expanded = dest_parent / "expanded"
    if expanded.exists() or expanded.is_symlink():
        raise InstallError(stage, "Dossier d'extraction du paquet déjà utilisé.")
    try:
        packed = _pkg_size(pkg)
    except OSError as exc:
        raise InstallError(stage, f"Lecture du paquet impossible : {exc}")
    estimate = PKG_ESTIMATE_FACTOR * packed
    if budget is not None:
        budget.reserve(0, estimate, dest_parent, stage)
    dest_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    log.info(
        "Extraction du paquet : pkgutil --expand-full %s (%s, espace "
        "réservé %s)", shlex.quote(pkg.name), _human(packed), _human(estimate),
    )
    if budget is not None:
        # plafonds restants : l'estimation réservée sera remplacée par la mesure
        max_bytes = budget.max_bytes - (budget.bytes - estimate)
        max_entries = budget.max_entries - budget.entries
        disk_usage = budget.disk_usage
    else:
        max_bytes, max_entries = MAX_ZIP_BYTES, MAX_ZIP_ENTRIES
        disk_usage = shutil.disk_usage
    watch = _ExpansionWatch(
        expanded, packed, max_bytes=max_bytes, max_entries=max_entries,
        disk_usage=disk_usage, stage=stage,
    )
    started = time.monotonic()
    try:
        _run(
            run,
            [PKGUTIL, "--expand-full", str(pkg), str(expanded)],
            stage=stage,
            timeout=PKGUTIL_TIMEOUT,
            what="Décompression du paquet .pkg",
            is_cancelled=is_cancelled,
            watch=watch,
        )
    except (InstallError, InstallCancelled):
        _discard_tree(expanded)
        raise
    entries, size = _tree_size(expanded)
    try:
        if budget is not None:
            budget.adjust(entries, size, estimate, stage)
            budget.charge_tree(expanded, entries, size)
        elif size > MAX_ZIP_BYTES or entries > MAX_ZIP_ENTRIES:
            raise InstallError(
                stage, "Paquet refusé : contenu décompressé excessif."
            )
        if size > 10 * 2**20 and packed > 0 and size / packed > MAX_ZIP_RATIO:
            raise InstallError(
                stage,
                "Paquet refusé : taux de compression suspect "
                f"({_human(size)} pour {_human(packed)}).",
            )
    except InstallError:
        log.warning(
            "Paquet %s refusé : %d éléments, %s", shlex.quote(pkg.name),
            entries, _human(size),
        )
        _discard_tree(expanded)
        if budget is not None:
            budget.release_tree(expanded)
        raise
    log.info(
        "Paquet développé : %d éléments, %s en %.1f s",
        entries, _human(size), time.monotonic() - started,
    )
    return expanded


def _discard_tree(path: Path) -> None:
    """Supprime un dossier (au mieux, sans suivre de lien)."""
    try:
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            _rmtree(path)
    except OSError:
        log.debug("Dossier temporaire non supprimé : %s", path, exc_info=True)


def _pkg_signature_warning(
    pkg: Path,
    *,
    run: Callable,
    stage: str,
    is_cancelled: Callable[[], bool] | None,
) -> str | None:
    """`pkgutil --check-signature` : information, jamais bloquant.

    Avertissement seulement si le paquet est non signé ou non fiable ; une
    vérification impossible n'est qu'un message d'information.
    """
    try:
        result = _run(
            run, [PKGUTIL, "--check-signature", str(pkg)],
            stage=stage, timeout=SHORT_TIMEOUT, check=False,
            what="Vérification de la signature du paquet",
            is_cancelled=is_cancelled,
        )
    except InstallError as exc:
        log.info("Signature du paquet non vérifiable : %s", exc.message)
        return None
    text = _text(result.stdout) or _text(getattr(result, "stderr", b""))
    status = next(
        (ln.strip() for ln in text.splitlines() if "Status:" in ln), ""
    )
    lowered = text.lower()
    untrusted = any(
        word in lowered
        for word in ("no signature", "not trusted", "untrusted", "expired",
                     "revoked")
    )
    if result.returncode != 0 or untrusted:
        log.info(
            "Signature du paquet %s : %s (code %s)", shlex.quote(pkg.name),
            _printable(status) or "non fiable", result.returncode,
        )
        return PKG_SIGNATURE_WARNING
    log.info(
        "Signature du paquet %s : %s", shlex.quote(pkg.name),
        _printable(status) or "aucune information",
    )
    return None


def _pkg_payload_roots(expanded: Path, max_depth: int = 4) -> list[Path]:
    """Dossiers `Payload` d'un paquet développé (composant ou distribution)."""
    roots: list[Path] = []

    def walk(directory: Path, depth: int) -> None:
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.is_symlink() or not entry.is_dir():
                continue
            if entry.name == "Payload":
                roots.append(entry)
            elif depth < max_depth:
                walk(entry, depth + 1)

    walk(Path(expanded), 1)
    return roots


def _pkg_has_scripts(root: Path, max_depth: int = 4) -> bool:
    """Le paquet embarque-t-il des scripts (dossier Scripts/ non vide…) ?"""
    found = False

    def walk(directory: Path, depth: int) -> None:
        nonlocal found
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            return
        for entry in entries:
            if found:
                return
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name == "Scripts":
                    try:
                        found = any(
                            not c.name.startswith(".") for c in entry.iterdir()
                        )
                    except OSError:
                        found = True  # illisible : prudence
                elif (
                    entry.name != "Payload"
                    and entry.suffix != ".app"
                    and depth < max_depth
                ):
                    walk(entry, depth + 1)
            elif entry.name in _PKG_SCRIPT_NAMES:
                found = True  # paquet en dossier : Resources/postinstall…

    walk(Path(root), 1)
    return found


def _detach_leftovers(
    mount_parent: Path, dev_entries: list[str], run: Callable
) -> None:
    """Démonte au mieux ce qu'un attach raté a pu laisser monté."""
    targets: list[Path] = []
    try:
        targets.extend(
            p for p in Path(mount_parent).iterdir() if os.path.ismount(p)
        )
    except OSError:
        pass
    if not targets:
        # Pas de point de montage : démonter le disque par son périphérique.
        targets.extend(Path(dev) for dev in dev_entries[:1])
    for target in targets:
        detach_dmg(target, run=run)


def attach_dmg(
    dmg: Path,
    mount_parent: Path,
    *,
    run: Callable = subprocess.run,
    stage: str = "extract",
    is_cancelled: Callable[[], bool] | None = None,
) -> list[Path]:
    """Monte une image en lecture seule et retourne ses points de montage."""
    mount_parent = Path(mount_parent).absolute()
    mount_parent.mkdir(parents=True, exist_ok=True)
    try:
        result = _run(
            run,
            [
                HDIUTIL, "attach", "-nobrowse", "-readonly", "-noautoopen",
                "-plist", "-mountrandom", str(mount_parent),
                str(Path(dmg).absolute()),
            ],
            stage=stage,
            timeout=HDIUTIL_TIMEOUT,
            input=b"Y\n",
            what="Montage de l'image disque",
            is_cancelled=is_cancelled,
        )
    except (InstallError, InstallCancelled):
        # Délai dépassé, annulation ou échec : le montage a pu aboutir.
        _detach_leftovers(mount_parent, [], run)
        raise
    output = result.stdout if isinstance(result.stdout, bytes) else (
        (result.stdout or "").encode()
    )
    start = output.find(b"<?xml")
    mounts: list[Path] = []
    devices: list[str] = []
    try:
        data = plistlib.loads(output[start:] if start >= 0 else output)
        for entity in data.get("system-entities", []):
            point = entity.get("mount-point")
            if point:
                mounts.append(Path(point))
            device = entity.get("dev-entry")
            if isinstance(device, str) and device.startswith("/dev/"):
                devices.append(device)
    except Exception:  # noqa: BLE001 - sortie hdiutil inattendue
        logging.warning("Sortie hdiutil illisible")
    if not mounts:
        _detach_leftovers(mount_parent, devices, run)
        raise InstallError(
            stage, "Image disque montée sans point de montage exploitable."
        )
    log.info(
        "Image disque %s montée en lecture seule (%d volume(s))",
        shlex.quote(Path(dmg).name), len(mounts),
    )
    return mounts


def detach_dmg(mount_point: Path, *, run: Callable = subprocess.run) -> bool:
    """Démonte ; repli -force. Ne lève jamais. Retourne True si démonté."""
    for extra in ([], ["-force"]):
        try:
            result = run(
                [HDIUTIL, "detach", *extra, str(Path(mount_point).absolute())],
                capture_output=True,
                timeout=SHORT_TIMEOUT,
            )
            if result.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError) as exc:
            logging.warning("Démontage de %s : %s", mount_point, exc)
    logging.error("Impossible de démonter %s", mount_point)
    return False


def copy_app(
    src: Path,
    dest_dir: Path,
    *,
    run: Callable = subprocess.run,
    stage: str = "extract",
    is_cancelled: Callable[[], bool] | None = None,
    budget: _ExtractBudget | None = None,
) -> Path:
    """Copie un bundle avec ditto dans dest_dir et audite ses liens."""
    dest_dir = Path(dest_dir).absolute()
    if budget is not None:
        entries, size = _tree_size(src)
        budget.reserve(entries, size, dest_dir, stage)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / Path(src).name
    if target.exists() or target.is_symlink():
        raise InstallError(stage, f"{target.name} existe déjà dans la zone de travail.")
    log.info(
        "Copie de l'application : ditto %s → %s",
        shlex.quote(Path(src).name), shlex.quote(dest_dir.name),
    )
    started = time.monotonic()
    _run(
        run,
        [DITTO, str(Path(src).absolute()), str(target)],
        stage=stage,
        timeout=DITTO_TIMEOUT,
        what="Copie de l'application",
        is_cancelled=is_cancelled,
    )
    audit_symlinks(target, stage)
    log.info(
        "Application copiée en %.1f s (%s)", time.monotonic() - started,
        shlex.quote(target.name),
    )
    return target


# --------------------------------------------------------------------------
# Sélection du bundle
# --------------------------------------------------------------------------


NO_APP_MESSAGE = "Aucune application .app trouvée dans le téléchargement."


def _find_apps(root: Path, max_depth: int) -> list[Path]:
    found: list[Path] = []

    def walk(directory: Path, depth: int) -> None:
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith(".") or entry.name == "__MACOSX":
                continue
            if entry.is_symlink() or not entry.is_dir():
                continue
            if entry.suffix == ".app":
                found.append(entry)
            elif depth < max_depth:
                walk(entry, depth + 1)

    walk(Path(root), 1)
    return found


def find_app_bundle(
    root: Path,
    row: dict,
    *,
    max_depth: int = MAX_SEARCH_DEPTH,
    stage: str = "extract",
) -> Path:
    """Choisit un unique .app (nom puis CFBundleIdentifier) sous `root`."""
    return _choose_app(_find_apps(root, max_depth), row, stage)


def _choose_app(candidates: list[Path], row: dict, stage: str) -> Path:
    """Sélection d'un .app parmi des candidats (identifiant puis nom)."""
    if not candidates:
        raise InstallError(stage, NO_APP_MESSAGE)

    wanted_id = row.get("bundle_id")
    pool = candidates
    if isinstance(wanted_id, str) and wanted_id:
        matching = [c for c in candidates if bundle_id(c) == wanted_id]
        if not matching:
            raise InstallError(
                stage,
                "L'application téléchargée ne correspond pas à celle "
                f"installée (identifiant attendu : {wanted_id}).",
            )
        pool = matching

    if len(pool) > 1:
        names = {
            product_key(str(row.get(field)))
            for field in ("name", "display_name")
            if row.get(field)
        }
        names.discard("")
        by_name = [c for c in pool if product_key(c.stem) in names]
        if len(by_name) != 1:
            raise InstallError(
                stage,
                "Plusieurs applications dans le téléchargement : "
                + ", ".join(c.name for c in pool[:5])
                + ". Sélection automatique refusée.",
            )
        pool = by_name

    return pool[0]


def _list_payloads(content_dir: Path) -> dict[str, list[Path]]:
    payloads: dict[str, list[Path]] = {
        "app": [], "dmg": [], "zip": [], "pkg": [], "tar": [],
    }

    def walk(directory: Path, depth: int) -> None:
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if entry.is_symlink():
                continue
            suffix = entry.suffix.lower()
            if entry.is_dir():
                if suffix == ".app":
                    payloads["app"].append(entry)
                elif suffix in PKG_SUFFIXES:
                    payloads["pkg"].append(entry)  # paquet en dossier
                elif depth < MAX_SEARCH_DEPTH:
                    walk(entry, depth + 1)
            elif suffix == ".dmg":
                payloads["dmg"].append(entry)
            elif suffix in PKG_SUFFIXES:
                payloads["pkg"].append(entry)
            elif suffix == ".zip":
                payloads["zip"].append(entry)
            elif _is_tar_name(entry.name) or (
                entry.name.lower().endswith(UNSUPPORTED_SUFFIXES)
            ):
                payloads["tar"].append(entry)  # .zst/.lz4 : refus explicite

    walk(Path(content_dir), 1)
    return payloads


def _pick(paths: list[Path], row: dict, label: str, stage: str) -> Path:
    if len(paths) == 1:
        return paths[0]
    names = {
        product_key(str(row.get(field)))
        for field in ("name", "display_name")
        if row.get(field)
    }
    names.discard("")
    best = [
        p for p in paths
        if any(n in product_key(_archive_stem(p)) for n in names)
    ]
    if len(best) == 1:
        return best[0]
    raise InstallError(
        stage,
        f"Plusieurs {label} dans le téléchargement : sélection "
        "automatique refusée.",
    )


def _notify(on_progress: Callable | None, key: str, fraction: float) -> None:
    """Appelle on_progress sans jamais laisser son échec casser l'extraction."""
    if on_progress is None:
        return
    try:
        on_progress(key, fraction)
    except Exception:  # noqa: BLE001 - simple affichage
        logging.debug("on_progress a échoué", exc_info=True)


@dataclass
class _ExtractContext:
    row: dict
    top: Path  # stage_dir/"zip", "tar", "dmg" ou "pkg"
    mnt_dir: Path
    run: Callable
    stage: str
    is_cancelled: Callable[[], bool] | None
    on_progress: Callable | None
    reextracted: bool = False
    budget: _ExtractBudget | None = None
    warnings: list[str] | None = None


def _warn(ctx: _ExtractContext, message: str) -> None:
    """Avertissement utilisateur (liste `warnings` facultative) + journal."""
    log.warning("%s", message)
    if ctx.warnings is not None and message not in ctx.warnings:
        ctx.warnings.append(message)


def _select_app(
    roots: list[Path],
    ctx: _ExtractContext,
    depth: int = MAX_SEARCH_DEPTH,
) -> tuple[Path | None, bool, InstallError | None]:
    """(app choisi, au moins un .app présent, dernière erreur de sélection)."""
    app = None
    last: InstallError | None = None
    present = False
    for root in roots:
        if not _find_apps(root, depth):
            continue
        present = True
        try:
            app = find_app_bundle(root, ctx.row, max_depth=depth, stage=ctx.stage)
            break
        except InstallError as exc:
            last = exc
    return app, present, last


# Priorité des archives imbriquées : dmg > pkg > zip > tar.
_NESTED_KINDS = (
    ("dmg", "images disque"),
    ("pkg", "paquets"),
    ("zip", "archives"),
    ("tar", "archives"),
)


def _descend(
    roots: list[Path],
    ctx: _ExtractContext,
    level: int,
    last: InstallError | None,
    empty: str = NO_APP_MESSAGE,
) -> Path:
    """Aucun .app dans `roots` : extrait l'archive imbriquée (dmg/pkg/zip/tar)."""
    found: dict[str, list[Path]] = {key: [] for key, _ in _NESTED_KINDS}
    for root in roots:
        payloads = _list_payloads(root)
        for key in found:
            found[key].extend(payloads[key])
    chosen = next(((k, label) for k, label in _NESTED_KINDS if found[k]), None)
    if chosen is None:
        raise last or InstallError(ctx.stage, empty)
    kind, label = chosen
    if level >= MAX_NESTED:
        raise InstallError(
            ctx.stage,
            "Archives imbriquées trop profondes : "
            f"maximum {MAX_NESTED} niveaux de re-décompressage.",
        )
    if ctx.is_cancelled is not None and ctx.is_cancelled():
        raise InstallCancelled()
    archive = _pick(found[kind], ctx.row, label, ctx.stage)
    real = _unwrap_kind(archive, ctx.stage)
    log.info(
        "Archive imbriquée (niveau %d) : %s détectée comme %s",
        level + 1, shlex.quote(archive.name), real,
    )
    ctx.reextracted = True
    _notify(ctx.on_progress, "reextract", level / MAX_NESTED)
    return _unwrap(real, archive, ctx, level + 1)


def _unwrap_kind(archive: Path, stage: str) -> str:
    """Type réel (par octets magiques) d'une archive à extraire."""
    kind = detect_kind(archive, stage)
    if kind not in ("zip", "tar", "dmg", "pkg"):
        raise InstallError(
            stage,
            f"Format de téléchargement non reconnu : {_printable(archive.name)}",
        )
    return kind


def _discard_level(extracted: Path, top: Path) -> None:
    """Supprime un niveau zip intermédiaire (au mieux, sans suivre de lien).

    Le niveau 0 partage `top` avec les dossiers « nestedN » : seuls ses
    autres éléments sont supprimés. Jamais appelé pour un montage dmg.
    """
    try:
        if Path(extracted) == Path(top):
            children = [c for c in Path(top).iterdir()
                        if not c.name.startswith("nested")]
        else:
            children = [Path(extracted)]
        for child in children:
            if child.is_symlink() or not child.is_dir():
                child.unlink()
            else:
                _rmtree(child)
    except OSError:
        logging.debug("Niveau intermédiaire non supprimé", exc_info=True)


def _unwrap_pkg(
    archive: Path, dest: Path, ctx: _ExtractContext, level: int
) -> Path:
    """Extrait un .pkg (sans rien exécuter) du niveau `level` et retourne le .app."""
    expanded: Path | None = None
    if archive.is_dir():  # paquet en dossier (ancien format) : lecture directe
        roots = [archive]
        log.info("Paquet en dossier %s : recherche directe d'un .app",
                 shlex.quote(archive.name))
    else:
        signature = _pkg_signature_warning(
            archive, run=ctx.run, stage=ctx.stage, is_cancelled=ctx.is_cancelled
        )
        if signature:
            _warn(ctx, signature)
        expanded = expand_pkg(
            archive, dest, run=ctx.run, stage=ctx.stage,
            is_cancelled=ctx.is_cancelled, budget=ctx.budget,
        )
        roots = _pkg_payload_roots(expanded)
    try:
        return _pkg_select_and_stage(archive, expanded, roots, dest, ctx, level)
    finally:
        if expanded is not None:  # libère le contenu développé, succès ou non
            _discard_tree(expanded)
            if ctx.budget is not None:
                ctx.budget.release_tree(expanded)


def _pkg_select_and_stage(
    archive: Path,
    expanded: Path | None,
    roots: list[Path],
    dest: Path,
    ctx: _ExtractContext,
    level: int,
) -> Path:
    if level == 0:
        _notify(ctx.on_progress, "extract", 1.0)
    if _pkg_has_scripts(expanded or archive):
        _warn(ctx, PKG_SCRIPTS_WARNING)

    candidates = [c for root in roots for c in _find_apps(root, PKG_SEARCH_DEPTH)]
    log.info(
        "Paquet : %d dossier(s) Payload, %d application(s) : %s",
        len(roots), len(candidates),
        ", ".join(shlex.quote(c.name) for c in candidates[:5]) or "aucune",
    )
    if candidates:
        app = _choose_app(candidates, ctx.row, ctx.stage)
        if len(candidates) > 1:
            _warn(
                ctx,
                f"Plusieurs applications dans le paquet : « {app.name} » "
                "a été retenue.",
            )
        # Liens audités par rapport au bundle lui-même ; pas de périphérique.
        audit_symlinks(app, ctx.stage)
        audit_tree(app, ctx.stage, hardlinks=False)
        log.info("Bundle retenu : %s (identifiant %s)", shlex.quote(app.name),
                 bundle_id(app) or "inconnu")
        if expanded is not None and ctx.budget is not None:
            # seule la copie compte désormais (l'arbre développé est temporaire)
            ctx.budget.release_tree(expanded)
        return copy_app(
            app, dest, run=ctx.run, stage=ctx.stage,
            is_cancelled=ctx.is_cancelled, budget=ctx.budget,
        )
    try:
        return _descend(roots, ctx, level, None, PKG_NO_APP_MESSAGE)
    except InstallError as exc:
        if exc.message == NO_APP_MESSAGE:  # archive imbriquée sans .app
            raise InstallError(ctx.stage, PKG_NO_APP_MESSAGE) from exc
        raise


def _unwrap(kind: str, archive: Path, ctx: _ExtractContext, level: int) -> Path:
    """Extrait `archive` (zip, tar, dmg ou pkg) du niveau `level` → le .app."""
    dest = ctx.top if level == 0 else ctx.top / f"nested{level}"
    log.info(
        "Niveau %d : %s (%s)", level, shlex.quote(Path(archive).name), kind
    )
    if kind == "pkg":
        return _unwrap_pkg(Path(archive), dest, ctx, level)
    if kind in ("zip", "tar"):
        extract = extract_zip if kind == "zip" else extract_tar
        extracted = extract(
            archive, dest, run=ctx.run, stage=ctx.stage,
            is_cancelled=ctx.is_cancelled, budget=ctx.budget,
        )
        if level == 0:
            _notify(ctx.on_progress, "extract", 1.0)
        app, present, last = _select_app([extracted], ctx)
        if app is not None:
            # Les liens sont audités par rapport au bundle lui-même : une
            # fois installé, il ne doit rien référencer hors de lui.
            audit_symlinks(app, ctx.stage)
            log.info("Bundle retenu : %s (identifiant %s)",
                     shlex.quote(app.name), bundle_id(app) or "inconnu")
            return app
        if present:
            raise last or InstallError(ctx.stage, NO_APP_MESSAGE)
        app = _descend([extracted], ctx, level, last)
        # Le .app du niveau suivant est extrait : ce niveau intermédiaire
        # n'est plus utile (libère l'espace disque).
        _discard_level(extracted, ctx.top)
        return app

    mounts = attach_dmg(
        archive, ctx.mnt_dir, run=ctx.run, stage=ctx.stage,
        is_cancelled=ctx.is_cancelled,
    )
    try:  # l'image reste montée jusqu'à la fin de la copie
        app, present, last = _select_app(mounts, ctx)
        if app is not None:
            log.info("Bundle retenu : %s (identifiant %s)",
                     shlex.quote(app.name), bundle_id(app) or "inconnu")
            staged = copy_app(
                app, dest, run=ctx.run, stage=ctx.stage,
                is_cancelled=ctx.is_cancelled, budget=ctx.budget,
            )
            if level == 0:
                _notify(ctx.on_progress, "extract", 1.0)
            return staged
        if present:
            raise last or InstallError(ctx.stage, NO_APP_MESSAGE)
        if level == 0:
            _notify(ctx.on_progress, "extract", 1.0)
        return _descend(mounts, ctx, level, last)
    finally:
        for mount in mounts:
            detach_dmg(mount, run=ctx.run)


def extract_payload(
    content_dir: Path,
    row: dict,
    stage_dir: Path,
    mnt_dir: Path,
    *,
    run: Callable = subprocess.run,
    stage: str = "extract",
    is_cancelled: Callable[[], bool] | None = None,
    on_progress: Callable[[str, float], None] | None = None,
    disk_usage: Callable = shutil.disk_usage,
    warnings: list[str] | None = None,
) -> Path:
    """Produit un .app prêt à installer dans `stage_dir` (app, dmg, pkg, zip, tar).

    Priorité : app > dmg > pkg > zip > tar. Une archive sans .app mais
    contenant une autre archive est re-décompressée, sur au plus MAX_NESTED
    niveaux. `on_progress(clé, fraction)` reçoit « extract » (première
    extraction) puis « reextract » quand une archive imbriquée est détectée.
    Le budget (entrées, octets) est cumulé sur tous les niveaux et l'espace
    disque libre est contrôlé avant chaque extraction (`disk_usage`,
    injectable). Un .pkg est développé par `pkgutil --expand-full` sans
    droits ni script ; `warnings`, si fourni, reçoit les avertissements
    français (scripts non exécutés, signature, plusieurs applications).
    """
    payloads = _list_payloads(content_dir)
    stage_dir = Path(stage_dir).absolute()
    budget = _ExtractBudget(disk_usage=disk_usage)
    _notify(on_progress, "extract", 0.0)
    log.info(
        "Contenu du téléchargement : %s",
        ", ".join(f"{len(v)} {k}" for k, v in payloads.items() if v) or "vide",
    )

    if payloads["app"]:
        source = _pick(payloads["app"], row, "applications", stage)
        found = source
        wanted = row.get("bundle_id")
        if wanted and bundle_id(found) != wanted:
            raise InstallError(
                stage,
                "L'application téléchargée ne correspond pas à celle "
                f"installée (identifiant attendu : {wanted}).",
            )
        staged = copy_app(
            found, stage_dir / "app", run=run, stage=stage,
            is_cancelled=is_cancelled, budget=budget,
        )
        _notify(on_progress, "extract", 1.0)
        return staged

    for kind, label in _NESTED_KINDS:
        if payloads[kind]:
            archive = _pick(payloads[kind], row, label, stage)
            real = _unwrap_kind(archive, stage)
            ctx = _ExtractContext(
                row=row, top=stage_dir / real, mnt_dir=Path(mnt_dir),
                run=run, stage=stage, is_cancelled=is_cancelled,
                on_progress=on_progress, budget=budget, warnings=warnings,
            )
            app = _unwrap(real, archive, ctx, 0)
            if ctx.reextracted:
                _notify(on_progress, "reextract", 1.0)
            return app

    raise InstallError(
        stage, "Aucune application ni archive dans le téléchargement."
    )


# --------------------------------------------------------------------------
# Installation
# --------------------------------------------------------------------------


def _has_control_chars(text: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in text)


def resolve_target(
    staged_app: Path,
    row: dict,
    applications_dir: Path = Path("/Applications"),
) -> Path:
    """Garde le chemin installé si le bundle id est identique.

    Sinon, repli sur `applications_dir/<nom>.app` : une app déjà présente à
    cet endroit n'est remplacée que si son identité est vérifiée identique.
    """
    staged_app = Path(staged_app)
    if _has_control_chars(staged_app.name):
        raise InstallError(
            "install",
            "Nom d'application refusé : il contient des caractères de "
            "contrôle.",
        )
    raw = row.get("path")
    if isinstance(raw, str) and raw:
        installed = Path(raw)
        if (
            installed.is_absolute()
            and installed.suffix == ".app"
            and installed.is_dir()
        ):
            staged_id = bundle_id(staged_app)
            known = row.get("bundle_id") or bundle_id(installed)
            if staged_id and known and staged_id == known:
                if _has_control_chars(str(installed)):
                    raise InstallError(
                        "install",
                        "Chemin d'installation refusé : il contient des "
                        "caractères de contrôle.",
                    )
                return installed
    fallback = Path(applications_dir) / staged_app.name
    if fallback.exists() or fallback.is_symlink():
        staged_id = bundle_id(staged_app)
        if not staged_id or bundle_id(fallback) != staged_id:
            raise InstallError(
                "install",
                "Impossible de vérifier l'identité de l'application : "
                "remplacement refusé pour éviter d'écraser une autre app.",
            )
    return fallback


def is_app_running(app_path: Path, *, run: Callable = subprocess.run) -> bool:
    """Détecte un processus lancé depuis le bundle (pgrep, liste d'args)."""
    pattern = "^" + re.escape(str(Path(app_path).absolute())) + "/Contents/"
    try:
        result = run(
            [PGREP, "-f", pattern], capture_output=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def replace_app(
    staged_app: Path,
    target: Path,
    *,
    run: Callable = subprocess.run,
    running: Callable[[Path], bool] | None = None,
    rename: Callable = os.rename,
    critical: Callable[[bool], None] | None = None,
    stage: str = "install",
) -> list[str]:
    """Remplace `target` par `staged_app` avec restauration en cas d'échec.

    Retourne des avertissements. Jamais de sudo : PermissionError devient une
    InstallError explicite. `critical(True/False)` encadre l'échange.
    """
    staged_app = Path(staged_app).absolute()
    target = Path(target).absolute()
    parent = target.parent
    warnings: list[str] = []
    token = uuid.uuid4().hex[:8]
    new_path = parent / f".{target.name}.mtu-new-{token}"
    old_path = parent / f".{target.name}.mtu-old-{token}"

    denied = InstallError(
        stage,
        f"Droits insuffisants pour modifier {parent}. Autorise l'accès de "
        "l'application au dossier ou lance-la avec un compte administrateur.",
    )
    if not os.access(parent, os.W_OK):
        raise denied

    exists = target.exists() or target.is_symlink()
    if exists:
        check = running or (lambda p: is_app_running(p, run=run))
        try:
            if check(target):
                warnings.append(
                    f"{target.name} est ouverte : redémarre-la pour "
                    "utiliser la nouvelle version."
                )
        except Exception:  # noqa: BLE001 - simple avertissement
            logging.debug("Détection d'exécution impossible", exc_info=True)

    try:
        _run(
            run,
            [DITTO, str(staged_app), str(new_path)],
            stage=stage,
            timeout=DITTO_TIMEOUT,
            what="Copie vers le dossier d'installation",
        )
    except BaseException:
        if new_path.exists():
            shutil.rmtree(new_path, ignore_errors=True)
        raise

    swapped_old = False
    try:
        if critical:
            critical(True)
        try:
            if exists:
                rename(target, old_path)
                swapped_old = True
            rename(new_path, target)
        except BaseException as swap_exc:
            restore_failed = False
            if swapped_old and not target.exists():
                try:
                    rename(old_path, target)
                    swapped_old = False
                except OSError:
                    restore_failed = True
                    logging.exception(
                        "Restauration impossible : sauvegarde conservée "
                        "dans %s", old_path
                    )
            shutil.rmtree(new_path, ignore_errors=True)
            if restore_failed:
                reason = getattr(swap_exc, "strerror", None) or swap_exc
                raise InstallError(
                    stage,
                    f"Remplacement impossible ({reason}) et restauration "
                    "échouée : l'ancienne version est conservée dans "
                    f"{old_path}. Renomme-la pour la récupérer.",
                ) from swap_exc
            raise
    except PermissionError:
        raise denied
    except OSError as exc:
        raise InstallError(
            stage, f"Remplacement impossible : {exc.strerror or exc}"
        )
    finally:
        if critical:
            critical(False)

    if swapped_old:
        try:
            _rmtree(old_path)
        except Exception as exc:  # noqa: BLE001 - l'échange a déjà réussi
            # Quelle que soit l'erreur, l'installation reste un succès.
            logging.warning("Sauvegarde conservée : %s (%s)", old_path, exc)
            warnings.append(
                f"L'ancienne version n'a pas pu être supprimée (sauvegarde "
                f"conservée : {old_path}) : supprime-la à la main."
            )
    return warnings


def _make_user_writable(path: str) -> bool:
    """chmod -RP u+w d'un bundle appartenant à l'utilisateur (sans lien suivi).

    Équivalent Python de `chmod -RP u+w` : seuls les éléments possédés par
    l'utilisateur sont modifiés, les liens symboliques ne sont jamais
    suivis (ni chmod à travers un lien). Retourne vrai si au moins un mode a
    changé (donc si une nouvelle tentative a un sens).
    """
    uid = os.getuid()
    changed = False

    def fix(target: str, extra: int) -> None:
        nonlocal changed
        try:
            info = os.lstat(target)
            if stat.S_ISLNK(info.st_mode) or info.st_uid != uid:
                return
            mode = stat.S_IMODE(info.st_mode)
            if mode & extra == extra:
                return
            os.chmod(target, mode | extra)
            changed = True
        except OSError:
            logging.debug("chmod u+w impossible : %s", target, exc_info=True)

    fix(path, stat.S_IRWXU)
    for current, dirs, files in os.walk(path, followlinks=False):
        for name in dirs:
            fix(os.path.join(current, name), stat.S_IRWXU)
        for name in files:
            fix(os.path.join(current, name), stat.S_IWUSR | stat.S_IRUSR)
    return changed


def _quarantine_pass(path: str, run: Callable) -> tuple[list[str], bool, str]:
    """Une passe de retrait (filtre `find -xattrname`, sans droits)."""
    warnings: list[str] = []
    failed = False
    detail = ""
    try:
        result = run(
            _quarantine_admin_command(path),
            capture_output=True,
            timeout=300,
        )
        if result.returncode != 0:
            failed = True
            detail = _text(getattr(result, "stderr", b""))[:200]
            warnings.append(
                "Quarantaine non retirée (code "
                f"{result.returncode}){' : ' + detail if detail else ''}."
            )
    except (OSError, subprocess.SubprocessError) as exc:
        failed = True
        detail = str(exc)
        warnings.append(f"Quarantaine non retirée : {exc}")
    return warnings, failed, detail


def _strip_quarantine(
    app_path: Path, run: Callable, *, verify: bool = True
) -> tuple[list[str], bool, str]:
    """Retire com.apple.quarantine, puis (option) vérifie la signature.

    Même filtre que le lot administrateur : `find -xattrname … -exec xattr
    -s -d …`, donc un fichier sans l'attribut ne peut pas faire échouer la
    commande. Sur EACCES dans un bundle possédé par l'utilisateur (fichier
    0444, dossier 0555), un `chmod -RP u+w` sans suivi de lien est tenté puis
    la commande est rejouée une fois : aucune invite administrateur pour un
    bundle qui appartient à l'utilisateur.

    Retourne (avertissements, échec de xattr, détail stderr de xattr).
    """
    path = str(Path(app_path).absolute())
    warnings, failed, detail = _quarantine_pass(path, run)
    if (
        failed
        and _classify_tool_error(detail) == "eacces"
        and _owned_by_current_user(path)
        and _make_user_writable(path)
    ):
        logging.info("Quarantaine de %s : droits u+w rétablis, nouvel essai", path)
        warnings, failed, detail = _quarantine_pass(path, run)

    if verify:
        try:
            check = run(
                [CODESIGN, "--verify", "--strict", path],
                capture_output=True,
                timeout=120,
            )
            logging.info(
                "codesign --verify %s : code %s %s",
                path,
                check.returncode,
                _text(getattr(check, "stderr", b""))[:200],
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logging.info("codesign --verify indisponible : %s", exc)

    for warning in warnings:
        logging.warning("%s : %s", path, warning)
    return warnings, failed, detail


def remove_quarantine(
    app_path: Path, *, run: Callable = subprocess.run
) -> list[str]:
    """Retire com.apple.quarantine ; non fatal. Retourne les avertissements."""
    return _strip_quarantine(app_path, run)[0]


# --------------------------------------------------------------------------
# Réparation (quarantaine + signature ad-hoc, sur le modèle de RepairKit)
# --------------------------------------------------------------------------

QUARANTINE_ATTR = "com.apple.quarantine"
CODESIGN_PRESERVE = "--preserve-metadata=entitlements,requirements,flags,runtime"
UNSEALED_MARKER = "unsealed contents present in the bundle root"
ADMIN_TIMEOUT = 600
REPAIR_TIMEOUT = 300
VERIFY_TIMEOUT = 120
ADMIN_CANCELLED_WARNING = (
    "Droits administrateur refusés : l'application a été installée mais "
    "n'a pas pu être réparée."
)
APP_MANAGEMENT_WARNING = (
    "macOS bloque la modification de cette app (protection « Gestion des "
    "apps »). Autorise MacTorrentUpdater dans Réglages Système › "
    "Confidentialité et sécurité › Gestion des apps, puis réessaie."
)
PARTIAL_PREFIX = "La quarantaine a été retirée, mais la suite a échoué : "


class _RepairFailure(Exception):
    """Échec typé d'une sous-étape ; `kind` pilote l'élévation."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind  # eacces | eperm | erofs | unsealed | tool
        self.message = message


def _classify_tool_error(text: str) -> str | None:
    lowered = text.lower()
    if "read-only file system" in lowered:
        return "erofs"
    if "operation not permitted" in lowered:
        return "eperm"
    if "permission denied" in lowered:
        return "eacces"
    return None


def _summarize(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:200]
    return "erreur inconnue"


def _repair_target(app_path) -> str | None:
    """Chemin absolu d'un .app réel, ou None (même contrôle que resolve_target)."""
    try:
        path = Path(app_path)
    except TypeError:
        return None
    text = str(path)
    if (
        not path.is_absolute()
        or path.suffix != ".app"
        or _has_control_chars(text)
        or path.is_symlink()
        or not path.is_dir()
    ):
        return None
    return text


def _owned_by_current_user(path: str) -> bool:
    try:
        return os.lstat(path).st_uid == os.getuid()
    except OSError:
        return False


def _is_writable(path: str) -> bool:
    if not os.access(path, os.W_OK):
        return False
    contents = os.path.join(path, "Contents")
    return not os.path.isdir(contents) or os.access(contents, os.W_OK)


def _exec(
    run: Callable,
    cmd: list[str],
    timeout: float,
    what: str,
    is_cancelled: Callable[[], bool] | None,
):
    """Commande de réparation : code de retour libre, erreurs système typées."""
    try:
        return _run(
            run, cmd, stage="quarantine", timeout=timeout, check=False,
            what=what, is_cancelled=is_cancelled,
        )
    except InstallError as exc:
        raise _RepairFailure("tool", exc.message)


def _signature_status(
    path: str, run: Callable, is_cancelled, *, validate_resources: bool
) -> tuple[str, str]:
    """(« valid » | « invalid » | « unknown », stderr).

    Équivalent de SignatureChecker.check(deep: false) : `codesign --verify
    --strict`, sans --deep ; `--ignore-resources` quand les ressources ne
    sont pas validées (diagnostic par défaut de RepairKit).
    """
    cmd = [CODESIGN, "--verify", "--strict"]
    if not validate_resources:
        cmd.append("--ignore-resources")
    cmd.append(path)
    try:
        result = _exec(
            run, cmd, VERIFY_TIMEOUT, "Vérification de la signature",
            is_cancelled,
        )
    except _RepairFailure as exc:
        logging.info("codesign --verify indisponible : %s", exc.message)
        return "unknown", exc.message
    stderr = _text(getattr(result, "stderr", b""))
    return ("valid" if result.returncode == 0 else "invalid"), stderr


def _has_quarantine(path: str, run: Callable, is_cancelled) -> bool | None:
    """Vrai si un élément de l'arborescence porte encore la quarantaine."""
    try:
        result = _exec(
            run, [FIND, path, "-xattrname", QUARANTINE_ATTR, "-print"],
            REPAIR_TIMEOUT, "Contrôle de la quarantaine", is_cancelled,
        )
    except _RepairFailure:
        return None
    if result.returncode != 0:
        return None
    return bool(_text(getattr(result, "stdout", b"")))


def _quarantine_admin_command(path: str) -> list[str]:
    return [
        FIND, path, "-xattrname", QUARANTINE_ATTR,
        "-exec", XATTR, "-s", "-d", QUARANTINE_ATTR, "{}", "+",
    ]


STAT = "/usr/bin/stat"
CHOWN = "/usr/bin/chown"
RESIGN_MARKER = "mtu-resigned-without-metadata"
RESIGN_WARNING = "Signature refaite sans entitlements d'origine."


def _admin_batch_command(
    path: str, *, quarantine: bool, sign: bool,
    uid: int | None = None, gid: int | None = None,
) -> list[str]:
    """Lot administrateur unique : `sh -c` qui revalide la cible AVANT d'agir.

    Entre la décision d'élévation et l'exécution (invite comprise), la cible
    a pu changer. Le script, exécuté en root, refuse donc : un lien
    symbolique, un chemin qui n'est pas un `.app`, un parent qui n'est plus
    celui (résolu) attendu et un propriétaire autre que l'utilisateur
    courant (uid entier incorporé) ou root. Après la signature, `chown -hR
    uid:gid` rend le bundle à l'utilisateur pour qu'aucun `_CodeSignature`
    appartenant à root ne bloque un remplacement ultérieur ; seulement si le
    bundle était déjà à l'utilisateur.

    `$1` = bundle, `$2` = dossier parent résolu (realpath) : ils sont passés
    en arguments (jamais interpolés dans le script).
    Limite connue : un délai dépassé n'interrompt pas ce shell privilégié
    (osascript est arrêté mais le lot déjà démarré peut se terminer seul).
    """
    uid = int(os.getuid() if uid is None else uid)
    gid = int(os.getgid() if gid is None else gid)
    parent = os.path.realpath(os.path.dirname(path))
    parts = [
        'die() { echo "mtu: $1" >&2; exit 1; }',
        'p=$1; d=$2',
        '[ -n "$p" ] && [ -n "$d" ] || die "arguments manquants"',
        '[ ! -L "$p" ] || die "lien symbolique refuse"',
        '[ -d "$p" ] || die "bundle introuvable"',
        'case "$p" in /*.app) ;; *) die "chemin refuse";; esac',
        '[ "$(cd "${p%/*}" 2>/dev/null && pwd -P)" = "$d" ] '
        '|| die "dossier parent inattendu"',
        f'o=$({STAT} -f %u "$p") || die "proprietaire illisible"',
        f'[ "$o" = "{uid}" ] || [ "$o" = "0" ] || die "proprietaire inattendu"',
        "rc=0",
    ]
    if quarantine:
        parts.append(
            f'{FIND} "$p" -xattrname {QUARANTINE_ATTR} '
            f'-exec {XATTR} -s -d {QUARANTINE_ATTR} {{}} + || rc=1'
        )
    if sign:
        parts += [
            f'{XATTR} -csr "$p" || rc=1',
            f'{CODESIGN} --force --deep --sign - {CODESIGN_PRESERVE} "$p" '
            f'|| {{ echo {RESIGN_MARKER}; '
            f'{CODESIGN} --force --deep --sign - "$p" || rc=1; }}',
            f'[ "$o" = "{uid}" ] && {CHOWN} -hR {uid}:{gid} "$p"',
        ]
    parts.append("exit $rc")
    return [SH, "-c", "; ".join(parts), "sh", path, parent]


def _admin_applescript(commands: list[list[str]]) -> str:
    """AppleScript `do shell script` : une seule invite pour tout le lot.

    Chaque argument est cité (shlex.quote) puis la chaîne est échappée pour
    AppleScript. Les commandes s'enchaînent avec `;` : toutes s'exécutent,
    `rc=1` mémorise un échec et `exit $rc` le restitue. Un caractère de
    contrôle dans un argument est refusé (jamais d'injection de ligne).
    """
    for cmd in commands:
        for arg in cmd:
            if "\n" in arg or "\r" in arg or "\x00" in arg:
                raise ValueError("caractère de contrôle dans une commande")
    body = [
        " ".join(shlex.quote(arg) for arg in cmd) + " || rc=1"
        for cmd in commands
    ]
    shell = "; ".join(["rc=0", *body, "exit $rc"])
    escaped = shell.replace("\\", "\\\\").replace('"', '\\"')
    return f'do shell script "{escaped}" with administrator privileges'


def _sign_ad_hoc(path: str, run: Callable, is_cancelled) -> list[str]:
    """xattr -csr, codesign ad-hoc (métadonnées conservées, sinon sans).

    Retourne les avertissements (signature refaite sans les entitlements
    d'origine quand le repli sans --preserve-metadata a servi).
    """
    warnings: list[str] = []
    clean = _exec(
        run, [XATTR, "-csr", path], REPAIR_TIMEOUT, "Nettoyage des attributs",
        is_cancelled,
    )
    if clean.returncode != 0:
        kind = _classify_tool_error(_text(getattr(clean, "stderr", b"")))
        if kind:
            raise _RepairFailure(kind, "Nettoyage des attributs refusé.")

    base = [CODESIGN, "--force", "--deep", "--sign", "-"]

    def mapped(stderr: str) -> _RepairFailure | None:
        if UNSEALED_MARKER in stderr:
            return _RepairFailure(
                "unsealed",
                "Signature impossible : le bundle contient à sa racine des "
                "éléments autres que « Contents ».",
            )
        kind = _classify_tool_error(stderr)
        return _RepairFailure(kind, stderr) if kind else None

    result = _exec(
        run, [*base, CODESIGN_PRESERVE, path], REPAIR_TIMEOUT, "Signature",
        is_cancelled,
    )
    stderr = _text(getattr(result, "stderr", b""))
    if result.returncode != 0 and mapped(stderr) is None:
        logging.warning(
            "codesign %s : échec avec --preserve-metadata (%s), nouvel essai "
            "sans conserver les entitlements", path, _summarize(stderr),
        )
        result = _exec(
            run, [*base, path], REPAIR_TIMEOUT, "Signature", is_cancelled
        )
        stderr = _text(getattr(result, "stderr", b""))
        if result.returncode == 0:
            warnings.append(RESIGN_WARNING)
    if result.returncode != 0:
        logging.error("codesign %s : %s", path, stderr)
        raise mapped(stderr) or _RepairFailure(
            "tool", "Signature échouée : " + _summarize(stderr)
        )
    status, _ = _signature_status(
        path, run, is_cancelled, validate_resources=True
    )
    if status != "valid":
        raise _RepairFailure(
            "tool",
            "Signature échouée : la signature appliquée n'est pas reconnue "
            "valide.",
        )
    return warnings


def _elevation_verdict(kind: str, path: str) -> str:
    """« admin » (une invite), « blocked » (Gestion des apps) ou « fail »."""
    if kind == "eacces":
        return "admin"
    if kind == "eperm":
        # Propriétaire = utilisateur : root n'y changerait rien.
        if not _owned_by_current_user(path) and not _is_writable(path):
            return "admin"
        return "blocked"
    return "fail"


def _failure_warning(failure: _RepairFailure, prefix: str = "") -> str:
    if failure.kind == "erofs":
        return prefix + (
            "volume en lecture seule : l'application ne peut pas être "
            "réparée."
        )
    return prefix + failure.message


def _run_elevated(
    path: str,
    run: Callable,
    is_cancelled,
    *,
    quarantine: bool,
    sign: bool,
    prefix: str,
    warnings: list[str],
) -> None:
    """Un seul lot administrateur (osascript), puis vérification."""
    commands = [_admin_batch_command(path, quarantine=quarantine, sign=sign)]
    logging.info("Réparation de %s : élévation administrateur", path)
    try:
        result = _run(
            run, [OSASCRIPT, "-e", _admin_applescript(commands)],
            stage="quarantine", timeout=ADMIN_TIMEOUT, check=False,
            what="Commande administrateur", is_cancelled=is_cancelled,
        )
    except InstallError as exc:
        warnings.append(prefix + f"Commande administrateur échouée : {exc.message}")
        return
    stderr = _text(getattr(result, "stderr", b""))
    if result.returncode != 0 and (
        "(-128)" in stderr or "user canceled" in stderr.lower()
    ):
        logging.warning("Réparation de %s : élévation annulée", path)
        warnings.append(ADMIN_CANCELLED_WARNING)
        return
    if result.returncode != 0 and "mtu: " in stderr:
        reason = stderr.split("mtu: ", 1)[1].splitlines()[0].strip(" ()0123456789")
        logging.error("Réparation de %s refusée par le lot privilégié : %s",
                      path, reason)
        warnings.append(
            prefix + "Réparation administrateur refusée : la cible a changé "
            f"ou n'est plus sûre ({reason})."
        )
        return
    if RESIGN_MARKER in _text(getattr(result, "stdout", b"")):
        logging.warning("Signature de %s refaite sans entitlements d'origine",
                        path)
        warnings.append(RESIGN_WARNING)

    ok = True
    if quarantine:
        left = _has_quarantine(path, run, is_cancelled)
        ok = (result.returncode == 0) if left is None else not left
    if ok and sign:
        ok = _signature_status(
            path, run, is_cancelled, validate_resources=True
        )[0] == "valid"
    if ok:
        logging.info("Réparation de %s : réussie (administrateur)", path)
        return
    failure = stderr if result.returncode != 0 else ""
    logging.error("Réparation de %s (administrateur) : %s", path, failure)
    if "operation not permitted" in failure.lower():
        warnings.append(prefix + APP_MANAGEMENT_WARNING)
    else:
        detail = _summarize(failure) if failure else (
            "la vérification après opération a échoué."
        )
        warnings.append(
            prefix + f"Échec même avec les droits administrateur : {detail}"
        )


def _repair_flow(
    path: str, run: Callable, is_cancelled, warnings: list[str]
) -> None:
    # 1. quarantaine (sans droits d'abord)
    # (sans vérification annexe : la signature est contrôlée plus bas)
    q_warnings, q_failed, q_detail = _strip_quarantine(
        path, run, verify=False
    )
    admin_quarantine = False
    if q_failed:
        kind = _classify_tool_error(q_detail)
        verdict = _elevation_verdict(kind, path) if kind else "other"
        if verdict == "admin":
            admin_quarantine = True
        elif verdict == "blocked":
            warnings.append(APP_MANAGEMENT_WARNING)
            return
        elif verdict == "fail":  # volume en lecture seule : rien à tenter
            warnings.append(
                _failure_warning(_RepairFailure(kind, q_detail))
            )
            return
        else:  # échec non classé : non fatal, la signature reste tentée
            warnings.extend(q_warnings)

    # 2. signature : seulement si elle est invalide ou absente
    status, sig_err = _signature_status(
        path, run, is_cancelled, validate_resources=False
    )
    needs_sign = status == "invalid"
    if status == "unknown":
        logging.info("Signature non vérifiable : %s", path)
    elif status == "valid":
        logging.info("Signature valide, pas de re-signature : %s", path)
    elif status == "invalid":
        # Toute sortie non nulle de `codesign --verify` vaut « invalide » :
        # on garde la sortie pour comprendre une re-signature inattendue.
        logging.info("Signature jugée invalide : %s : %s", path,
                     _summarize(sig_err))
    if UNSEALED_MARKER in sig_err:
        logging.warning("Racine du bundle non scellée : %s", path)

    if admin_quarantine:
        _run_elevated(
            path, run, is_cancelled, quarantine=True, sign=needs_sign,
            prefix="", warnings=warnings,
        )
        return
    if not needs_sign:
        return

    prefix = "" if q_failed else PARTIAL_PREFIX
    try:
        try:
            sign_warnings = _sign_ad_hoc(path, run, is_cancelled)
        except _RepairFailure as failure:
            # EACCES dans un bundle à l'utilisateur : droits u+w puis un
            # seul nouvel essai avant toute élévation.
            if not (
                failure.kind == "eacces"
                and _owned_by_current_user(path)
                and _make_user_writable(path)
            ):
                raise
            logging.info("Signature de %s : droits u+w rétablis, nouvel essai",
                         path)
            sign_warnings = _sign_ad_hoc(path, run, is_cancelled)
        warnings.extend(sign_warnings)
    except _RepairFailure as failure:
        logging.error("Signature de %s : %s (%s)", path, failure.message,
                      failure.kind)
        if failure.kind in ("eacces", "eperm"):
            verdict = _elevation_verdict(failure.kind, path)
            if verdict == "admin":
                _run_elevated(
                    path, run, is_cancelled, quarantine=False, sign=True,
                    prefix=prefix, warnings=warnings,
                )
                return
            if verdict == "blocked":
                warnings.append(prefix + APP_MANAGEMENT_WARNING)
                return
        warnings.append(_failure_warning(failure, prefix))
        return
    logging.info("Signature ad-hoc appliquée : %s", path)


def repair_app(
    app_path: Path,
    *,
    run: Callable = subprocess.run,
    is_cancelled: Callable[[], bool] | None = None,
) -> list[str]:
    """Répare l'app installée : quarantaine, puis signature si invalide.

    Reproduit RepairKit : sans droits d'abord, une seule élévation
    administrateur (osascript) sur EPERM/EACCES si l'élément n'est pas à
    l'utilisateur ; « Gestion des apps » sans invite si l'utilisateur en est
    propriétaire. Jamais fatal : retourne des avertissements.
    """
    path = _repair_target(app_path)
    if path is None:
        message = "Réparation ignorée : chemin d'application invalide."
        logging.warning("%s (%r)", message, app_path)
        return [message]
    warnings: list[str] = []
    try:
        _repair_flow(path, run, is_cancelled, warnings)
    except InstallCancelled:
        warnings.append("Réparation interrompue à la demande de l'utilisateur.")
    except _RepairFailure as failure:
        warnings.append(_failure_warning(failure))
    except Exception:  # noqa: BLE001 - la réparation ne doit jamais échouer l'installation
        logging.exception("Réparation de %s", path)
        warnings.append("Réparation impossible (voir le journal).")
    for warning in warnings:
        logging.warning("%s : %s", path, warning)
    return warnings
