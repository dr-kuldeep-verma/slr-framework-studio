"""One place that decides how the application looks.

Two reasons this is a module rather than stylesheets scattered through the
pages. The first is consistency: before it existed, the same grey was
written out as a hex code in forty places, so changing it meant finding all
forty. The second is Windows dark mode. Qt follows the system theme, and a
light stylesheet applied over a dark palette produces grey text on a grey
background in exactly the places the stylesheet does not mention. Setting
the palette and the stylesheet together, from one set of colours, is what
stops that.

The colours are deliberately quiet. This is a tool somebody reads
screenfuls of titles and abstracts in for days at a time, so the page is
near-white, the text is near-black, and the one saturated colour is spent
on the thing the reviewer is meant to press next. Red and amber are
reserved for a decision that needs attention, which means nothing else may
use them.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QFont, QPalette

__all__ = ["COLOURS", "STYLESHEET", "apply_theme", "app_icon"]

COLOURS = {
    # Greys, accent and status colours follow the Astryx design tokens
    # (Meta, MIT licence), with its translucent ones worked out on white.
    "window": "#f1f4f7",      # behind everything
    "surface": "#ffffff",     # cards, tables, inputs
    "sunken": "#f3f6f7",      # hover, disabled inputs
    "border": "#e6ebee",      # hairlines
    "border_strong": "#ccd3db",
    "border_control": "#a4b0bc",  # the edge of a field
    # Text.
    "text": "#0a1317",
    "muted": "#445564",       # explanatory prose, secondary columns
    "placeholder": "#64737f",
    "faint": "#8794a1",       # disabled
    # The accent, spent only on the next action.
    "accent": "#0064e0",
    "accent_hover": "#0059c8",
    "accent_pressed": "#004dad",
    "accent_wash": "#e3f0ff",  # selected rows, selected nav item
    "accent_text": "#0457bf",  # accent used as text on the wash
    # Reserved for a decision that needs attention.
    "warning": "#7a5200",
    "warning_wash": "#fcf3dc",
    "danger": "#aa071e",
    # A finished section.
    "success": "#0d7a24",
}

#: Forward slashes on every system: Qt's stylesheets read nothing else.
_CHEVRON = (Path(__file__).resolve().parent.parent
            / "resources" / "icons" / "chevron-down.png").as_posix()

#: Applied to the whole application. Qt's stylesheet dialect is CSS-like but
#: not CSS: no variables, no shorthand for transitions, and a selector that
#: does not match is silently ignored, so everything here is spelled out.
STYLESHEET = """
/* No blanket `QWidget {{ background }}` rule. The palette already sets the
   window colour, and a stylesheet rule that matches every widget also
   matches every QLabel, which Qt then paints opaque: the result was a grey
   rectangle behind each form label on a white card, and a band across the
   header. Backgrounds are set on the containers that need one. */

QMainWindow, QDialog {{ background: {window}; }}
QLabel {{ background: transparent; }}

QToolTip {{
    background: {text};
    color: {surface};
    border: none;
    padding: 6px 8px;
}}

/* -- the window frame ------------------------------------------------- */

QMenuBar {{
    background: {surface};
    border-bottom: 1px solid {border};
    padding: 4px 8px;
}}
QMenuBar::item {{
    padding: 4px 8px;
    border-radius: 4px;
}}
QMenuBar::item:selected {{ background: {accent_wash}; color: {accent_text}; }}

QMenu {{
    background: {surface};
    border: 1px solid {border};
    padding: 4px;
}}
QMenu::item {{ padding: 8px 24px; border-radius: 4px; }}
QMenu::item:selected {{ background: {accent_wash}; color: {accent_text}; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 4px 8px; }}

QStatusBar {{
    background: {surface};
    border-top: 1px solid {border};
    color: {muted};
}}
QStatusBar::item {{ border: none; }}

/* The stage navigator. Items are tall enough to hit without aiming, and
   the selected one is filled rather than outlined, because an outline on a
   list of eleven reads as a table. */
#nav {{
    background: {window};
    border: none;
    border-right: 1px solid {border};
    outline: none;
    padding: 12px 8px;
}}
#nav::item {{
    padding: 6px 8px;
    min-height: 24px;
    margin: 1px 0;
    border-radius: 8px;
    color: {text};
}}
#nav::item:hover {{ background: {sunken}; }}
#nav::item:selected {{ background: {accent_wash}; color: {accent_text}; }}
#nav::item:disabled {{ color: {faint}; }}

