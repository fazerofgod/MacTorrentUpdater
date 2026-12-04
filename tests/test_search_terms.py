from app.core.search_terms import MAX_TERMS, parse_terms


def test_split_on_comma_and_newlines():
    assert parse_terms("Alpha, Beta\nGamma\r\nDelta") == [
        "Alpha", "Beta", "Gamma", "Delta",
    ]


def test_semicolon_is_not_a_separator():
    assert parse_terms("a;b, c") == ["a;b", "c"]


def test_strip_and_drop_empty():
    assert parse_terms("  , \n ,  Final Cut  ,,\n\n") == ["Final Cut"]
    assert parse_terms("") == []
    assert parse_terms(None) == []


def test_dedupe_case_and_accent_insensitive_keeps_first():
    assert parse_terms("Café, cafe, CAFÉ\nÉlan, elan") == ["Café", "Élan"]


def test_order_preserved_and_inner_spaces_kept():
    assert parse_terms("Zed App, Alpha, zed  app") == ["Zed App", "Alpha"]


def test_cap():
    text = ",".join(f"app{i}" for i in range(MAX_TERMS + 20))
    terms = parse_terms(text)
    assert len(terms) == MAX_TERMS
    assert terms[0] == "app0" and terms[-1] == f"app{MAX_TERMS - 1}"


def test_dropped_terms_count_reports_terms_beyond_the_cap():
    from app.core.search_terms import MAX_TERMS, dropped_terms_count

    text = ", ".join(f"t{n}" for n in range(MAX_TERMS + 7))
    assert len(parse_terms(text)) == MAX_TERMS
    assert dropped_terms_count(text) == 7
    # Doublons et vides ne comptent pas.
    assert dropped_terms_count(text + ", T0, , t1") == 7
    assert dropped_terms_count("a, b") == 0
    assert dropped_terms_count("") == 0
