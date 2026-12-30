"""Dragut workspace palettes shared by the editor, terminal and Qt controls."""
from string import Template

_FIELDS = "bg panel active edge text muted accent ink keyword number string comment".split()
THEMES = {
    name: dict(zip(_FIELDS, ("#" + rgb for rgb in values.split())))
    for name, values in {
        "Midnight": "0C121D 121C2A 1C3044 2B4058 DEE9FA 98ADC7 4DDECA 081B20 BDABFF FFC58F 7CE2A8 94A9BE",
        "Arctic": "FCFDFE F1F4F8 E6EEFF D7DFEA 162941 536582 2459D3 FFFFFF 653EC5 A43D13 087055 536F75",
        "Carbon": "17181A 222325 392C22 414348 F6F3EC B9B6B4 FFAD61 24170C 8ACBFF FFC080 A4D7A5 ABAEA9",
    }.items()
}

_STYLE = Template("""
QMainWindow, QDialog, QMessageBox, QWidget#workspace {background:$panel; color:$text}
QLabel, QCheckBox, QStatusBar, QGroupBox {color:$text; font: 10pt "Segoe UI"}
QLabel#notice {color:$muted}
QMenuBar, QMenu, QComboBox QAbstractItemView, QListWidget {
    background:$panel; color:$text; selection-background-color:$active; selection-color:$accent
}
QMenuBar::item {padding:6px 11px}
QMenu::item {padding:6px 26px}
QMenuBar::item:selected, QMenu::item:selected, QListWidget::item:selected {background:$active; color:$accent}
QMenu {border:1px solid $edge}
QPlainTextEdit, QTextEdit, QLineEdit, QComboBox {
    color:$text; background:$bg; border:1px solid $edge;
    selection-color:$ink; selection-background-color:$accent
}
QLineEdit, QComboBox {padding:4px 5px; min-height:19px; border-radius:5px}
QLineEdit:focus, QComboBox:focus {border-color:$accent}
QPushButton, QToolButton {
    background:$panel; color:$text; border:1px solid $edge; border-radius:6px;
    padding:5px 8px; min-height:18px; font: 600 9pt "Segoe UI"
}
QToolButton {padding:5px}
QPushButton:hover, QToolButton:hover, QPushButton:focus {color:$accent; background:$active; border-color:$accent}
QPushButton#primary, QToolButton#primary, QPushButton:pressed, QToolButton:pressed {
    background:$accent; color:$ink; border-color:$accent
}
QPushButton#primary:hover, QToolButton#primary:hover {border-color:$text}
QPushButton:disabled, QToolButton:disabled, QComboBox:disabled, QLineEdit:disabled, QCheckBox:disabled {
    color:$muted; background:$panel; border-color:$edge
}
QTabWidget::pane {border:0; background:$bg}
QTabBar::tab {background:$panel; color:$muted; padding:8px 13px; border-top:2px solid transparent}
QTabBar::tab:selected {background:$bg; color:$text; border-top-color:$accent}
QTabBar::tab:hover {color:$accent}
QSplitter::handle {background:$edge}
QSplitter::handle:hover {background:$accent}
QListWidget {border:0}
QListWidget::item {padding:8px; border-radius:5px}
QProgressBar {background:$active; color:$text; border:0; border-radius:4px; text-align:center}
QProgressBar::chunk {background:$edge; border-radius:4px}
QStatusBar {background:$panel; color:$muted}
QStatusBar::item {border:none}
QScrollBar:vertical {background:$bg; width:11px}
QScrollBar:horizontal {background:$bg; height:11px}
QScrollBar::handle {background:$edge; min-height:22px; min-width:22px; border-radius:4px}
QScrollBar::handle:hover {background:$muted}
QScrollBar::add-line, QScrollBar::sub-line {width:0; height:0}
QScrollBar::add-page, QScrollBar::sub-page {background:transparent}
""")


def stylesheet(name):
    return _STYLE.substitute(THEMES[name])