/* The strip above the stage: what this page is, then what it is for. */
#headerBar {{ background: {surface}; }}
#headerTitle {{
    font-size: 15pt;
    font-weight: 600;
    color: {text};
}}
#headerSubtitle {{ color: {muted}; }}

/* The next step for this review, under the header on every page. */
#nextStepBar {{
    background: {surface};
    border-bottom: 1px solid {border};
}}
#nextStepText {{ color: {text}; }}

/* Under every page: is this section finished, and the way on. */
#sectionBar {{
    background: {surface};
    border-top: 1px solid {border};
}}
#sectionText {{ color: {text}; }}

#pageScroll, #pageScroll > QWidget > QWidget, #pageContent {{
    background: {window};
}}

/* -- headings and prose ------------------------------------------------ */

#sectionLabel {{ font-weight: 600; color: {text}; }}
#hintLabel {{ color: {muted}; }}
#emptyText {{ color: {placeholder}; }}
#blockerLabel {{
    background: {warning_wash};
    border: 1px solid #ecd9a8;
    border-radius: 8px;
    padding: 12px 16px;
    color: {warning};
}}

/* -- cards ------------------------------------------------------------- */

/* Every QGroupBox is a card. The ones with no title are pure containers,
   which is why the title styling has to survive an empty string. */
QGroupBox {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
    margin-top: 8px;
    padding: 16px;
    font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    padding: 0 4px;
    color: {muted};
    background: transparent;
}}

QFrame[frameShape="4"], QFrame[frameShape="5"] {{   /* HLine, VLine */
    background: {border};
    border: none;
    max-height: 1px;
}}

/* -- controls ---------------------------------------------------------- */

QPushButton {{
    background: {surface};
    border: 1px solid {border_strong};
    border-radius: 8px;
    padding: 6px 12px;
    color: {text};
    min-height: 18px;
}}
QPushButton:hover {{ background: {sunken}; }}
QPushButton:pressed {{ background: {border}; }}
QPushButton:disabled {{
    background: {sunken};
    color: {faint};
    border-color: {border};
}}
QPushButton:focus {{ border-color: {accent}; }}

/* Used now and then: exports, second coding, skipping a step. Still there to
   be found, without competing with the action the page is about. */
QPushButton[quiet="true"] {{ background: transparent; border-color: transparent; color: {muted}; }}
QPushButton[quiet="true"]:hover {{ background: {border}; color: {text}; }}
QPushButton[quiet="true"]:pressed {{ background: {border_strong}; }}
QPushButton[quiet="true"]:disabled {{ color: {faint}; }}
QPushButton[quiet="true"]:focus {{ border-color: {accent}; }}

QToolButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 4px 8px;
    color: {muted};
    font-weight: 600;
}}
QToolButton:hover {{ background: {sunken}; color: {text}; }}
QToolButton:focus {{ border-color: {accent}; }}

/* The one action a page wants next. At most one per card: a page where
   everything is emphasised is a page where nothing is. */
QPushButton#primary {{
    background: {accent};
    border: 1px solid {accent};
    color: #ffffff;
    font-weight: 600;
}}
QPushButton#primary:hover {{ background: {accent_hover}; border-color: {accent_hover}; }}
QPushButton#primary:pressed {{ background: {accent_pressed}; }}
QPushButton[lit="true"] {{ background: {accent_wash}; border-color: {accent}; color: {accent_text}; }}
QPushButton#primary[lit="true"] {{ background: {accent_pressed}; border-color: {accent_wash}; color: #ffffff; }}
QPushButton#primary:disabled {{
    background: {sunken};
    border-color: {border};
    color: {faint};
}}

QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {surface};
    border: 1px solid {border_control};
    border-radius: 8px;
    padding: 6px 8px;
    selection-background-color: {accent_text};
    selection-color: #ffffff;
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus,
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border: 1px solid {accent};
}}
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled,
QSpinBox:disabled, QComboBox:disabled {{
    background: {sunken};
    color: {faint};
}}
QPlainTextEdit, QTextEdit {{ padding: 8px; }}

/* Something to read, not a field to fill in, so a lighter edge. */
QTextBrowser {{ border: 1px solid {border_strong}; }}
QTextBrowser:focus {{ border: 1px solid {accent}; }}

