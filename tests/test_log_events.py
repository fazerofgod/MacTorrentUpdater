"""Moteur de journal : événements, tampon thread-safe, handler, panneau."""

from copy import deepcopy
import logging
import threading
import time

import pytest
from PySide6.QtWidgets import QApplication

from app.core.cache_manager import CacheManager
from app.core.installation_identity import installation_id
from app.ui import theme
from app.ui.display_order import DisplayOrder
from app.ui.log_events import (
    LogBuffer,
    LogEvent,
    QtLogHandler,
    format_event,
    log_context,
    redact,
    set_log_context,
)
from app.ui.widgets import LogDockTitleBar, LogPanel
from app.ui.workers import ScanWorker, UpdateWorker


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def ev(message="m", level="INFO", app=None, stage=None, ts=None):
    return LogEvent(ts or time.time(), level, app, stage, message)


# --- format -----------------------------------------------------------------


def test_format_event_all_parts_and_local_time():
    ts = time.mktime((2026, 12, 1, 9, 5, 7, 0, 0, -1))
    assert (
        format_event(LogEvent(ts, "INFO", "Firefox", "vérification", "ok"))
        == "09:05:07  [Firefox] [vérification] ok"
    )


def test_format_event_omits_missing_parts():
    ts = time.mktime((2026, 12, 1, 23, 59, 1, 0, 0, -1))
    assert format_event(LogEvent(ts, "INFO", None, None, "seul")) == "23:59:01  seul"
    assert (
        format_event(LogEvent(ts, "WARN", None, "scan", "x"))
        == "23:59:01  [scan] x"
    )
    assert (
        format_event(LogEvent(ts, "WARN", "A", None, "x")) == "23:59:01  [A] x"
    )


# --- tampon -----------------------------------------------------------------


def test_buffer_emit_from_many_threads_loses_nothing(qapp):
    buffer = LogBuffer()
    batches = []
    buffer.batch_ready.connect(batches.append)

    def produce(tag):
        for i in range(250):
            buffer.emit(ev(f"{tag}-{i}"))

    threads = [threading.Thread(target=produce, args=(t,)) for t in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    buffer.flush()
    buffer.stop()

    messages = [e.message for batch in batches for e in batch]
    assert len(messages) == 2000 and len(set(messages)) == 2000


def test_buffer_flush_batches_and_empty_flush_is_silent(qapp):
    buffer = LogBuffer()
    batches = []
    buffer.batch_ready.connect(batches.append)

    buffer.flush()
    assert batches == []
    buffer.emit(ev("a"))
    buffer.emit(ev("b"))
    buffer.flush()
    buffer.flush()
    assert [[e.message for e in b] for b in batches] == [["a", "b"]]
    buffer.stop()


def test_buffer_timer_flushes_on_event_loop(qapp):
    buffer = LogBuffer(interval_ms=10)
    batches = []
    buffer.batch_ready.connect(batches.append)
    buffer.emit(ev("tick"))

    deadline = time.monotonic() + 2
    while not batches and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)

    assert batches and batches[0][0].message == "tick"
    buffer.stop()


def test_buffer_cap_drops_oldest_and_reports_omission(qapp):
    buffer = LogBuffer(max_pending=5)
    batches = []
    buffer.batch_ready.connect(batches.append)
    for i in range(12):
        buffer.emit(ev(f"m{i}"))
    buffer.flush()

    (batch,) = batches
    assert batch[0].level == "WARN"
    assert batch[0].message == "… 7 messages omis"
    assert [e.message for e in batch[1:]] == [f"m{i}" for i in range(7, 12)]
    buffer.flush()
    assert len(batches) == 1  # le compteur est remis à zéro
    buffer.stop()


def test_buffer_default_cap_is_5000(qapp):
    buffer = LogBuffer()
    batches = []
    buffer.batch_ready.connect(batches.append)
    for i in range(5003):
        buffer.emit(ev(str(i)))
    buffer.flush()
    assert batches[0][0].message == "… 3 messages omis"
    assert len(batches[0]) == 5001
    buffer.stop()


# --- handler logging --------------------------------------------------------


