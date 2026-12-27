"""Dialogs shared across stages."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..ai import keys
from ..ai.providers import PROVIDERS
from ..ai.settings import ModelSettings, provider_from_settings
from .scrolling import make_scrollable

__all__ = [
    "ModelSettingsDialog",
    "ProtocolDialog",
    "CostDialog",
    "ExtractionGuideDialog",
    "FrameworkDialog",
    "NewCodesDialog",
    "confirm_cost",
]


class FrameworkDialog(QDialog):
    """Define a question framework the application does not know.

    The stages are not optional, and the dialog says why rather than just
    refusing: they are written into the protocol, and they are what makes a
    framework from the reviewer's own field more than a name.
    """

    def __init__(self, project, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project = project
        self.setWindowTitle("Define a question framework")
        self.setMinimumWidth(540)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        intro = QLabel(
            "A question framework is the shape your question and eligibility "
            "criteria are written in. Give it a name and its stages, in "
            "order. Both are written into your protocol."
        )
        intro.setWordWrap(True)
        intro.setObjectName("hintLabel")
        layout.addWidget(intro)

        form = QFormLayout()
        form.setLabelAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("For example: Resident response")
        self.stages_edit = QLineEdit()
        self.stages_edit.setPlaceholderText(
            "antecedent → appraisal → response   (arrows, commas or new lines)"
        )
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText(
            "Optional: where this framework comes from, so a reader can look it up"
        )
        form.addRow("Name", self.name_edit)
        form.addRow("Stages, in order", self.stages_edit)
        form.addRow("Source", self.note_edit)
        layout.addLayout(form)

        self.preview = QLabel("")
        self.preview.setWordWrap(True)
        self.preview.setObjectName("hintLabel")
        layout.addWidget(self.preview)
        self.stages_edit.textChanged.connect(self._update_preview)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        make_scrollable(self)

        self.created: str = ""

    def _update_preview(self) -> None:
        from ..core.frameworks import format_stages, parse_stages

        stages = parse_stages(self.stages_edit.text())
        if len(stages) < 2:
            self.preview.setText(
                "Write at least two stages, in order."
            )
            return
        self.preview.setText(
            f"{len(stages)} stages: {format_stages(stages)}."
        )

    def _accept(self) -> None:
        from ..core.frameworks import FrameworkError

        try:
            self.project.define_framework(
                self.name_edit.text(),
                self.stages_edit.text(),
                note=self.note_edit.text().strip(),
                actor=None,
            )
        except FrameworkError as exc:
            QMessageBox.warning(self, "Cannot define this framework", str(exc))
            return
        self.created = " ".join(self.name_edit.text().split())
        self.accept()


#: The three ways to pay for a model, in the order a new reviewer meets them.
CHOICE_LOCAL = "local"
CHOICE_PLAN = "plan"
CHOICE_API = "api"

_PRIVACY = {
    CHOICE_LOCAL: "Privacy: runs on this computer; nothing is sent anywhere.",
    CHOICE_PLAN: (
        "Privacy: records are sent to OpenAI under your ChatGPT account. "
        "Each request asks OpenAI not to keep it."
    ),
    CHOICE_API: "Privacy: records are sent to this provider.",
}


def _choice_for(provider: str) -> str:
    if provider == "ollama":
        return CHOICE_LOCAL
    spec = PROVIDERS.get(provider)
    if spec is not None and spec.group == "plan":
        return CHOICE_PLAN
    return CHOICE_API


#: Plans people ask about that other applications may not use. Said once,
#: plainly, so nobody goes looking for a way round it.
_PLANS_NOT_ALLOWED = (
    "Claude (Pro or Max), Google AI Pro or Ultra (Gemini) and GitHub Copilot "
    "plans are not offered: their terms forbid other applications from using "
    "them, and accounts have been suspended for it. Use an API key for those "
    "models instead (below, under Pay as you go)."
)


def _plan_specs() -> list:
    order = ["chatgpt_subscription", "ollama_cloud", "huggingface"]
    plans = [spec for spec in PROVIDERS.values() if spec.group == "plan"]
    return sorted(plans, key=lambda spec: order.index(spec.key) if spec.key in order else 99)


def _api_specs() -> list:
    specs = [spec for spec in PROVIDERS.values() if spec.group == "api" and spec.auth == "key"]
    # The catch-all endpoint goes last; the named services keep their order.
    return sorted(specs, key=lambda spec: spec.key == "openai_compatible")


def _muted(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet("color: #445564;")
    return label


class ModelSettingsDialog(QDialog):
    """Choose which model reads the records, in plain words.

    Three choices, each saying what it costs and where the records go:
    free on this computer (Ollama), the reviewer's ChatGPT subscription, or a
    pay-as-you-go API key. Everything else is under "More options".
    """

    _pull_progress = Signal(int, int, str)

    def __init__(self, settings: ModelSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Model settings")
        self.setMinimumWidth(620)
        self.resize(620, 600)
        self.settings = settings
        self._task = None
        self._stop_sign_in = False

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        title = QLabel("Which model should read your records?")
        font = title.font()
        font.setPointSize(font.pointSize() + 2)
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)
        layout.addWidget(_muted(
            "Every answer a model gives is logged and can be overridden, "
            "whichever you choose. You can change this later; the AI-use "
            "statement reports every model a review used."
        ))

        # -- the three choices ------------------------------------------
        self.choice_group = QButtonGroup(self)
        self.radio_local = QRadioButton("Free, on this computer (Ollama)")
        self.radio_plan = QRadioButton("A subscription plan I already pay for")
        self.radio_api = QRadioButton("Pay as you go, with an API key")
        blurbs = {
            self.radio_local: "No account and no cost. Slower, and smaller models "
            "make more mistakes, so check more of their decisions.",
            self.radio_plan: "ChatGPT (Go, Plus or Pro), Ollama Cloud, or "
            "Hugging Face PRO. No per-call charge: calls count against the "
            "plan's usage limits.",
            self.radio_api: "Claude, GPT, Gemini, Mistral, DeepSeek, Grok, "
            "OpenRouter and others, charged per token by the provider. The "
            "most capable models.",
        }
        for radio, choice in (
            (self.radio_local, CHOICE_LOCAL),
            (self.radio_plan, CHOICE_PLAN),
            (self.radio_api, CHOICE_API),
        ):
            radio.setProperty("choice", choice)
            self.choice_group.addButton(radio)
            radio_font = radio.font()
            radio_font.setBold(True)
            radio.setFont(radio_font)
            layout.addWidget(radio)
            blurb = _muted(blurbs[radio])
            blurb.setContentsMargins(24, 0, 0, 4)
            layout.addWidget(blurb)

        # One panel per choice; only the chosen one is shown. Plain show and
        # hide rather than a stacked widget, which does not pass the height
        # of wrapped text through and clipped the status lines.
        self.panels = [self._local_panel(), self._plan_panel(), self._api_panel()]
        panel_frame = QFrame()
        panel_frame.setObjectName("card")
        panel_frame.setFrameShape(QFrame.Shape.StyledPanel)
        frame_layout = QVBoxLayout(panel_frame)
        for panel in self.panels:
            frame_layout.addWidget(panel)
        layout.addWidget(panel_frame)

        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)

        # -- more options -----------------------------------------------
        self.more_button = QToolButton()
        self.more_button.setText("More options")
        self.more_button.setCheckable(True)
        self.more_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.more_button.setArrowType(Qt.ArrowType.RightArrow)
        self.more_button.toggled.connect(self._toggle_more)
        layout.addWidget(self.more_button)
        self.more = QWidget()
        more_layout = QVBoxLayout(self.more)
        more_layout.setContentsMargins(18, 0, 0, 0)
        self.cache_check = QCheckBox(
            "Reuse earlier answers for identical prompts (free, and keeps re-runs identical)"
        )
        self.cache_check.setChecked(settings.use_cache)
        more_layout.addWidget(self.cache_check)
        self.save_tokens_check = QCheckBox(
            "Send only the parts of each paper a step needs (uses far fewer tokens)"
        )
        self.save_tokens_check.setChecked(settings.save_tokens)
        self.save_tokens_check.setToolTip(
            "Leaves out the reference list and the literature review, and checks "
            "a report's directions in one call. Quotations are still checked "
            "against the whole paper. Untick to send whole papers."
        )
        more_layout.addWidget(self.save_tokens_check)
        self.offline_check = QCheckBox(
            "Use the built-in demonstration screener instead of a real model"
        )
        self.offline_check.setChecked(settings.offline)
        self.offline_check.setToolTip(
            "Keyword rules that run on this computer, for trying the workflow. "
            "Its answers are recorded as coming from the demonstration "
            "screener, so a demo run can never be mistaken for a real one."
        )
        self.offline_check.toggled.connect(self._update_note)
        more_layout.addWidget(self.offline_check)
        self.more.setVisible(False)
        layout.addWidget(self.more)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Save")
        self.test_button = QPushButton("Test connection")
        self.test_button.clicked.connect(self._test)
        buttons.addButton(self.test_button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        make_scrollable(self)

        self._pull_progress.connect(self._show_pull_progress)
        self.choice_group.buttonToggled.connect(self._choice_changed)
        {
            CHOICE_LOCAL: self.radio_local,
            CHOICE_PLAN: self.radio_plan,
            CHOICE_API: self.radio_api,
        }[_choice_for(settings.provider)].setChecked(True)
        self._choice_changed()

    def _fit(self) -> None:
        """Fit the height to what is shown, wrapped text included.

        Qt's ordinary size hint ignores how tall wrapped labels become at the
        dialog's width, which squeezed the status lines into one another.
        """
        width = max(self.width(), self.minimumWidth())
        area = getattr(self, "_scroll_area", None)
        if area is not None:
            area.updateGeometry()
        self.layout().activate()
        self.resize(width, min(self.sizeHint().height(), self.maximumHeight()))

    # -- panels ------------------------------------------------------------

    def _local_panel(self) -> QWidget:
        from ..ai.ollama import RECOMMENDED_MODELS

        panel = QWidget()
        form = QFormLayout(panel)
        self.local_status = QLabel()
        self.local_status.setWordWrap(True)
        form.addRow("Status", self.local_status)
        status_row = QHBoxLayout()
        self.local_refresh_button = QPushButton("Check again")
        self.local_refresh_button.clicked.connect(self._refresh_local)
        status_row.addWidget(self.local_refresh_button)
        self.install_button = QPushButton("Get Ollama (free)")
        self.install_button.clicked.connect(self._open_install_page)
        status_row.addWidget(self.install_button)
        status_row.addStretch(1)
        form.addRow("", status_row)

        model_row = QHBoxLayout()
        self.local_model_combo = QComboBox()
        self.local_model_combo.setEditable(True)
        self.local_model_combo.setToolTip(
            "A model you have downloaded, or the name of one to download."
        )
        model_row.addWidget(self.local_model_combo, 1)
        self.pull_button = QPushButton("Download")
        self.pull_button.clicked.connect(self._pull)
        model_row.addWidget(self.pull_button)
        form.addRow("Model", model_row)
        self._recommended = RECOMMENDED_MODELS
        self.local_hint = _muted()
        form.addRow("", self.local_hint)
        self.pull_bar = QProgressBar()
        self.pull_bar.setVisible(False)
        form.addRow("", self.pull_bar)

        self.local_url_edit = QLineEdit(
            self.settings.base_url if self.settings.provider == "ollama" else ""
        )
        self.local_url_edit.setPlaceholderText(PROVIDERS["ollama"].base_url)
        self.local_url_edit.setToolTip("Only change this if Ollama runs somewhere unusual.")
        form.addRow("Address", self.local_url_edit)
        return panel

    def _plan_panel(self) -> QWidget:
        panel = QWidget()
        form = QFormLayout(panel)
        self.plan_combo = QComboBox()
        for spec in _plan_specs():
            self.plan_combo.addItem(spec.label, spec.key)
        index = self.plan_combo.findData(self.settings.provider)
        self.plan_combo.setCurrentIndex(max(index, 0))
        self.plan_combo.currentIndexChanged.connect(self._plan_changed)
        form.addRow("Plan", self.plan_combo)
        self.plan_about = _muted()
        form.addRow("", self.plan_about)

        token_row = QHBoxLayout()
        self.plan_key_edit = QLineEdit()
        self.plan_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        token_row.addWidget(self.plan_key_edit, 1)
        self.plan_get_key_button = QPushButton("Get one")
        self.plan_get_key_button.clicked.connect(
            lambda: self._open_key_page(str(self.plan_combo.currentData())))
        token_row.addWidget(self.plan_get_key_button)
        self.plan_forget_button = QPushButton("Forget")
        self.plan_forget_button.clicked.connect(self._forget_plan_key)
        token_row.addWidget(self.plan_forget_button)
        self.plan_key_label = QLabel("Key")
        form.addRow(self.plan_key_label, token_row)
        self.plan_key_status = _muted()
        form.addRow("", self.plan_key_status)
        self._plan_token_rows = [self.plan_key_label, self.plan_key_edit,
                                 self.plan_get_key_button, self.plan_forget_button,
                                 self.plan_key_status]

        status_row = QHBoxLayout()
        self.plan_status = QLabel()
        self.plan_status.setWordWrap(True)
        status_row.addWidget(self.plan_status, 1)
        self.sign_in_button = QPushButton("Sign in with ChatGPT")
        self.sign_in_button.clicked.connect(self._sign_in)
        status_row.addWidget(self.sign_in_button)
        self.sign_out_button = QPushButton("Sign out")
        self.sign_out_button.clicked.connect(self._sign_out)
        status_row.addWidget(self.sign_out_button)
        self.switch_button = QPushButton("Use a different account")
        self.switch_button.setToolTip(
            "Sign out of this ChatGPT account and sign in with another one.")
        self.switch_button.clicked.connect(self._switch_account)
        status_row.addWidget(self.switch_button)
        self.plan_account_label = QLabel("Account")
        form.addRow(self.plan_account_label, status_row)
        self._plan_signin_rows = [self.plan_account_label, self.plan_status,
                                  self.sign_in_button, self.sign_out_button,
                                  self.switch_button]

        model_row = QHBoxLayout()
        self.plan_model_combo = QComboBox()
        self.plan_model_combo.setEditable(True)
        if _choice_for(self.settings.provider) == CHOICE_PLAN and self.settings.model:
            self.plan_model_combo.addItem(self.settings.model, self.settings.model)
        model_row.addWidget(self.plan_model_combo, 1)
        self.plan_models_button = QPushButton("Refresh list")
        self.plan_models_button.clicked.connect(self._load_plan_models)
        model_row.addWidget(self.plan_models_button)
        form.addRow("Model", model_row)
        self.plan_help = _muted()
        form.addRow("", self.plan_help)
        form.addRow("", _muted(_PLANS_NOT_ALLOWED))
        return panel

    def _api_panel(self) -> QWidget:
        panel = QWidget()
        form = QFormLayout(panel)
        self.provider_combo = QComboBox()
        for spec in _api_specs():
            self.provider_combo.addItem(spec.label, spec.key)
        index = self.provider_combo.findData(self.settings.provider)
        self.provider_combo.setCurrentIndex(max(index, 0))
        self.provider_combo.currentIndexChanged.connect(self._api_service_changed)
        form.addRow("Service", self.provider_combo)
        self.api_about = _muted()
        form.addRow("", self.api_about)

        key_row = QHBoxLayout()
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        key_row.addWidget(self.key_edit, 1)
        self.get_key_button = QPushButton("Get a key")
        self.get_key_button.clicked.connect(
            lambda: self._open_key_page(str(self.provider_combo.currentData())))
        key_row.addWidget(self.get_key_button)
        self.browser_key_button = QPushButton("Sign in instead")
        self.browser_key_button.setToolTip(
            "Sign in to OpenRouter in your browser; it gives this application a "
            "key of its own, which you can revoke on OpenRouter at any time.")
        self.browser_key_button.clicked.connect(self._sign_in_for_key)
        key_row.addWidget(self.browser_key_button)
        self.forget_button = QPushButton("Forget key")
        self.forget_button.clicked.connect(self._forget_key)
        key_row.addWidget(self.forget_button)
        form.addRow("API key", key_row)
        self.key_status = _muted()
        form.addRow("", self.key_status)

        api_now = _choice_for(self.settings.provider) == CHOICE_API
        model_row = QHBoxLayout()
        self.model_edit = QLineEdit(self.settings.model if api_now else "")
        model_row.addWidget(self.model_edit, 1)
        self.list_models_button = QPushButton("Choose from list…")
        self.list_models_button.setToolTip("Ask the service which models your key can use.")
        self.list_models_button.clicked.connect(self._choose_api_model)
        model_row.addWidget(self.list_models_button)
        form.addRow("Model", model_row)
        self.base_url_edit = QLineEdit(self.settings.base_url if api_now else "")
        self.base_url_edit.setToolTip(
            "Only needed for an Azure deployment or a university gateway."
        )
        form.addRow("Endpoint", self.base_url_edit)

        self.budget_spin = QDoubleSpinBox()
        self.budget_spin.setRange(0.0, 100_000.0)
        self.budget_spin.setDecimals(2)
        self.budget_spin.setPrefix("US$ ")
        self.budget_spin.setSpecialValueText("no limit")
        self.budget_spin.setValue(self.settings.budget_usd or 0.0)
        self.budget_spin.setToolTip(
            "A run stops when it reaches this. Everything already decided is "
            "kept, and the run can be continued after you raise the limit."
        )
        form.addRow("Spending limit", self.budget_spin)
        return panel

    # -- reacting ------------------------------------------------------------

    def choice(self) -> str:
        button = self.choice_group.checkedButton()
        return str(button.property("choice")) if button is not None else CHOICE_API

    def _choice_changed(self, *args) -> None:
        choice = self.choice()
        current = [CHOICE_LOCAL, CHOICE_PLAN, CHOICE_API].index(choice)
        for index, panel in enumerate(self.panels):
            panel.setVisible(index == current)
        self._fit()
        if choice == CHOICE_LOCAL:
            self._refresh_local()
        elif choice == CHOICE_PLAN:
            self._refresh_plan()
        else:
            self._api_service_changed()
        self._update_note()

    def _update_note(self, *args) -> None:
        if self.offline_check.isChecked():
            text = (
                "The demonstration screener is on: keyword rules on this "
                "computer answer instead of a model, and nothing is sent anywhere."
            )
        elif self.choice() == CHOICE_PLAN and self._provider_key() != "chatgpt_subscription":
            label = PROVIDERS[self._provider_key()].label.split(" (")[0]
            text = f"Privacy: records are sent to {label} under your account."
        elif self.choice() == CHOICE_API:
            label = PROVIDERS[self._provider_key()].label.split(" (")[0]
            text = f"Privacy: records are sent to {label}."
        else:
            text = _PRIVACY[self.choice()]
        self.note.setText(text)

    def _toggle_more(self, shown: bool) -> None:
        self.more.setVisible(shown)
        self.more_button.setArrowType(
            Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow
        )
        self._fit()

    def _provider_key(self) -> str:
        choice = self.choice()
        if choice == CHOICE_LOCAL:
            return "ollama"
        if choice == CHOICE_PLAN:
            return str(self.plan_combo.currentData())
        return str(self.provider_combo.currentData())

    def _open_key_page(self, key: str) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        spec = PROVIDERS.get(key)
        if spec is not None and spec.key_url:
            QDesktopServices.openUrl(QUrl(spec.key_url))

    # local

    def _refresh_local(self) -> None:
        from ..ai.ollama import ollama_status

        url = self.local_url_edit.text().strip() or PROVIDERS["ollama"].base_url
        status = ollama_status(url, timeout=1.0)
        self.local_status.setText(status.describe())
        self.install_button.setVisible(not status.running)
        self.pull_button.setEnabled(status.running)
        current = self.local_model_combo.currentText().strip()
        if not current and self.settings.provider == "ollama":
            current = self.settings.model
        self.local_model_combo.clear()
        for name in status.models:
            self.local_model_combo.addItem(name, name)
        installed = set(status.models)
        for name, size, why in self._recommended:
            if name not in installed:
                self.local_model_combo.addItem(f"{name}  (download {size})", name)
        if current:
            index = self.local_model_combo.findData(current)
            if index >= 0:
                self.local_model_combo.setCurrentIndex(index)
            else:
                self.local_model_combo.setEditText(current)
        elif status.models:
            self.local_model_combo.setCurrentIndex(0)
        name, _, why = self._recommended[0]
        self.local_hint.setText(
            f"Not sure? {name} is {why}. Hover over the list for the others."
        )
        self.local_model_combo.setToolTip(
            "\n".join(f"{n} ({size}): {w}" for n, size, w in self._recommended)
        )

    def _local_model(self) -> str:
        data = self.local_model_combo.currentData()
        text = self.local_model_combo.currentText().strip()
        index = self.local_model_combo.currentIndex()
        if data and index >= 0 and self.local_model_combo.itemText(index) == text:
            return str(data)
        return text.split("  (download")[0].strip()

    def _open_install_page(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        from ..ai.ollama import INSTALL_PAGE

        QDesktopServices.openUrl(QUrl(INSTALL_PAGE))

    def _pull(self) -> None:
        from ..ai.ollama import pull_model

        name = self._local_model()
        if not name:
            return
        url = self.local_url_edit.text().strip() or PROVIDERS["ollama"].base_url
        self.pull_button.setEnabled(False)
        self.pull_bar.setVisible(True)
        self.pull_bar.setRange(0, 0)
        self._run(
            lambda: pull_model(
                name, url, on_progress=lambda d, t, s: self._pull_progress.emit(d, t, s)
            ),
            done=lambda _: self._pull_done(name),
            failed=self._pull_failed,
        )

    def _show_pull_progress(self, done: int, total: int, status: str) -> None:
        if total:
            self.pull_bar.setRange(0, 1000)
            self.pull_bar.setValue(int(1000 * done / total))
            self.pull_bar.setFormat(f"{status}: {done / 1e9:.1f} of {total / 1e9:.1f} GB")
        else:
            self.pull_bar.setRange(0, 0)
            self.pull_bar.setFormat(status)

    def _pull_done(self, name: str) -> None:
        self.pull_bar.setVisible(False)
        self._refresh_local()
        index = self.local_model_combo.findData(name)
        if index >= 0:
            self.local_model_combo.setCurrentIndex(index)

    def _pull_failed(self, message: str) -> None:
        self.pull_bar.setVisible(False)
        self.pull_button.setEnabled(True)
        QMessageBox.warning(self, "Download failed", message)

    # plan

    def _session(self):
        from ..ai.chatgpt import ChatGPTSession

        return ChatGPTSession()

    def _plan_changed(self, *args) -> None:
        self.plan_model_combo.clear()
        self._refresh_plan()
        self._update_note()

    def _forget_plan_key(self) -> None:
        keys.delete_key(self._provider_key())
        self.plan_key_edit.clear()
        self._refresh_plan()

    def _refresh_plan(self) -> None:
        spec = PROVIDERS[self._provider_key()]
        signin = spec.auth == "signin"
        for widget in self._plan_signin_rows:
            widget.setVisible(signin)
        for widget in self._plan_token_rows:
            widget.setVisible(not signin)
        self.plan_about.setText(spec.description)
        if not signin:
            stored = keys.has_key(spec.key)
            self.plan_key_label.setText("Token" if spec.key == "huggingface" else "Key")
            self.plan_key_edit.setPlaceholderText(
                "Leave blank to keep the stored key" if stored else "Paste it here")
            self.plan_key_status.setText(
                "Stored in Windows Credential Manager." if stored else
                ("Create a fine-grained token with 'Make calls to Inference "
                 "Providers' ticked, then paste it here." if spec.key == "huggingface"
                 else "Create a key on ollama.com under Settings → Keys, then paste it here."))
            self.plan_forget_button.setEnabled(stored)
            self.plan_models_button.setEnabled(True)
            self.plan_help.setText(
                "Press Refresh list to see the models your plan offers. Before "
                "each run the cost screen shows your plan's limits instead of a price.")
            self._fit()
            return
        self.plan_help.setText(
            "Your browser opens at OpenAI to sign in; this application never "
            "sees your password. Tokens are kept in Windows Credential "
            "Manager. Before each run the cost screen shows your plan's limits "
            "instead of a price.")
        session = self._session()
        signed_in = session.signed_in()
        self.plan_status.setText(session.status())
        self.sign_in_button.setText("Sign in again" if signed_in else "Sign in with ChatGPT")
        self.sign_out_button.setVisible(signed_in)
        self.switch_button.setVisible(signed_in or session.account() is not None)
        self.plan_models_button.setEnabled(signed_in)
        # A review that has never had a model chosen: fetch the list now, so
        # Save does not store the subscription with no model.
        if signed_in and self.plan_model_combo.count() == 0 and not (
            self._task is not None and self._task.isRunning()
        ):
            self._load_plan_models()
        self._fit()

    def _switch_account(self) -> None:
        answer = QMessageBox.question(
            self, "Use a different ChatGPT account",
            "This signs the current account out of SLR Framework Studio and "
            "opens OpenAI's sign-in page, where you can sign in with the other "
            "account.\n\nIf the page still signs you straight in as the old "
            "account, your browser is signed in to it: sign out at "
            "chatgpt.com first, or copy the page's address into a private "
            "window.\n\nContinue?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.plan_model_combo.clear()
        self._sign_in(different_account=True)

    def _sign_in(self, *args, different_account: bool = False) -> None:
        if self._task is not None and self._task.isRunning():
            self._stop_sign_in = True  # the button reads "Cancel" meanwhile
            return
        self._stop_sign_in = False
        session = self._session()
        remembered = session.account()
        if remembered is not None and not session.signed_in() and not different_account:
            # This computer is registered for one account. Signing in with
            # another one on that registration fails at OpenAI ("only
            # available to members of its workspace"), so ask which it is.
            who = remembered.email or "the account you used before"
            box = QMessageBox(self)
            box.setWindowTitle("Which ChatGPT account?")
            box.setIcon(QMessageBox.Question)
            box.setText(f"This computer was last signed in as {who}.")
            box.setInformativeText(
                "Sign in with the same account, or with a different one? A "
                "different account needs this application registered afresh, "
                "which the second choice does.")
            same = box.addButton(f"Sign in as {who}", QMessageBox.AcceptRole)
            other = box.addButton("A different account", QMessageBox.ActionRole)
            box.addButton(QMessageBox.Cancel)
            box.setDefaultButton(same)
            box.exec()
            if box.clickedButton() is other:
                different_account = True
                self.plan_model_combo.clear()
            elif box.clickedButton() is not same:
                return
        self.plan_status.setText(
            "Finish signing in in your browser. This window waits for up to five minutes."
        )
        self.sign_in_button.setText("Cancel")

        def work():
            session.sign_in(should_stop=lambda: self._stop_sign_in,
                            different_account=different_account)
            return session.list_models()

        self._run(work, done=self._signed_in, failed=self._sign_in_failed)

    def _signed_in(self, models) -> None:
        self._fill_plan_models(models)
        self._refresh_plan()

    def _sign_in_failed(self, message: str) -> None:
        self._refresh_plan()
        if "cancelled" not in message:
            QMessageBox.warning(self, "Sign-in did not finish", message)

    def _sign_out(self) -> None:
        confirmed = self._session().sign_out()
        self._refresh_plan()
        if not confirmed:
            QMessageBox.information(
                self, "Signed out on this computer",
                "The sign-in was removed from this computer, but OpenAI did "
                "not confirm it was revoked. To be sure, disconnect SLR "
                "Framework Studio under Settings in ChatGPT.",
            )

    def _load_plan_models(self) -> None:
        key = self._provider_key()
        if key == "chatgpt_subscription":
            work = self._session().list_models
        else:
            self._save_plan_key()
            from ..ai.providers import list_models

            def work():
                return [{"slug": name, "display_name": name} for name in list_models(key)]
        self._run(work, done=self._fill_plan_models,
                  failed=lambda m: QMessageBox.warning(self, "Could not list models", m))

    def _save_plan_key(self) -> None:
        if self.choice() != CHOICE_PLAN or self._provider_key() == "chatgpt_subscription":
            return
        text = self.plan_key_edit.text().strip()
        if not text:
            return
        try:
            keys.set_key(self._provider_key(), text)
        except Exception as exc:
            QMessageBox.warning(self, "Could not store the key", str(exc))
            return
        self.plan_key_edit.clear()
        self._refresh_plan()

    def _fill_plan_models(self, models) -> None:
        current = self.plan_model_combo.currentText().strip()
        self.plan_model_combo.clear()
        for row in models or []:
            label = row["display_name"]
            if label != row["slug"]:
                label = f"{label} ({row['slug']})"
            self.plan_model_combo.addItem(label, row["slug"])
        index = self.plan_model_combo.findData(current)
        self.plan_model_combo.setCurrentIndex(index if index >= 0 else 0)

    def _plan_model(self) -> str:
        index = self.plan_model_combo.currentIndex()
        text = self.plan_model_combo.currentText().strip()
        if index >= 0 and self.plan_model_combo.itemText(index) == text:
            return str(self.plan_model_combo.itemData(index) or text)
        return text

    # api

    def _api_service_changed(self, *args) -> None:
        spec = PROVIDERS[str(self.provider_combo.currentData())]
        self.model_edit.setPlaceholderText(
            spec.default_model or "Press 'Choose from list…', or type a model name")
        self.base_url_edit.setPlaceholderText(spec.base_url)
        self.api_about.setText(spec.description)
        self.get_key_button.setVisible(bool(spec.key_url))
        self.browser_key_button.setVisible(spec.browser_key)
        stored = keys.has_key(spec.key)
        self.key_edit.setPlaceholderText(
            "Leave blank to keep the stored key" if stored else "Paste your API key"
        )
        self.key_status.setText(
            "A key is stored in Windows Credential Manager."
            if stored
            else "No key is stored yet. The provider's website issues one."
        )
        self.forget_button.setEnabled(stored)

    def _choose_api_model(self) -> None:
        from ..ai.providers import list_models

        self._save_key()
        key = str(self.provider_combo.currentData())
        base_url = self.base_url_edit.text().strip()
        self.list_models_button.setEnabled(False)
        self.list_models_button.setText("Asking…")

        def done(names) -> None:
            self.list_models_button.setEnabled(True)
            self.list_models_button.setText("Choose from list…")
            if not names:
                QMessageBox.information(self, "No models listed",
                                        "The service listed no models for this key.")
                return
            current = self.model_edit.text().strip()
            index = names.index(current) if current in names else 0
            name, ok = QInputDialog.getItem(
                self, "Choose a model", f"Models {PROVIDERS[key].label} offers you:",
                names, index, False)
            if ok and name:
                self.model_edit.setText(name)

        def failed(message: str) -> None:
            self.list_models_button.setEnabled(True)
            self.list_models_button.setText("Choose from list…")
            QMessageBox.warning(self, "Could not list models", message)

        self._run(lambda: list_models(key, base_url=base_url), done=done, failed=failed)

    def _sign_in_for_key(self) -> None:
        if self._task is not None and self._task.isRunning():
            self._stop_sign_in = True
            return
        from ..ai import openrouter

        self._stop_sign_in = False
        self.browser_key_button.setText("Cancel")
        self.key_status.setText(
            "Finish signing in in your browser. This window waits for up to five minutes.")

        def done(message: str) -> None:
            self.browser_key_button.setText("Sign in instead")
            self._api_service_changed()
            self.key_status.setText(message)

        def failed(message: str) -> None:
            self.browser_key_button.setText("Sign in instead")
            self._api_service_changed()
            if "cancelled" not in message:
                QMessageBox.warning(self, "Sign-in did not finish", message)

        self._run(lambda: openrouter.sign_in(should_stop=lambda: self._stop_sign_in),
                  done=done, failed=failed)

    def _forget_key(self) -> None:
        keys.delete_key(str(self.provider_combo.currentData()))
        self.key_edit.clear()
        self._api_service_changed()

    def _save_key(self) -> None:
        if self.choice() != CHOICE_API:
            return
        text = self.key_edit.text().strip()
        if not text:
            return
        try:
            keys.set_key(str(self.provider_combo.currentData()), text)
        except Exception as exc:
            QMessageBox.warning(
                self, "Could not store the key",
                f"{exc}\n\nThe key has not been saved. You can set it as an "
                "environment variable instead.",
            )
            return
        self.key_edit.clear()
        self._api_service_changed()

    # -- background work ----------------------------------------------------

    def _run(self, fn, *, done, failed) -> None:
        from .workers import Task

        task = Task(fn)
        task.succeeded.connect(done)
        task.failed.connect(failed)
        self._task = task
        task.start()

    def done(self, result: int) -> None:  # noqa: D401 - Qt's name
        # Never leave a sign-in waiting on a closed window.
        if self._task is not None and self._task.isRunning():
            self._stop_sign_in = True
            self._task.wait(2000)
        super().done(result)

    # -- testing and saving ---------------------------------------------------

    def _test(self) -> None:
        settings = self.values()
        if settings.offline:
            QMessageBox.information(
                self, "Demonstration screener",
                "The demonstration screener needs no connection. It answers "
                "from keyword rules on this computer.",
            )
            return
        self._save_key()
        self._save_plan_key()
        try:
            provider = provider_from_settings(settings)
        except Exception as exc:
            QMessageBox.critical(self, "Could not reach the model", str(exc))
            return
        self.test_button.setEnabled(False)
        self.test_button.setText("Testing…")

        def finish(result) -> None:
            self.test_button.setEnabled(True)
            self.test_button.setText("Test connection")
            ok, message = result
            if ok:
                QMessageBox.information(self, "Connected", message)
            else:
                QMessageBox.warning(self, "Could not reach the model", message)

        def crashed(message: str) -> None:
            finish((False, message))

        self._run(provider.check, done=finish, failed=crashed)

    def values(self) -> ModelSettings:
        choice = self.choice()
        if choice == CHOICE_LOCAL:
            provider, model = "ollama", self._local_model()
            base_url = self.local_url_edit.text().strip()
        elif choice == CHOICE_PLAN:
            provider, model, base_url = self._provider_key(), self._plan_model(), ""
        else:
            provider = str(self.provider_combo.currentData())
            model = self.model_edit.text().strip()
            base_url = self.base_url_edit.text().strip()
        return ModelSettings(
            provider=provider,
            model=model,
            base_url=base_url,
            # A spending limit means something only when calls are priced.
            budget_usd=(self.budget_spin.value() or None) if choice == CHOICE_API else None,
            use_cache=self.cache_check.isChecked(),
            offline=self.offline_check.isChecked(),
            save_tokens=self.save_tokens_check.isChecked(),
        )

    def accept(self) -> None:
        self._save_plan_key()
        if self.choice() == CHOICE_PLAN and not self.offline_check.isChecked():
            plan = self._provider_key()
            if plan != "chatgpt_subscription":
                if not keys.has_key(plan):
                    QMessageBox.information(
                        self, "Add your key first",
                        f"Paste the key for {PROVIDERS[plan].label}, or choose another option.")
                    return
                if not self._plan_model():
                    QMessageBox.information(
                        self, "Choose a model",
                        "Choose which model reads the records. Press Refresh "
                        "list to see the ones your plan offers.")
                    return
                self._save_key()
                super().accept()
                return
            if not self._session().signed_in():
                QMessageBox.information(
                    self, "Sign in first",
                    "To use your ChatGPT subscription, sign in with ChatGPT first, "
                    "or choose another option.",
                )
                return
            if not self._plan_model():
                QMessageBox.information(
                    self, "Choose a model",
                    "Choose which ChatGPT model reads the records. Press "
                    "Refresh list if the list is empty.",
                )
                return
        self._save_key()
        super().accept()


class NewCodesDialog(QDialog):
    """Choose and edit the exclusion codes the AI proposes, and say why."""

    def __init__(self, proposals, *, amending: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add exclusion codes")
        self.setMinimumWidth(680)
        layout = QVBoxLayout(self)
        if proposals.comment:
            comment = QLabel(f"The AI says: {proposals.comment}")
            comment.setTextFormat(Qt.TextFormat.PlainText)
            comment.setWordWrap(True)
            comment.setObjectName("blockerLabel")
            layout.addWidget(comment)
        intro = QLabel(
            "Tick the codes to add, and edit the wording as you need. A code is a "
            "rule for every report in the review, not a way to remove one paper.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.rows: list[tuple[QCheckBox, QLineEdit, QPlainTextEdit]] = []
        for label, definition in [
            *((c.label, c.definition) for c in proposals.codes[:5]), ("", "")
        ]:
            tick = QCheckBox()
            name = QLineEdit(label)
            name.setPlaceholderText("Or write your own: a short name")
            text = QPlainTextEdit(definition)
            text.setPlaceholderText("What it rules out, in one sentence")
            text.setFixedHeight(54)
            row = QHBoxLayout()
            row.addWidget(tick, 0, Qt.AlignmentFlag.AlignTop)
            column = QVBoxLayout()
            column.addWidget(name)
            column.addWidget(text)
            row.addLayout(column, 1)
            layout.addLayout(row)
            self.rows.append((tick, name, text))

        self.amending = amending
        self.reason_edit = QLineEdit()
        self.reason_edit.setPlaceholderText("Why is the list being extended?")
        if amending:
            note = QLabel(
                "The protocol is locked, so this is recorded as an amendment made "
                "after the data were seen, and your Methods section reports it "
                "with this reason:")
            note.setWordWrap(True)
            layout.addWidget(note)
            layout.addWidget(self.reason_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.add_button = buttons.addButton(
            "Add and amend the protocol" if amending else "Add the codes",
            QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        make_scrollable(self)

    def codes(self) -> list[dict[str, str]]:
        return [
            {"label": name.text().strip(), "definition": text.toPlainText().strip()}
            for tick, name, text in self.rows if tick.isChecked()
        ]

    def reason(self) -> str:
        return self.reason_edit.text().strip()

    def _accept(self) -> None:
        codes = self.codes()
        if not codes:
            problem = "Tick at least one code to add."
        elif any(not c["label"] or not c["definition"] for c in codes):
            problem = "Each ticked code needs a short name and a definition."
        elif self.amending and not self.reason():
            problem = "Say why the list is being extended. Methods reports it."
        else:
            self.accept()
            return
        QMessageBox.information(self, "Not added yet", problem)


class ProtocolDialog(QDialog):
    """Show the drafted protocol and lock it, with a reason when amending."""

    def __init__(
        self,
        draft: str,
        *,
        is_amendment: bool,
        diff: str = "",
        after_data_seen: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Amend the protocol" if is_amendment else "Lock the protocol")
        self.setMinimumSize(760, 620)
        self.is_amendment = is_amendment

        layout = QVBoxLayout(self)
        intro = QLabel(
            "This document is built from the project form. Locking it stores "
            "it with a timestamp and a SHA-256 hash, so any later change shows "
            "up in the amendment log."
            if not is_amendment
            else "The form has changed since the protocol was locked. Locking "
            "again records a new version and an amendment."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        if after_data_seen:
            warning = QLabel(
                "Records have already been imported, so this amendment will be "
                "recorded as made after the data were seen. That is allowed, "
                "and it is reported in the Methods section."
            )
            warning.setWordWrap(True)
            warning.setObjectName("blockerLabel")
            layout.addWidget(warning)

        if diff:
            layout.addWidget(QLabel("What changed:"))
            diff_view = QPlainTextEdit(diff)
            diff_view.setReadOnly(True)
            diff_view.setMaximumHeight(170)
            diff_view.setStyleSheet("font-family: Consolas, monospace; font-size: 11px;")
            layout.addWidget(diff_view)

        layout.addWidget(QLabel("The protocol:"))
        self.view = QPlainTextEdit(draft)
        self.view.setReadOnly(True)
        layout.addWidget(self.view, 1)

        if is_amendment:
            layout.addWidget(QLabel("Reason for the amendment (required):"))
            self.reason_edit = QLineEdit()
            self.reason_edit.setPlaceholderText(
                "e.g. the search found a body of work in a language the protocol did not cover"
            )
            layout.addWidget(self.reason_edit)
        else:
            self.reason_edit = None

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            "Record amendment" if is_amendment else "Lock protocol"
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        make_scrollable(self)

    def reason(self) -> str:
        return self.reason_edit.text().strip() if self.reason_edit else ""

    def accept(self) -> None:
        if self.is_amendment and not self.reason():
            QMessageBox.warning(
                self, "A reason is needed",
                "An amendment is recorded with its reason. Say briefly why the "
                "protocol changed.",
            )
            return
        super().accept()


class ExtractionGuideDialog(QDialog):
    """This review's own rules and questions for the extraction."""

    def __init__(self, guide: str, questions: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Extraction guide")
        self.setMinimumSize(760, 620)
        layout = QVBoxLayout(self)

        intro = QLabel(
            "The app already tells the model how to record designs, findings and "
            "quotations. Add what is special to your review: what counts as a "
            "finding, how to label it, and how to judge study quality."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.guide_edit = QPlainTextEdit(guide)
        layout.addWidget(self.guide_edit, 3)

        label = QLabel(
            "Your own questions about each study, one to a line, as name: what to "
            "record. Each becomes a column in the extraction matrix."
        )
        label.setWordWrap(True)
        layout.addWidget(label)
        self.questions_edit = QPlainTextEdit(questions)
        self.questions_edit.setPlaceholderText(
            "Travel stage: inspiration, planning, booking, on the trip or after it")
        layout.addWidget(self.questions_edit, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        make_scrollable(self)

    def values(self) -> tuple[str, str]:
        return (self.guide_edit.toPlainText().strip(),
                self.questions_edit.toPlainText().strip())

    def accept(self) -> None:
        from ..extraction import ExtractionError, read_own_fields

        try:
            read_own_fields(self.questions_edit.toPlainText())
        except ExtractionError as exc:
            QMessageBox.warning(self, "Check your questions", str(exc))
            return
        super().accept()


class CostDialog(QDialog):
    """Integrity rule 5: nothing bulk runs before the cost is shown."""

    def __init__(self, estimate: Any, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        headline = QLabel(estimate.describe())
        headline.setWordWrap(True)
        font = headline.font()
        font.setPointSize(font.pointSize() + 1)
        headline.setFont(font)
        layout.addWidget(headline)

        details = QLabel(
            f"Prompt tokens: about {estimate.prompt_tokens:,}\n"
            f"Completion tokens: about {estimate.completion_tokens:,}\n"
            f"Model: {estimate.model}"
        )
        details.setStyleSheet("color: #445564;")
        layout.addWidget(details)

        for note in getattr(estimate, "notes", []):
            label = QLabel(note)
            label.setWordWrap(True)
            label.setStyleSheet("color: #445564;")
            layout.addWidget(label)

        if getattr(estimate, "billing", "tokens") == "plan":
            # A subscription has limits, not prices: show those instead of a
            # dollar figure that nobody would pay.
            for line in estimate.plan_limit_lines():
                label = QLabel(line)
                label.setWordWrap(True)
                label.setObjectName("planLimit")
                layout.addWidget(label)
            usage_button = QPushButton("See what is left of my plan")
            page = getattr(estimate, "usage_page", "")
            usage_button.clicked.connect(lambda: _open_usage_page(page))
            layout.addWidget(usage_button, 0, Qt.AlignmentFlag.AlignLeft)
        else:
            caveat = QLabel(
                "This is an estimate from a rough token count and the price table "
                "in Model settings, not a quotation. What the run actually costs "
                "is recorded per call. You can stop the run at any point and keep "
                "what it has already decided."
            )
            caveat.setWordWrap(True)
            caveat.setStyleSheet("color: #445564;")
            layout.addWidget(caveat)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Start the run")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        make_scrollable(self)


def _open_usage_page(page: str = "") -> None:
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    from ..ai.chatgpt import USAGE_PAGE

    QDesktopServices.openUrl(QUrl(page or USAGE_PAGE))


def confirm_cost(estimate: Any, title: str, parent: QWidget | None = None) -> bool:
    return CostDialog(estimate, title, parent).exec() == QDialog.DialogCode.Accepted