/* Restyling the input box leaves Fusion's spin buttons drawn against the
   old metrics: two slivers overlapping the border. Given a size and a
   background of their own they come back as a pair of arrows. */
QSpinBox, QDoubleSpinBox {{ padding-right: 20px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    width: 18px;
    background: transparent;
    border: none;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-position: top right; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-position: bottom right;
}}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {sunken};
}}

/* The arrows themselves are left to the style to draw. Built out of CSS
   borders, as the usual recipe has it, Qt rendered them as small dark
   squares in the corner of every year field and every dropdown. Fusion's
   own arrows are the right shape, and inherit the palette. */

/* The dropdown's arrow is a picture: without one Qt draws none at all once
   the button is restyled, and Fusion's own sits in a square grey notch. */
QComboBox {{ padding-right: 28px; min-height: 18px; }}
QComboBox::drop-down {{ border: none; width: 28px; }}
QComboBox::down-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{
    background: {surface};
    border: 1px solid {border};
    selection-background-color: {accent_wash};
    selection-color: {accent_text};
    padding: 4px;
    outline: none;
}}

/* Checkboxes and radio buttons are not styled here AT ALL, deliberately.
   Qt renders a widget through the stylesheet engine as soon as any rule
   matches it, including one that only sets spacing, and that engine has
   no indicator to draw unless one is given: the result was a radio button
   with no circle and a checkbox with no box. Written out as CSS borders
   instead, the checked radio came out square, because a thick border on a
   16px subcontrol loses its corner radius. Fusion draws both correctly and
   takes its colour from the palette, which is set above. */

QProgressBar {{
    background: {sunken};
    border: none;
    border-radius: 4px;
    min-height: 24px;
    text-align: center;
    font-weight: 600;
    color: {text};
}}
/* Pale, because the text is drawn across it and has to stay readable. */
QProgressBar::chunk {{ background: #a8cdfb; border-radius: 4px; }}

/* -- notices over the top of a window ---------------------------------- */

QFrame#notice {{ background: {surface}; border: 1px solid {accent}; border-radius: 12px; }}
QFrame#notice[kind="lost"] {{ background: {warning_wash}; border-color: {warning}; }}
QFrame#notice[kind="back"] {{ border-color: {success}; }}
QLabel#noticeText {{ font-weight: 600; background: transparent; }}
QFrame#notice[kind="lost"] QLabel#noticeText {{ color: {warning}; }}
QFrame#notice[kind="back"] QLabel#noticeText {{ color: {success}; }}
QLabel#offlineLabel {{ color: {warning}; font-weight: 600; }}

/* -- tables ------------------------------------------------------------ */

/* A line under each row and none between columns. A table of titles and
   decisions is read along its rows, and vertical rules cut them up. */
QTableWidget, QTableView {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
    gridline-color: transparent;
    outline: none;
    selection-background-color: {accent_wash};
    selection-color: {text};
}}
QTableWidget::item, QTableView::item {{
    padding: 8px;
    border: none;
    border-bottom: 1px solid {border};
}}
QTableWidget::item:selected, QTableView::item:selected {{
    background: {accent_wash};
    color: {text};
}}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{
    background: {surface};
    color: {muted};
    border: none;
    border-bottom: 1px solid {border};
    padding: 8px;
    font-weight: 600;
}}
QHeaderView::section:first {{ border-top-left-radius: 12px; }}
QHeaderView::section:last {{ border-top-right-radius: 12px; }}
QTableCornerButton::section {{ background: {surface}; border: none; }}

QListWidget, QTreeWidget {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
    outline: none;
    padding: 4px;
}}
QListWidget::item, QTreeWidget::item {{ padding: 8px; border-radius: 8px; }}
QListWidget::item:selected, QTreeWidget::item:selected {{
    background: {accent_wash};
    color: {accent_text};
}}

QTabWidget::pane {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
    top: -1px;
}}
QTabBar::tab {{
    background: transparent;
    border: none;
    padding: 8px 12px;
    margin-right: 4px;
    color: {muted};
}}
QTabBar::tab:selected {{
    color: {accent_text};
    border-bottom: 2px solid {accent};
    font-weight: 600;
}}
QTabBar::tab:hover:!selected {{ color: {text}; }}

