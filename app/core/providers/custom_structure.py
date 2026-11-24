"""Extraction, détection et évaluation de la structure d'une page de résultats.

Une « structure » décrit comment lire une page de résultats : un XPath de
bloc (un par résultat) et, relativement à ce bloc, le nom, la version et le
lien. Même principe conservateur que les providers intégrés : aucun
résultat vaut mieux qu'un mauvais rapprochement.
"""

import re
from urllib.parse import urljoin

from lxml import etree, html

from app.core.http_utils import parse_html
from app.core.providers.base import (
    STRUCTURE_KEYS,
    TITLE_PATTERN_V,
    match_title,
    product_key,
)

BLOCK_REASON = (
    "Ce site bloque les requêtes automatiques (vérification anti-robot)"
)
BLOCK_STATUS_CODES = {403, 503}
MAX_SAMPLES = 8
MAX_STRUCTURES = 5
MAX_BLOCK_DEPTH = 6
MAX_NAME_LENGTH = 80

VERSION_RE = re.compile(r"[0-9]+(?:\.[0-9]+)+")
VERSION_TEXT_RE = re.compile(r"[vV]?\s*([0-9]+(?:\.[0-9]+)+)")
SAFE_CLASS_RE = re.compile(r"[A-Za-z0-9_-]+")
TEXT_MARKERS = re.compile(
    r"bot detection|just a moment|attention required"
    r"|checking your browser|are you (a )?human|captcha|cf-challenge",
    re.I,
)
URL_MARKERS = re.compile(r"verify|challenge", re.I)
# Une page de résultats légitime peut mentionner un captcha (formulaire) :
# le texte visible n'est examiné que s'il est court, comme une page de défi.
MAX_CHALLENGE_TEXT = 1500
HEAD_LIMIT = 200_000


def _norm(text: str) -> str:
    return " ".join(text.split())


def _is_element(node) -> bool:
    return hasattr(node, "xpath") and isinstance(node.tag, str)


def detect_block(
    content: bytes, final_url: str, requested_url: str | None = None
) -> str | None:
    """Raison lisible si la page est une vérification anti-robot, sinon None.

    requested_url (facultatif) : une URL finale identique à celle demandée
    n'est pas jugée sur ses mots-clés (recherche portant sur « verify »).
    """
    if requested_url is None or final_url != requested_url:
        if URL_MARKERS.search(final_url or ""):
            return BLOCK_REASON

    try:
        tree = html.fromstring(content[:HEAD_LIMIT])
    except (etree.LxmlError, ValueError):
        return None

    title = _norm(tree.findtext(".//title") or "")
    if TEXT_MARKERS.search(title):
        return BLOCK_REASON

    if b"cf-challenge" in content[:HEAD_LIMIT].lower():
        return BLOCK_REASON

    text = _norm(" ".join(
        tree.xpath(
            "//body//text()[not(ancestor::script or ancestor::style)]"
        )
    ))
    if len(text) < MAX_CHALLENGE_TEXT and TEXT_MARKERS.search(text):
        return BLOCK_REASON
    return None


# --- Extraction ---------------------------------------------------------

MAX_XPATH_LENGTH = 500
RELATIVE_PREFIXES = (".", "self::", "ancestor::", "descendant::")


def check_xpath(expr: str, relative: bool = False) -> str | None:
    """Message d'erreur (FR) si l'expression est inutilisable, sinon None.

    relative=True : l'expression s'applique à un bloc et doit commencer par
    « . » (ou un axe relatif). Ne vérifie pas le type du résultat.
    """
    expr = (expr or "").strip()
    if len(expr) > MAX_XPATH_LENGTH:
        return f"XPath trop long ({MAX_XPATH_LENGTH} caractères maximum)"
    if relative and not expr.startswith(RELATIVE_PREFIXES):
        return (
            "Le XPath doit être relatif au bloc : il commence par « . » "
            "(par exemple .//span), pas par « // »"
        )
    try:
        etree.XPath(expr)(html.fromstring("<html/>"))
    except etree.LxmlError as exc:
        return f"XPath invalide : {exc}"
    return None