def make_handler(qapp, **kwargs):
    buffer = LogBuffer()
    events = []
    buffer.batch_ready.connect(lambda batch: events.extend(batch))
    logger = logging.getLogger("app.test_log_events")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    handler = QtLogHandler(buffer, **kwargs)
    logger.addHandler(handler)
    return buffer, events, logger, handler


def test_handler_maps_levels_and_filters_by_logger_name(qapp):
    buffer, events, logger, handler = make_handler(qapp)
    try:
        logger.debug("d")
        logger.info("i")
        logger.warning("w")
        logger.error("e")
        logger.critical("c")
        other = logging.getLogger("urllib3.test")
        other.propagate = False
        other.addHandler(handler)
        other.error("ignoré")
        buffer.flush()
    finally:
        logger.removeHandler(handler)
        other.removeHandler(handler)

    assert [(e.level, e.message) for e in events] == [
        ("DEBUG", "d"), ("INFO", "i"), ("WARN", "w"),
        ("ERROR", "e"), ("ERROR", "c"),
    ]
    buffer.stop()


def test_handler_inherits_context_in_worker_thread(qapp):
    buffer, events, logger, handler = make_handler(qapp)

    def work():
        with log_context(app="Firefox", stage="installation"):
            logger.info("dans le thread")
            with log_context(stage="montage"):
                logger.info("imbriqué")
        logger.info("hors contexte")

    try:
        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        logger.info("thread principal")
        buffer.flush()
    finally:
        logger.removeHandler(handler)

    got = [(e.app, e.stage, e.message) for e in events]
    assert got == [
        ("Firefox", "installation", "dans le thread"),
        ("Firefox", "montage", "imbriqué"),
        (None, None, "hors contexte"),
        (None, None, "thread principal"),
    ]
    buffer.stop()


def test_set_log_context_returns_previous_state(qapp):
    def run():
        assert set_log_context("A", "s") == (None, None)
        assert set_log_context() == ("A", "s")

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()


def test_handler_includes_exception_type_but_never_raises(qapp):
    buffer, events, logger, handler = make_handler(qapp)
    try:
        try:
            raise ValueError("boom")
        except ValueError:
            logger.exception("échec")
        bad = logging.LogRecord(
            "app.x", logging.INFO, __file__, 1, "%s %s", ("un seul",), None
        )
        handler.emit(bad)  # mise en forme invalide : avalée, sans lever
        buffer.flush()
    finally:
        logger.removeHandler(handler)

    assert events[0].message == "échec (ValueError)"
    assert len(events) == 1


def test_handler_redacts_secrets(qapp):
    buffer, events, logger, handler = make_handler(qapp)
    try:
        logger.info("aria2c --rpc-secret=abc123 --port=1")
        logger.info("Authorization: Bearer xyz.789")
        logger.info("GET /x?token=sekret&a=1")
        logger.info("token: t0k3n fin")
        buffer.flush()
    finally:
        logger.removeHandler(handler)

    text = " ".join(e.message for e in events)
    for secret in ("abc123", "xyz.789", "sekret", "t0k3n"):
        assert secret not in text
    assert "--rpc-secret=***" in text
    assert "--port=1" in text and "a=1" in text


def test_handler_skips_records_flagged_no_journal(qapp):
    from app.ui.log_events import NO_JOURNAL

    buffer, events, logger, handler = make_handler(qapp)
    try:
        logger.error("déjà publié par un événement", extra=NO_JOURNAL)
        logger.error("à publier")
        buffer.flush()
    finally:
        logger.removeHandler(handler)

    assert [e.message for e in events] == ["à publier"]


def test_redact_keeps_harmless_text():
    assert redact("Téléchargement de Firefox terminé") == (
        "Téléchargement de Firefox terminé"
    )
    assert redact("password=hunter2") == "password=***"


