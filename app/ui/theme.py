"""Thème clair centralisé : palette, états, typographie, rayons, espacements.

Style épuré « startup » (Linear / Vercel / Stripe) : surfaces blanches sur
fond gris très clair, bordures fines, un seul accent indigo. L'indigo a été
préféré à un orange : il reste neutre face aux couleurs d'état (orange et
rouge sont réservés aux avertissements et aux erreurs) et le texte blanc
dessus atteint 6:1.

Les contrastes texte/fond respectent WCAG AA (>= 4.5:1). Toute couleur de
l'interface doit venir d'ici : aucun hexadécimal en dur ailleurs.
"""

# Fonds
BG_BASE = "#FAFAFA"        # fenêtre
BG_SURFACE = "#FFFFFF"     # cartes, tableau, popins
BG_RAISED = "#FFFFFF"      # boutons, champs
BG_ROW_ALT = "#F8FAFC"
BG_HOVER = "#F4F4F5"       # survol discret
BG_SELECTION = "#EEF2FF"   # accent très clair

# Texte
TEXT_PRIMARY = "#0F172A"
TEXT_SECONDARY = "#475569"
TEXT_MUTED = "#5B6577"

# Accent et séparateurs
ACCENT = "#4F46E5"
ACCENT_STRONG = "#4338CA"
ACCENT_TINT = "#E0E7FF"
ACCENT_FG = "#FFFFFF"      # texte sur ACCENT
WARNING = "#B45309"
SUCCESS = "#047857"
DANGER = "#B91C1C"
SEPARATOR = "#E5E7EB"
BORDER = "#E5E7EB"
BORDER_STRONG = "#D1D5DB"

# Téléchargement (bouton de la colonne torrent)
DOWNLOAD_BG = "#EEF2FF"
DOWNLOAD_FG = "#4F46E5"

# Icônes d'applications / de sources : pastille de repli
PLACEHOLDER_BG = "#EEF2FF"
PLACEHOLDER_FG = "#4338CA"

STATE_STYLES = {
    "available": {
        "label": "MAJ disponible",
        "fg": "#3730A3",
        "bg": "#E0E7FF",
        "icon": "↑",
    },
    "current": {
        "label": "À jour",
        "fg": "#065F46",
        "bg": "#D1FAE5",
        "icon": "✓",
    },
    "not_found": {
        "label": "Introuvable",
        "fg": "#475569",
        "bg": "#F1F5F9",
        "icon": "—",
    },
    "error": {
        "label": "Erreur",
        "fg": "#991B1B",
        "bg": "#FEE2E2",
        "icon": "!",
    },
    "pending": {
        "label": "Non vérifié",
        "fg": "#5B6577",
        "bg": "#F4F4F5",
        "icon": "…",
    },
    "unconfirmed": {
        "label": "À confirmer",
        "fg": "#92400E",
        "bg": "#FEF3C7",
        "icon": "?",
    },
}

# Typographie (px)
FONT_WINDOW_TITLE_PX = 22
FONT_TITLE_PX = 14
FONT_BODY_PX = 13
FONT_SECONDARY_PX = 12
FONT_HEADER_PX = 11

# Rayons (px) : seules valeurs autorisées pour les angles arrondis
RADIUS_SM = 6
RADIUS_MD = 8
RADIUS_LG = 12

# Espacements (px)
SPACE_XS = 4
SPACE_SM = 8
SPACE_MD = 12
SPACE_LG = 16
SPACE_XL = 24

# Géométrie du tableau : source unique des hauteurs de ligne
ROW_HEIGHT = 72
COMPACT_ROW_HEIGHT = 56
# Grille de la vue compacte : largeurs des colonnes fixes (le nom prend le reste)
COMPACT_COL_INSTALLED = 104
COMPACT_COL_AVAILABLE = 112
COMPACT_COL_SOURCE = 280
# Largeurs minimales quand la fenêtre se rétrécit (puis élision du texte)
COMPACT_NAME_MIN = 160
COMPACT_MIN_INSTALLED = 60
COMPACT_MIN_AVAILABLE = 68
COMPACT_MIN_SOURCE = 96
COMPACT_MIN_HIDE = 96
BADGE_HEIGHT = 28
APP_ICON_SIZE = 32
# Boutons icônes : un seul glyphe (ICON_SIZE) et un seul carré (36 px, la
# hauteur de tous les contrôles de la barre du haut). La barre de titre du
# journal, plus fine, utilise 28 px avec le même glyphe de 20 px.
ICON_SIZE = 20
ICON_BUTTON_SIZE = 36
ICON_BUTTON_SIZE_DOCK = 28
CONTROL_HEIGHT = ICON_BUTTON_SIZE
# Journal des opérations (panneau latéral)
LOG_PANEL_WIDTH = 520
LOG_PANEL_MIN_WIDTH = 380
FONT_MONO_FAMILIES = ("SF Mono", "Menlo", "Monaco")
FONT_LOG_PX = 12
FAVICON_SIZE = 20
FIELD_HEIGHT = 30
FORM_WIDTH = 460
