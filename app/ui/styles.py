"""Feuille de style de l'application, dérivée du thème centralisé."""

from app.ui import theme as t


def app_stylesheet() -> str:
    """QSS global : thème clair, bordures fines, rayons harmonisés."""
    return f"""
    QWidget {{
        font-size: {t.FONT_BODY_PX}px;
        color: {t.TEXT_PRIMARY};
        background: transparent;
    }}

    QMainWindow {{
        background: {t.BG_BASE};
    }}

    QDialog, QMessageBox {{
        background: {t.BG_SURFACE};
    }}

    QLabel {{
        background: transparent;
    }}

    QLabel#app_title {{
        font-size: {t.FONT_WINDOW_TITLE_PX}px;
        font-weight: 600;
        color: {t.TEXT_PRIMARY};
    }}

    QLabel#dialog_title {{
        font-size: {t.FONT_TITLE_PX + 2}px;
        font-weight: 600;
    }}

    QLabel#muted {{
        color: {t.TEXT_SECONDARY};
        font-size: {t.FONT_SECONDARY_PX}px;
    }}

    QLabel#field_error {{
        color: {t.DANGER};
        font-size: {t.FONT_SECONDARY_PX}px;
    }}

    QLabel#empty_state {{
        color: {t.TEXT_SECONDARY};
        font-size: {t.FONT_TITLE_PX + 2}px;
        background: transparent;
    }}

    QLabel#badge {{
        color: {t.TEXT_SECONDARY};
        background: {t.BG_HOVER};
        border-radius: {t.RADIUS_SM}px;
        padding: 1px {t.SPACE_SM}px;
        font-size: {t.FONT_HEADER_PX}px;
    }}

    QLineEdit, QPlainTextEdit, QTextEdit, QListWidget, QTableWidget {{
        background: {t.BG_RAISED};
        border: 1px solid {t.BORDER_STRONG};
        border-radius: {t.RADIUS_MD}px;
        selection-background-color: {t.ACCENT_TINT};
        selection-color: {t.TEXT_PRIMARY};
    }}

    QLineEdit {{
        padding: 4px 10px;
        min-height: 20px;
    }}

    QLineEdit#search {{
        padding: 8px 14px;
        min-height: 20px;
    }}

    QLineEdit:focus, QPlainTextEdit:focus {{
        border-color: {t.ACCENT};
    }}

    QPushButton, QToolButton {{
        background: {t.BG_RAISED};
        border: 1px solid {t.BORDER_STRONG};
        border-radius: {t.RADIUS_MD}px;
        padding: 7px 14px;
        color: {t.TEXT_PRIMARY};
    }}

    QToolButton {{
        padding: 7px 10px;
    }}

    QPushButton[iconButton="true"], QToolButton[iconButton="true"] {{
        background: transparent;
        border: 1px solid {t.BORDER_STRONG};
        border-radius: {t.RADIUS_MD}px;
        padding: 0;
    }}

    QPushButton[iconButton="true"]:hover, QToolButton[iconButton="true"]:hover {{
        background: {t.BG_HOVER};
    }}

    QPushButton[iconButton="true"]:focus, QToolButton[iconButton="true"]:focus {{
        border-color: {t.ACCENT};
    }}

    QPushButton[iconButton="true"]:pressed, QToolButton[iconButton="true"]:pressed,
    QPushButton[iconButton="true"]:checked, QToolButton[iconButton="true"]:checked {{
        background: {t.ACCENT_TINT};
        border-color: {t.ACCENT_TINT};
    }}

    QPushButton[iconButton="true"]:disabled, QToolButton[iconButton="true"]:disabled {{
        background: transparent;
        border-color: {t.SEPARATOR};
    }}

    QPushButton:hover, QToolButton:hover {{
        background: {t.BG_HOVER};
    }}

    QPushButton:pressed, QToolButton:pressed {{
        background: {t.SEPARATOR};
    }}

    QPushButton:disabled, QToolButton:disabled {{
        color: {t.TEXT_MUTED};
        border-color: {t.SEPARATOR};
        background: {t.BG_BASE};
    }}

    QPushButton:focus, QToolButton:focus {{
        border-color: {t.ACCENT};
    }}

    QPushButton:checked, QToolButton:checked {{
        background: {t.BG_SELECTION};
        border-color: {t.ACCENT};
        color: {t.ACCENT_STRONG};
    }}

    QPushButton#primary {{
        background: {t.ACCENT};
        border-color: {t.ACCENT};
        color: {t.ACCENT_FG};
        font-weight: 600;
    }}

    QPushButton#primary:hover {{
        background: {t.ACCENT_STRONG};
        border-color: {t.ACCENT_STRONG};
    }}

    QPushButton#primary:disabled {{
        background: {t.ACCENT_TINT};
        border-color: {t.ACCENT_TINT};
        color: {t.TEXT_MUTED};
    }}

    QPushButton#danger {{
        color: {t.DANGER};
    }}

    QPushButton#link {{
        border: none;
        background: transparent;
        color: {t.ACCENT_STRONG};
        padding: 4px 2px;
    }}

    QPushButton#link:hover {{
        text-decoration: underline;
        background: transparent;
    }}

    QPushButton#add_block {{
        border: 1px dashed {t.BORDER_STRONG};
        border-radius: {t.RADIUS_MD}px;
        background: transparent;
        color: {t.TEXT_SECONDARY};
        min-height: 48px;
    }}

    QPushButton#add_block:hover, QPushButton#add_block:focus {{
        border-color: {t.ACCENT};
        background: {t.BG_SELECTION};
        color: {t.ACCENT_STRONG};
    }}

    QFrame#segmented {{
        background: {t.BG_RAISED};
        border: 1px solid {t.BORDER_STRONG};
        border-radius: {t.RADIUS_MD}px;
    }}

    QFrame#segment_sep {{
        background: {t.BORDER_STRONG};
        border: none;
    }}

    QFrame#segmented QPushButton {{
        background: transparent;
        border: none;
        outline: none;
        padding: 0 {t.SPACE_LG}px;
        border-radius: 0;
    }}

    QFrame#segmented QPushButton#segment_left {{
        border-top-left-radius: {t.RADIUS_SM}px;
        border-bottom-left-radius: {t.RADIUS_SM}px;
    }}

    QFrame#segmented QPushButton#segment_right {{
        border-top-right-radius: {t.RADIUS_SM}px;
        border-bottom-right-radius: {t.RADIUS_SM}px;
    }}

    QFrame#segmented QPushButton:hover, QFrame#segmented QPushButton:focus {{
        background: {t.BG_HOVER};
        border: none;
    }}

    QFrame#segmented QPushButton:checked {{
        background: {t.BG_SELECTION};
        color: {t.ACCENT_STRONG};
        border: none;
    }}

    QFrame#segmented QPushButton:checked:hover,
    QFrame#segmented QPushButton:checked:focus {{
        background: {t.ACCENT_TINT};
        border: none;
    }}

    QWidget#log_titlebar {{
        background: {t.BG_SURFACE};
        border-left: 1px solid {t.BORDER};
        border-bottom: 1px solid {t.BORDER};
    }}

    QLabel#log_title {{
        color: {t.TEXT_SECONDARY};
        font-size: {t.FONT_SECONDARY_PX}px;
        font-weight: 600;
    }}

    QFrame#source_card {{
        background: {t.BG_SURFACE};
        border: 1px solid {t.BORDER};
        border-radius: {t.RADIUS_MD}px;
    }}

    QFrame#source_card[dim="true"] QLabel {{
        color: {t.TEXT_MUTED};
    }}

    QScrollArea {{
        border: none;
        background: transparent;
    }}

    QMenu {{
        background: {t.BG_SURFACE};
        border: 1px solid {t.BORDER};
        border-radius: {t.RADIUS_MD}px;
        padding: {t.SPACE_XS}px;
    }}

    QMenu::item {{
        padding: 7px 20px;
        border-radius: {t.RADIUS_SM}px;
        color: {t.TEXT_PRIMARY};
    }}

    QMenu::item:selected {{
        background: {t.BG_SELECTION};
        color: {t.ACCENT_STRONG};
    }}

    QMenu::item:disabled {{
        color: {t.TEXT_MUTED};
    }}

    QMenu::separator {{
        height: 1px;
        background: {t.SEPARATOR};
        margin: 6px 8px;
    }}

    QTableView {{
        background: {t.BG_SURFACE};
        border: 1px solid {t.BORDER};
        gridline-color: {t.SEPARATOR};
        selection-background-color: {t.BG_SELECTION};
        selection-color: {t.TEXT_PRIMARY};
    }}

    QTableView::item {{
        padding: {t.SPACE_SM}px;
    }}

    QTableView::item:selected {{
        background: {t.BG_SELECTION};
    }}

    QHeaderView {{
        background: {t.BG_SURFACE};
    }}

    QHeaderView::section {{
        background: {t.BG_SURFACE};
        color: {t.TEXT_SECONDARY};
        border: none;
        border-bottom: 1px solid {t.BORDER};
        padding: 12px {t.SPACE_MD}px;
        font-size: {t.FONT_HEADER_PX}px;
        font-weight: 600;
    }}

    QProgressBar {{
        background: {t.PROGRESS_TRACK};
        border: none;
        border-radius: {t.RADIUS_SM // 2}px;
        min-height: 6px;
        max-height: 6px;
    }}

    QProgressBar::chunk {{
        background: {t.PROGRESS_FILL};
        border-radius: {t.RADIUS_SM // 2}px;
    }}

    QToolTip {{
        background: {t.TEXT_PRIMARY};
        color: {t.BG_SURFACE};
        border: none;
        border-radius: {t.RADIUS_SM}px;
        padding: 6px 8px;
    }}

    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 0;
    }}

    QScrollBar::handle:vertical {{
        background: {t.BORDER_STRONG};
        min-height: 28px;
        border-radius: 4px;
    }}

    QScrollBar::handle:vertical:hover {{
        background: {t.TEXT_MUTED};
    }}

    QScrollBar:horizontal {{
        background: transparent;
        height: 8px;
        margin: 0;
    }}

    QScrollBar::handle:horizontal {{
        background: {t.BORDER_STRONG};
        min-width: 28px;
        border-radius: 4px;
    }}

    QScrollBar::add-line, QScrollBar::sub-line {{
        height: 0;
        width: 0;
    }}

    QScrollBar::add-page, QScrollBar::sub-page {{
        background: transparent;
    }}

    QDockWidget {{
        color: {t.TEXT_SECONDARY};
    }}

    QDockWidget::title {{
        background: {t.BG_BASE};
        padding: {t.SPACE_SM}px;
    }}

    QSplitter::handle {{
        background: {t.SEPARATOR};
    }}
    """


def light_clean_table_style() -> str:
    """Conserve l'API historique : alias de `app_stylesheet`."""
    return app_stylesheet()