@pytest.mark.parametrize(
    "text, secret, expected",
    [
        ('{"token": "abc"}', "abc", '{"token": "***"}'),
        ("{'rpc-secret': 'abc'}", "abc", "{'rpc-secret': '***'}"),
        ('password="a b" fin', "a b", 'password="***" fin'),
        ("password='abc'", "abc", "password='***'"),
        ("client_secret=abc", "abc", "client_secret=***"),
        ("aria2c --rpc-secret abc --port=1", "abc",
         "aria2c --rpc-secret *** --port=1"),
        ("Authorization: Basic dXNlcjpwdw==", "dXNlcjpwdw",
         "Authorization: Basic ***"),
        ("Authorization: Bearer xyz.789", "xyz.789",
         "Authorization: Bearer ***"),
        ("fetch https://u:p4ss@host/x", "p4ss", "fetch https://u:***@host/x"),
        ('{"api_key":"k3y","n":1}', "k3y", '{"api_key":"***","n":1}'),
        ("access_token=zzz&x=1", "zzz", "access_token=***&x=1"),
    ],
)
def test_redact_extended_forms(text, secret, expected):
    assert redact(text) == expected
    assert secret not in redact(text)


@pytest.mark.parametrize(
    "text",
    [
        "le secret de la réussite",
        "tokens: 3 reçus",
        "--password-file chemin",
        "ssh://git@github.com/x",
        "https://exemple.org/page?a=1",
        "Téléchargement de « secret.app » terminé",
    ],
)
def test_redact_does_not_overreach(text):
    assert redact(text) == text


def test_redact_is_linear_on_hostile_input():
    started = time.monotonic()
    redact("a-" * 100_000 + "token")
    redact("a" * 200_000 + " " + "x:" * 100_000)

    assert time.monotonic() - started < 2


# --- LogPanel ---------------------------------------------------------------


def test_panel_does_not_interpret_html(qapp):
    panel = LogPanel()
    panel.append_events([ev("<b>x</b> & <script>", app="<i>A</i>")])
    panel.append("<b>legacy</b> &amp;")

    text = panel.export_text()
    assert "<b>x</b> & <script>" in text
    assert "[<i>A</i>]" in text
    assert "<b>legacy</b> &amp;" in text
    assert "<b" not in panel.toHtml().split("<body", 1)[1].replace("&lt;b&gt;", "")


def test_panel_text_matches_format_event_and_one_block_per_event(qapp):
    panel = LogPanel()
    events = [
        ev("un", "INFO", "App", "vérification"),
        ev("deux\nlignes", "WARN", None, "scan"),
        ev("trois", "DEBUG"),
    ]
    panel.append_events(events)

    assert panel.document().blockCount() == 3
    assert panel.export_text() == "\n".join(format_event(e) for e in events)


@pytest.mark.parametrize(
    "separator", ["\u2029", "\u2028", "\x85", "\x0b", "\x0c", "\x1c", "\r"]
)
def test_panel_keeps_exotic_line_separators_in_one_block(qapp, separator):
    panel = LogPanel()
    panel.append_events([ev(f"avant{separator}après", "INFO"), ev("suite")])
    panel.append(f"ancien{separator}format")

    assert panel.document().blockCount() == 3
    for block_text in (
        panel.document().firstBlock().text(),
        panel.document().lastBlock().text(),
    ):
        assert "\u2029" not in block_text and "\x85" not in block_text
    assert "avant\naprès" in panel.export_text()  # coupure interne au bloc


def test_panel_level_colours_use_theme_constants(qapp, monkeypatch):
    monkeypatch.setattr(theme, "LOG_WARN", "#123456", raising=False)
    monkeypatch.setattr(theme, "LOG_ERROR", "#654321", raising=False)
    panel = LogPanel()
    panel.append_events([ev("w", "WARN"), ev("e", "ERROR")])

    colours = []
    block = panel.document().firstBlock()
    while block.isValid():
        fragments = [f for f in iter_fragments(block) if f.text() in ("w", "e")]
        colours += [f.charFormat().foreground().color().name() for f in fragments]
        block = block.next()
    assert colours == ["#123456", "#654321"]


def iter_fragments(block):
    it = block.begin()
    while not it.atEnd():
        yield it.fragment()
        it += 1