def _first(node, xpath: str, want: str):
    """(valeur, élément source ou None) du premier résultat non vide."""
    if node is None or not xpath or not hasattr(node, "xpath"):
        return None, None
    result = node.xpath(xpath)
    for item in result if isinstance(result, list) else [result]:
        if isinstance(item, bool):
            if want == "text":
                return ("true" if item else "false"), None
            continue
        if isinstance(item, (int, float)):
            if want == "text":
                number = int(item) if float(item).is_integer() else item
                return str(number), None
            continue
        if isinstance(item, str):
            value = _norm(item)
            if value:
                return value, None
            continue
        if not _is_element(item):
            continue
        if want == "text":
            value = _norm(item.text_content())
            if value:
                return value, item
            continue
        if (item.get("href") or "").strip():
            return item.get("href").strip(), item
        for xpath_link in (
            "ancestor-or-self::a[@href][1]", ".//a[@href][1]"
        ):
            found = item.xpath(xpath_link)
            if found and (found[0].get("href") or "").strip():
                return found[0].get("href").strip(), found[0]
    return None, None


def first_value(node, xpath: str, *, want: str = "text") -> str | None:
    """Premier résultat non vide d'un XPath évalué sur un nœud ou un arbre.

    want="text" : texte normalisé (élément, chaîne, nombre, booléen).
    want="link" : href (élément : son href, sinon le lien englobant ou
    premier lien contenu ; chaîne : telle quelle) ; nombres et booléens
    sont ignorés. Ne lève rien pour un type de résultat inattendu ; une
    expression syntaxiquement invalide lève etree.XPathError.
    """
    return _first(node, xpath, want)[0]


def evaluate_items(tree, xpath: str) -> list:
    """Éléments sélectionnés par un XPath de bloc (autres types ignorés)."""
    if not xpath:
        return []
    nodes = tree.xpath(xpath)
    if not isinstance(nodes, list):
        return []
    return [node for node in nodes if _is_element(node)]


def diagnose_items(tree, xpath: str) -> str | None:
    """Message FR si le XPath de blocs n'a rien d'exploitable, sinon None."""
    try:
        nodes = tree.xpath(xpath)
    except etree.XPathError as exc:
        return f"XPath invalide : {exc}"
    if not isinstance(nodes, list):
        return (
            "Le XPath doit sélectionner des éléments, pas une valeur "
            "(nombre, texte ou booléen)"
        )
    if not nodes:
        return "Le XPath ne sélectionne aucun élément sur la page"
    if not any(_is_element(node) for node in nodes):
        return (
            "Le XPath sélectionne du texte ou des attributs : il doit "
            "sélectionner des éléments (un par résultat)"
        )
    return None


def parse_version(text: str | None) -> str | None:
    """Version numérique d'un texte « v1.2.3 » / « 1.2.3 », sinon None."""
    match = VERSION_TEXT_RE.fullmatch(_norm(text or ""))
    return match[1] if match else None


def extract_blocks(
    tree, structure: dict, page_url: str, validate_url
) -> list[dict]:
    """Blocs exploitables {name, version|None, url} dans l'ordre du document.

    Un bloc sans lien valide (même hôte, https ; lien rendu absolu par
    rapport à page_url) ou, en mode version, sans version reconnue est
    ignoré.
    """
    rows = []
    for block in evaluate_items(tree, structure.get("item_xpath") or ""):
        href, link_element = _first(
            block, structure.get("link_xpath") or "", "link"
        )
        if not href:
            href, link_element = _first(block, ".", "link")
        if not href:
            continue
        url = urljoin(page_url, href)
        try:
            validate_url(url)
        except ValueError:
            continue

        name = first_value(block, structure.get("name_xpath") or "")
        version = None
        if structure.get("version_xpath"):
            version = parse_version(
                first_value(block, structure["version_xpath"])
            )
            if version is None:
                continue
            if not name:
                name = _norm(
                    link_element.text_content()
                    if link_element is not None
                    else block.text_content()
                )
            # « CleanMyMac v5.7.2 » + version 5.7.2 : on garde le nom seul.
            name = re.sub(
                r"\s+[vV]?" + re.escape(version) + r"$", "", name
            )
        elif not name:
            name = _norm(block.text_content())

        if name:
            rows.append({"name": name, "version": version, "url": url})
    return rows