QSplitter::handle {{ background: {border}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}

/* -- scrollbars -------------------------------------------------------- */

/* Visible without being loud. These pages are taller than the window, so
   the bar is also the only indication that there is more below. */
QScrollBar:vertical {{
    background: transparent;
    width: 12px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {border_strong};
    border-radius: 4px;
    min-height: 32px;
}}
QScrollBar::handle:vertical:hover {{ background: {muted}; }}
QScrollBar:horizontal {{
    background: transparent;
    height: 12px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {border_strong};
    border-radius: 4px;
    min-width: 32px;
}}
QScrollBar::handle:horizontal:hover {{ background: {muted}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; border: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* -- dialogs ----------------------------------------------------------- */

QDialog {{ background: {window}; }}
QDialogButtonBox QPushButton {{ min-width: 84px; }}
""".format(**COLOURS, chevron=_CHEVRON)


def _palette() -> QPalette:
    """A light palette, stated rather than inherited.

    Qt takes the window and text colours from the system theme, so on a
    machine set to dark mode the widgets this stylesheet does not name --
    a message box, a file dialog, the text cursor -- come out dark while
    everything around them is light.
    """
    c = {key: QColor(value) for key, value in COLOURS.items()}
    palette = QPalette()
    for group in (
        QPalette.ColorGroup.Active,
        QPalette.ColorGroup.Inactive,
        QPalette.ColorGroup.Normal,
    ):
        palette.setColor(group, QPalette.ColorRole.Window, c["window"])
        palette.setColor(group, QPalette.ColorRole.WindowText, c["text"])
        palette.setColor(group, QPalette.ColorRole.Base, c["surface"])
        palette.setColor(group, QPalette.ColorRole.AlternateBase, c["sunken"])
        palette.setColor(group, QPalette.ColorRole.Text, c["text"])
        palette.setColor(group, QPalette.ColorRole.PlaceholderText, c["placeholder"])
        palette.setColor(group, QPalette.ColorRole.Button, c["surface"])
        palette.setColor(group, QPalette.ColorRole.ButtonText, c["text"])
        palette.setColor(group, QPalette.ColorRole.Highlight, c["accent"])
        palette.setColor(group, QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
        palette.setColor(group, QPalette.ColorRole.ToolTipBase, c["text"])
        palette.setColor(group, QPalette.ColorRole.ToolTipText, c["surface"])
        palette.setColor(group, QPalette.ColorRole.Link, c["accent"])

    disabled = QPalette.ColorGroup.Disabled
    palette.setColor(disabled, QPalette.ColorRole.WindowText, c["faint"])
    palette.setColor(disabled, QPalette.ColorRole.Text, c["faint"])
    palette.setColor(disabled, QPalette.ColorRole.ButtonText, c["faint"])
    palette.setColor(disabled, QPalette.ColorRole.Base, c["sunken"])
    palette.setColor(disabled, QPalette.ColorRole.Button, c["sunken"])
    palette.setColor(disabled, QPalette.ColorRole.Window, c["window"])
    return palette


def _font() -> QFont:
    """The first of these the machine has.

    Named rather than left to Qt's default because the default on Windows
    is still a 9pt face chosen for 96 DPI screens, and these pages are
    mostly prose: titles, abstracts, definitions, quotations.
    """
    for family in ("Segoe UI Variable Text", "Segoe UI", "Inter", "Noto Sans"):
        font = QFont(family, 10)
        if font.exactMatch() or family == "Noto Sans":
            font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
            return font
    font = QFont()
    font.setPointSize(10)
    return font


def apply_theme(app) -> None:
    """Install the palette, the font and the stylesheet on *app*.

    The high-DPI rounding policy is not set here: it has to be set before
    the application object exists, so it lives in the entry point.
    """
    app.setStyle("Fusion")
    app.setPalette(_palette())
    app.setFont(_font())
    app.setStyleSheet(STYLESHEET)


def app_icon():
    """The application's icon, at every size it was drawn for.

    Small sizes are a simplified drawing, not a shrunken large one, so each
    is added separately and Qt picks the closest.
    """
    from PySide6.QtGui import QIcon

    icon = QIcon()
    folder = Path(__file__).resolve().parent.parent / "resources" / "icons"
    for size in (16, 24, 32, 48, 64, 128, 256):
        path = folder / f"app-icon-{size}.png"
        if path.is_file():
            icon.addFile(str(path))
    return icon