def test_panel_falls_back_when_theme_constants_are_missing(qapp, monkeypatch):
    for name in ("LOG_TIME", "LOG_DEBUG", "LOG_INFO", "LOG_WARN", "LOG_ERROR", "LOG_STAGE"):
        monkeypatch.delattr(theme, name, raising=False)
    panel = LogPanel()
    panel.append_events([ev(level, level, "A", "s") for level in ("DEBUG", "INFO", "WARN", "ERROR")])
    assert panel.document().blockCount() == 4


def test_panel_block_count_is_capped(qapp):
    panel = LogPanel()
    assert panel.document().maximumBlockCount() == 5000
    panel.append_events([ev(f"m{i}") for i in range(5200)])
    assert panel.document().blockCount() == 5000
    assert panel.export_text().splitlines()[0].endswith("m200")


def test_panel_autoscroll_only_when_at_bottom(qapp):
    panel = LogPanel()
    panel.resize(400, 120)
    panel.show()
    panel.append_events([ev(f"m{i}") for i in range(200)])
    qapp.processEvents()
    bar = panel.verticalScrollBar()
    assert bar.maximum() > 0 and bar.value() == bar.maximum()  # collé en bas

    panel.append_events([ev("encore")])
    qapp.processEvents()
    assert bar.value() == bar.maximum()

    bar.setValue(0)  # l'utilisateur remonte lire
    panel.append_events([ev(f"n{i}") for i in range(50)])
    qapp.processEvents()
    assert bar.value() == 0
    panel.close()


def test_panel_legacy_append_and_clear(qapp):
    panel = LogPanel()
    panel.append("[TEST] ligne 1")
    panel.append("[TEST] ligne 2")

    assert panel.toPlainText() == "[TEST] ligne 1\n[TEST] ligne 2"
    assert panel.document().blockCount() == 2
    panel.clear()
    assert panel.toPlainText() == ""
    panel.append("après")
    assert panel.toPlainText() == "après"


def test_panel_line_spacing_applied_to_every_block(qapp):
    panel = LogPanel()
    panel.append("a")
    panel.append_events([ev("b")])
    block = panel.document().firstBlock()
    while block.isValid():
        assert block.blockFormat().lineHeight() == 150
        block = block.next()


def test_panel_export_and_copy_all(qapp):
    panel = LogPanel()
    panel.append("x")
    panel.append_events([ev("y", app="A")])

    panel.copy_all()

    assert QApplication.clipboard().text() == panel.export_text()
    assert panel.export_text().splitlines()[0] == "x"


def test_title_bar_copy_button_emits_copy_requested(qapp):
    bar = LogDockTitleBar()
    received = []
    bar.copy_requested.connect(lambda: received.append(True))
    assert bar.copy_btn.toolTip() == "Copier le journal"
    bar.copy_btn.click()
    assert received == [True]
    assert bar.clear_btn.width() == bar.copy_btn.width()


# --- événements des workers -------------------------------------------------


class Scanner:
    def __init__(self, rows):
        self.rows = rows

    def scan_apps(self):
        return {installation_id(r): deepcopy(r) for r in self.rows}


def make_rows(root, count):
    return [
        {
            "name": f"App{i:02d}",
            "path": str(root / f"App{i:02d}.app"),
            "version": "1.0",
            "build_version": "1",
        }
        for i in range(count)
    ]


class ProviderScraper:
    supports_cancel = False
    providers = []

    def search(self, name):
        by_provider = {
            "torrentmac": {"status": "found", "latest_version": "v1.2"},
            "homebrew": {"status": "found", "latest_version": "1.3"},
        }
        if name == "App01":
            by_provider["macappdownload"] = {
                "status": "error", "error": "Timeout",
            }
        return {
            "latest_version": "1.3",
            "by_provider": by_provider,
            "providers_order": ["torrentmac", "homebrew", "macappdownload"],
        }


def official_ok(row):
    return {"source": "sparkle", "status": "available", "latest_version": "1.4"}


def collect(worker):
    events = []
    worker.log.connect(events.append)
    return events