def match_row(row: dict, query: str) -> str | None:
    """Version si le bloc correspond strictement à la recherche."""
    if row["version"]:
        found = match_title(
            f"{row['name']} {row['version']}", query, allow_v_prefix=True
        )
    else:
        found = match_title(row["name"], query, allow_v_prefix=True)
    return found


def select_first(rows: list[dict], query: str) -> dict | None:
    """Premier bloc (ordre du document) correspondant strictement à l'app.

    L'ordre de pertinence du site prime : une version plus haute située
    plus bas dans la page n'est jamais préférée, et deux blocs de même
    version ne sont pas jugés ambigus.
    """
    for row in rows:
        version = match_row(row, query)
        if version is not None:
            return {
                "title": row["name"], "version": version, "url": row["url"]
            }
    return None


def first_result(rows: list[dict], query: str) -> dict | None:
    """Premier bloc non vide {name, version, url, match}, correspondant ou non."""
    if not rows:
        return None
    row = rows[0]
    matched = match_row(row, query)
    version = matched or row["version"]
    if version is None:
        title = TITLE_PATTERN_V.fullmatch(row["name"])
        version = title["version"] if title else None
    return {
        "name": row["name"],
        "version": version,
        "url": row["url"],
        "match": matched is not None,
    }


def select_from_structure(
    tree, structure: dict, query: str, page_url: str, validate_url
) -> dict | None:
    rows = extract_blocks(tree, structure, page_url, validate_url)
    return select_first(rows, query)


def evaluate_structure(
    tree, structure: dict, query: str, page_url: str, validate_url
) -> dict | None:
    """Applique réellement la structure à la page ; None si inexploitable."""
    try:
        rows = extract_blocks(tree, structure, page_url, validate_url)
    except etree.LxmlError:
        return None
    if not rows:
        return None

    flagged = [(row, match_row(row, query)) for row in rows]
    matched = [item for item in flagged if item[1] is not None]
    others = [item for item in flagged if item[1] is None]
    samples = [
        {
            "name": row["name"],
            "version": version or row["version"] or "",
            "url": row["url"],
            "match": version is not None,
        }
        for row, version in (matched + others)[:MAX_SAMPLES]
    ]
    best = select_first(rows, query)
    return {
        **{key: structure.get(key) or "" for key in STRUCTURE_KEYS},
        "count": len(rows),
        "matched": len(matched),
        "samples": samples,
        "best": (
            {"version": best["version"], "url": best["url"]}
            if best
            else None
        ),
        "first_result": first_result(rows, query),
    }


# --- Détection ----------------------------------------------------------


def _class_predicate(element) -> str | None:
    for name in (element.get("class") or "").split():
        if SAFE_CLASS_RE.fullmatch(name):
            return (
                "[contains(concat(' ', normalize-space(@class), ' '), "
                f"' {name} ')]"
            )
    return None


def _step(element) -> str:
    return element.tag + (_class_predicate(element) or "")


def _block_xpath(block) -> str:
    """XPath absolu généralisé d'un bloc (première classe, sinon chemin)."""
    steps = [block]
    cursor = block
    while _class_predicate(cursor) is None:
        cursor = cursor.getparent()
        if cursor is None or cursor.tag in {"html", "body"}:
            return "//" + block.tag + (
                "[@href]" if block.tag == "a" else ""
            )
        steps.append(cursor)
    chain = list(reversed(steps))
    return "//" + _step(chain[0]) + "".join(
        "/" + _step(item) for item in chain[1:]
    )


def _relative_xpath(block, element) -> str:
    """XPath relatif au bloc dont le premier résultat est l'élément."""
    if element is block:
        return "."
    chain = []
    cursor = element
    while cursor is not None and cursor is not block:
        chain.append(cursor)
        cursor = cursor.getparent()
    chain.reverse()  # du fils du bloc jusqu'à l'élément

    for depth in range(1, len(chain) + 1):
        tail = chain[-depth:]
        xpath = ".//" + "/".join(_step(item) for item in tail)
        found = block.xpath(xpath)
        if found and found[0] is element:
            return xpath
    return "./" + "/".join(_step(item) for item in chain)


