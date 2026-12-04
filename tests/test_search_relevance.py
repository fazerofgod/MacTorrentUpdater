"""Filtre de pertinence de la recherche libre (mots débutant un mot du titre)."""

import pytest

from app.core.search_relevance import (
    clean_query,
    filter_hits,
    normalize,
    query_tokens,
    title_matches,
)


def hit(title):
    return {"provider": "p", "title": title}


def titles(hits):
    return [h["title"] for h in hits]


def test_mole_example_keeps_mole_and_drops_unrelated_hits():
    hits = [
        hit("Mole 1.22.0 for Mac"),
        hit("SnapGene 8.2.3"),
        hit("CrystalMaker X 10.9"),
        hit("Mole-1.21.4 macOS"),
    ]
    kept, dropped = filter_hits(hits, "mole")
    assert titles(kept) == ["Mole 1.22.0 for Mac", "Mole-1.21.4 macOS"]
    assert dropped == 2


def test_word_prefix_not_substring():
    assert title_matches("Photoshop 2025", query_tokens("photo"))
    assert not title_matches("Snapshot Pro", query_tokens("shot"))
    assert not title_matches("CrystalMaker X", query_tokens("mole"))


def test_case_and_accents_are_ignored():
    assert title_matches("Éditeur Vidéo 2.0", query_tokens("editeur VIDEO"))
    assert title_matches("Cafe Pro", query_tokens("café"))
    assert normalize("  Ünï-Cödé  ") == "uni code"


def test_every_token_must_match_in_any_order():
    kept, _ = filter_hits(
        [hit("Final Cut Pro 10.8"), hit("Final Draft 12"), hit("Pro Final Cut")],
        "final cut",
    )
    assert titles(kept) == ["Final Cut Pro 10.8", "Pro Final Cut"]


@pytest.mark.parametrize("query", ["Mole-1.22", "mole 1.22", "mole v1.22"])
def test_punctuation_and_version_tokens(query):
    assert title_matches("Mole 1.22.0 for Mac", query_tokens(query))
    assert title_matches("Mole_1.22 [TNT]", query_tokens(query))
    assert not title_matches("Mole 1.21.0 for Mac", query_tokens(query))


def test_single_character_tokens_are_ignored_only_with_other_tokens():
    assert query_tokens("mole 0") == ["mole"]
    assert query_tokens("mole x") == ["mole"]
    assert query_tokens("x") == ["x"]
    assert query_tokens("a b") == ["a", "b"]
    assert title_matches("Mole 1.22.0", query_tokens("mole 1.22.0"))


def test_query_without_usable_token_keeps_everything():
    hits = [hit("Anything"), hit("Else")]
    assert filter_hits(hits, "  ... ") == (hits, 0)
    assert filter_hits(hits, "") == (hits, 0)


def test_filter_uses_name_when_title_is_missing_and_tolerates_junk():
    kept, dropped = filter_hits([{"name": "Mole 1"}, {"x": 1}, "junk"], "mole")
    assert kept == [{"name": "Mole 1"}]
    assert dropped == 2


def test_clean_query_collapses_whitespace_and_keeps_commas():
    assert clean_query("  a,\t b \n c ") == "a, b c"
    assert clean_query(None) == ""