def test_update_worker_log_events(tmp_path):
    rows = make_rows(tmp_path, 3)
    worker = UpdateWorker(
        ProviderScraper(), CacheManager(str(tmp_path / "c.json")), rows,
        official_checker=official_ok, max_parallel=1,
        order=DisplayOrder([installation_id(rows[2])]),
        skip_ids=lambda: {installation_id(rows[0])},
    )
    events = collect(worker)

    worker.run()

    assert all(isinstance(e, LogEvent) for e in events)
    start = events[0]
    assert start.level == "INFO" and "3 applications" in start.message
    assert "fenêtre de 1" in start.message and "visibles d’abord" in start.message

    app02 = [e for e in events if e.app == "App02"]
    (result,) = [e for e in app02 if e.level == "INFO"]
    assert result.stage == "vérification"
    assert result.message.startswith(
        "TorrentMac v1.2 · Homebrew v1.3 · Officiel v1.4 — "
    )
    assert result.message.endswith(" s")

    warn = [e for e in events if e.level == "WARN" and e.app == "App01"]
    assert [e.message for e in warn] == ["MacAppDownload : délai dépassé"]

    skipped = [e for e in events if e.level == "DEBUG" and e.app == "App00"]
    assert len(skipped) == 1 and "ignorée" in skipped[0].message

    summary = events[-1]
    assert summary.level == "INFO" and summary.app is None
    assert "2 applications" in summary.message
    assert "2 mises à jour trouvées" in summary.message
    assert "1 erreurs" in summary.message
    assert "app/s" in summary.message


def test_scan_worker_log_events_cache_hit_and_failure(tmp_path):
    rows = make_rows(tmp_path, 2)
    cache = CacheManager(str(tmp_path / "c.json"))
    first = ScanWorker(
        Scanner(rows), ProviderScraper(), cache,
        official_checker=official_ok, max_parallel=1,
    )
    first.run()

    again = ScanWorker(
        Scanner(rows), ProviderScraper(), cache,
        official_checker=official_ok, max_parallel=1,
    )
    events = collect(again)
    again.run()

    assert events[0].stage == "scan" and "2 applications" in events[0].message
    hits = [e for e in events if e.level == "DEBUG"]
    assert [e.app for e in hits] == ["App00", "App01"]

    def broken(row):
        raise RuntimeError("x")

    class Exploding(ProviderScraper):
        pass

    failing = ScanWorker(
        Scanner(rows), ProviderScraper(), CacheManager(str(tmp_path / "d.json")),
        official_checker=official_ok, max_parallel=1,
    )
    import app.ui.workers as workers_module

    original = workers_module._refresh_official
    workers_module._refresh_official = lambda row, checker: broken(row)
    try:
        events = collect(failing)
        failing.run()
    finally:
        workers_module._refresh_official = original

    errors = [e for e in events if e.level == "ERROR"]
    assert [e.app for e in errors] == ["App00", "App01"]
    assert "RuntimeError" in errors[0].message
    assert "2 erreurs" in events[-1].message


def test_worker_cancellation_is_logged_as_warning(tmp_path):
    rows = make_rows(tmp_path, 5)
    box = {}

    class Cancelling(ProviderScraper):
        def search(self, name):
            box["w"].cancel()
            return super().search(name)

    worker = UpdateWorker(
        Cancelling(), CacheManager(str(tmp_path / "c.json")), rows,
        official_checker=official_ok, max_parallel=1,
    )
    box["w"] = worker
    events = collect(worker)

    worker.run()

    warns = [e for e in events if e.level == "WARN" and "Annulé" in e.message]
    assert len(warns) == 1 and "/5" in warns[0].message


def test_worker_log_does_not_replace_progress_messages(tmp_path):
    rows = make_rows(tmp_path, 1)
    worker = UpdateWorker(
        ProviderScraper(), CacheManager(str(tmp_path / "c.json")), rows,
        official_checker=official_ok, max_parallel=1,
    )
    progress = []
    worker.progress.connect(lambda m, *rest: progress.append(m))

    worker.run()

    assert progress[0] == "Préparation des sources…"
    assert progress[1] == "[1/1] App00 : vérification"
    assert progress[-1] == "Vérification terminée"