def _elements(block):
    return [item for item in block.iter() if isinstance(item.tag, str)]


def _minimal(candidates: list) -> object | None:
    """Premier candidat (ordre du document) ne contenant aucun autre."""
    chosen = set(candidates)
    for element in candidates:
        if not any(
            other in chosen for other in element.iterdescendants()
        ):
            return element
    return None


def _structure_for(anchor, block, query_key: str, page_url, validate_url):
    version_el = _minimal([
        el for el in _elements(block)
        if VERSION_TEXT_RE.fullmatch(_norm(el.text_content()))
    ])

    def reads_like_name(el) -> bool:
        text = _norm(el.text_content())
        return (
            0 < len(text) <= MAX_NAME_LENGTH
            and product_key(text).startswith(query_key)
        )

    structure = {"item_xpath": _block_xpath(block)}
    if version_el is not None:
        names = [
            el for el in _elements(block)
            if reads_like_name(el)
            and version_el not in set(el.iterdescendants())
            and el is not version_el
        ]
        name_el = _minimal(names)
        structure["version_xpath"] = _relative_xpath(block, version_el)
        structure["name_xpath"] = (
            _relative_xpath(block, name_el) if name_el is not None else ""
        )
    else:
        titled = []
        for el in _elements(block):
            text = _norm(el.text_content())
            match = TITLE_PATTERN_V.fullmatch(text)
            if (
                match
                and len(text) <= MAX_NAME_LENGTH * 2
                and product_key(text).startswith(query_key)
            ):
                titled.append(el)
        name_el = _minimal(titled)
        if name_el is None:
            return None
        structure["name_xpath"] = _relative_xpath(block, name_el)
        structure["version_xpath"] = ""

    # Lien : repli automatique, sauf s'il ne mène pas à l'ancre détectée.
    structure["link_xpath"] = ""
    href = first_value(block, ".", want="link")
    if href is None or urljoin(page_url, href) != urljoin(
        page_url, anchor.get("href")
    ):
        structure["link_xpath"] = _relative_xpath(block, anchor)
    return structure


def detect_structures(
    content: bytes, page_url: str, query: str, validate_url
) -> list[dict]:
    """Structures plausibles d'une page de résultats, évaluées sur la page."""
    query_key = product_key(query)
    if not query_key:
        return []
    try:
        tree = parse_html(content)
    except (etree.LxmlError, ValueError):
        return []

    candidates = []
    for anchor in tree.xpath("//a[@href]"):
        url = urljoin(page_url, anchor.get("href").strip())
        try:
            validate_url(url)
        except ValueError:
            continue
        if query_key in product_key(_norm(anchor.text_content())):
            candidates.append((anchor, url))
    if not candidates:
        return []

    ancestors = {
        id(anchor): set(anchor.iterancestors()) for anchor, _ in candidates
    }

    structures: dict[tuple, dict] = {}
    for anchor, url in candidates:
        block = anchor
        cursor = anchor
        for _ in range(MAX_BLOCK_DEPTH):
            cursor = cursor.getparent()
            if cursor is None or cursor.tag in {"body", "main", "html"}:
                break
            if any(
                other_url != url and cursor in ancestors[id(other)]
                for other, other_url in candidates
            ):
                break
            block = cursor
        try:
            structure = _structure_for(
                anchor, block, query_key, page_url, validate_url
            )
        except etree.LxmlError:
            continue
        if structure is None:
            continue
        key = tuple(structure[name] for name in STRUCTURE_KEYS)
        structures.setdefault(key, structure)

    evaluated = []
    for structure in structures.values():
        result = evaluate_structure(
            tree, structure, query, page_url, validate_url
        )
        if result is not None:
            evaluated.append(result)

    evaluated.sort(key=lambda item: (-item["matched"], -item["count"]))
    return evaluated[:MAX_STRUCTURES]
