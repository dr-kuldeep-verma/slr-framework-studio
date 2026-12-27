"""Stage 8: extracting the data the synthesis will count."""

from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ...ai.client import AIClient
from ...ai.settings import load_settings, provider_from_settings
from ...exports import write_extraction_matrix
from ...extraction import (
    apply_corrections,
    plan_corrections,
    read_correction_file,
    ExtractionEngine,
    ExtractionSettings,
    SecondCoder,
    import_extraction,
    plan_import,
    read_extraction_file,
    start_again,
    tidy,
    unanswered,
    what_would_go,
)
from ...extraction.engine import ExtractionError
from ...extraction.schemas import DIRECTIONS
from ..dialogs import ExtractionGuideDialog, confirm_cost
from ..widgets import (
    FlowLayout, SimpleTable, StopButton, n_of, quiet, section_label, set_empty_text,
)
from ..workers import Task
from .base import StagePage

__all__ = ["ExtractPage"]

_REASON_LABELS = {
    "direction_mismatch": "Direction disagreed",
    "quote_failed": "Quotation problem",
    "design_rule": "Design or appraisal",
    "nothing_extracted": "Nothing extracted",
}


class ExtractPage(StagePage):
    title = "Extract"
    subtitle = "What each study measured and found, with the words it rests on"

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._task: Task | None = None
        self._stop = False
        self._queue: list[dict] = []
        self._relationships: list[dict] = []

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self._layout.addWidget(self.status_label)

        self.blocker_label = QLabel()
        self.blocker_label.setWordWrap(True)
        self.blocker_label.setObjectName("blockerLabel")
        self.blocker_label.hide()
        self._layout.addWidget(self.blocker_label)

        controls = FlowLayout()  # wraps instead of running off the edge
        self.run_button = QPushButton("Extract from included reports")
        self.run_button.clicked.connect(self._run)
        controls.addWidget(self.run_button)
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(0, 9999)
        self.limit_spin.setSpecialValueText("All reports")
        self.limit_spin.setSuffix(" reports")
        self.limit_spin.setToolTip(
            "How many reports to extract this time. Try a few first and read the "
            "result before you run the rest.")
        controls.addWidget(self.limit_spin)
        self.at_once_spin = QSpinBox()
        self.at_once_spin.setRange(1, 5)
        self.at_once_spin.setValue(3)
        self.at_once_spin.setSuffix(" at a time")
        self.at_once_spin.setToolTip(
            "How many reports the model reads at the same time. More is faster, and "
            "reaches your plan's limit sooner. One at a time is always used with a "
            "local model, a spending limit or a limit on requests per minute.")
        controls.addWidget(self.at_once_spin)
        self.guide_button = QPushButton("Extraction guide…")
        self.guide_button.setToolTip(
            "Your own rules and questions for the extraction, added to the app's "
            "standard ones.")
        self.guide_button.clicked.connect(self._edit_guide)
        controls.addWidget(self.guide_button)
        self.import_button = QPushButton("Import an extraction…")
        self.import_button.setToolTip(
            "Loads an extraction made outside the app (a .json file). Every "
            "quotation is checked against your PDFs, and the AI-use statement "
            "names who made it."
        )
        self.import_button.clicked.connect(self._import)
        controls.addWidget(self.import_button)
        self.corrections_button = QPushButton("Import corrections…")
        self.corrections_button.setToolTip(
            "Loads corrections to findings that were checked outside the app "
            "(a .json file). Who made them, a person or an AI, is recorded."
        )
        self.corrections_button.clicked.connect(self._import_corrections)
        controls.addWidget(self.corrections_button)
        self.hand_check_button = QPushButton("Check by hand…")
        self.hand_check_button.setToolTip(
            "Draws a random sample of findings and shows each one beside the "
            "page of the article, so you can report your own error rate."
        )
        self.hand_check_button.clicked.connect(self._hand_check)
        controls.addWidget(self.hand_check_button)
        self.stop_button = StopButton()
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._request_stop)
        controls.addWidget(self.stop_button)
        self.sample_button = QPushButton("Choose second-coding sample")
        self.sample_button.setToolTip(
            "Picks a reproducible share of the reports for a second person to "
            "code independently, so inter-coder agreement can be reported."
        )
        quiet(self.sample_button)
        self.sample_button.clicked.connect(self._choose_sample)
        controls.addWidget(self.sample_button)
        self.compare_button = QPushButton("Compare coders")
        quiet(self.compare_button)
        self.compare_button.clicked.connect(self._compare)
        controls.addWidget(self.compare_button)
        controls.addStretch(1)
        self.tidy_button = QPushButton("Tidy up…")
        self.tidy_button.setToolTip(
            "After a run: puts the article's exact words in place of nearly right "
            "quotations, corrects page numbers and asks any of your questions left "
            "unanswered.")
        self.tidy_button.clicked.connect(self._tidy)
        controls.addWidget(self.tidy_button)
        self.again_button = QPushButton("Extract again…")
        self.again_button.setToolTip(
            "Copies the review, then clears the extraction so every report can be "
            "read again.")
        quiet(self.again_button)
        self.again_button.clicked.connect(self._start_again)
        controls.addWidget(self.again_button)
        self.export_button = QPushButton("Export extraction matrix")
        quiet(self.export_button)
        self.export_button.clicked.connect(self._export)
        controls.addWidget(self.export_button)
        self._layout.addLayout(controls)

        self.progress = QProgressBar()
        self.progress.hide()
        self._layout.addWidget(self.progress)

        tabs = QTabWidget()
        tabs.addTab(self._build_queue_tab(), "Needs your decision")
        tabs.addTab(self._build_inventory_tab(), "All relationships")
        tabs.addTab(self._build_agreement_tab(), "Second coder")
        self._layout.addWidget(tabs, 1)

    # -- tabs --------------------------------------------------------------

    def _build_queue_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)

        hint = QLabel(
            "Reports with something to check: a direction the second "
            "reading saw differently, a quotation not found on its page, or "
            "a study called an experiment without a control. Nothing "
            "changes until you change it."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #445564;")
        layout.addWidget(hint)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.queue_list = QListWidget()
        set_empty_text(self.queue_list, "Nothing is waiting for you")
        self.queue_list.setMaximumWidth(290)
        self.queue_list.setWordWrap(True)
        self.queue_list.setHorizontalScrollBarPolicy(  # its text wraps
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.queue_list.setMinimumWidth(190)
        self.queue_list.currentRowChanged.connect(self._show_item)
        splitter.addWidget(self.queue_list)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 0, 0, 0)

        self.study_view = QTextBrowser()
        set_empty_text(self.study_view, "Choose a report on the left to see what was extracted from it")
        self.study_view.setMaximumHeight(185)
        right_layout.addWidget(self.study_view)

        right_layout.addWidget(section_label("Relationships from this report"))
        self.relationship_table = SimpleTable(
            ["Predictor", "Outcome", "Direction", "Check", "Basis", "Quotation",
             "Page", "Found"],
            stretch_columns=[0, 1, 5],
        )
        self.relationship_table.currentCellChanged.connect(
            lambda row, *_: self._select_relationship(row)
        )
        right_layout.addWidget(self.relationship_table, 1)

        fix_row = QHBoxLayout()
        fix_row.addWidget(QLabel("Set direction to"))
        self.direction_combo = QComboBox()
        for direction in DIRECTIONS:
            self.direction_combo.addItem(direction, direction)
        fix_row.addWidget(self.direction_combo)
        self.apply_button = QPushButton("Change this relationship")
        self.apply_button.clicked.connect(self._apply_direction)
        fix_row.addWidget(self.apply_button)
        self.withdraw_button = QPushButton("Withdraw it…")
        self.withdraw_button.setToolTip(
            "Stops this relationship being counted. It stays in the record and "
            "in the audit log."
        )
        self.withdraw_button.clicked.connect(self._withdraw)
        fix_row.addWidget(self.withdraw_button)
        fix_row.addStretch(1)
        self.accept_button = QPushButton("Checked — accept this report")
        self.accept_button.clicked.connect(self._accept)
        fix_row.addWidget(self.accept_button)
        right_layout.addLayout(fix_row)

        splitter.addWidget(right)
        splitter.setSizes([290, 770])
        layout.addWidget(splitter, 1)
        return page

    def _build_inventory_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        note = QLabel(
            "Every relationship found, in the authors' own words. The next "
            "stage groups these labels into shared constructs."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #445564;")
        layout.addWidget(note)
        self.inventory_table = SimpleTable(
            ["Record", "Study", "Predictor", "Outcome", "Type", "Direction",
             "Basis", "Statistic", "Page", "Found", "Check"],
            stretch_columns=[1, 2, 3],
        )
        layout.addWidget(self.inventory_table, 1)
        return page

    def _build_agreement_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        note = QLabel(
            "Agreement is shown field by field, because coders usually "
            "agree on the country and often differ on the study design."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #445564;")
        layout.addWidget(note)

        layout.addWidget(section_label("Reports chosen for second coding"))
        self.sample_table = SimpleTable(["Record", "Study", "Chosen", "Coded"],
                                        stretch_columns=[1])
        self.sample_table.fit_to_rows(8)
        layout.addWidget(self.sample_table)

        layout.addWidget(section_label("Inter-coder agreement"))
        self.agreement_table = SimpleTable(
            ["Field", "Compared", "Agreed", "Agreement", "κ", "PABAK", "When"]
        )
        self.agreement_table.fit_to_rows(12)
        layout.addWidget(self.agreement_table)

        layout.addWidget(section_label("Runs"))
        self.runs_table = SimpleTable(
            ["Status", "Reports", "Relationships", "Model", "Calls", "Cost (USD)",
             "Started"]
        )
        self.runs_table.fit_to_rows(5)
        layout.addWidget(self.runs_table)
        layout.addStretch(1)
        return page

    # -- engine ------------------------------------------------------------

    def _engine(self) -> ExtractionEngine:
        settings = load_settings(self.project)
        client = AIClient(
            self.project,
            provider_from_settings(settings),
            stage="extract",
            use_cache=settings.use_cache,
        )
        return ExtractionEngine(
            self.project, client, ExtractionSettings(
                budget_usd=settings.budget_usd,
                at_once=self.at_once_spin.value(),
                trim=settings.save_tokens, batch_directions=settings.save_tokens)
        )

    def _busy(self, busy: bool) -> None:
        for button in (self.run_button, self.import_button, self.corrections_button,
                       self.sample_button, self.compare_button, self.export_button,
                       self.guide_button, self.again_button, self.limit_spin,
                       self.at_once_spin, self.tidy_button):
            button.setEnabled(not busy)
        self.stop_button.setEnabled(busy)
        self.progress.setVisible(busy)
        if not busy:
            self._stop = False

    def _request_stop(self) -> None:
        self._stop = True

    def _progress(self, done: int, total: int, message: str) -> None:
        self.progress.setMaximum(max(total, 1))
        self.progress.setValue(done)
        self.progress.setFormat(f"{message}  (%p%)")

    def _run(self) -> None:
        if self.project is None:
            return
        try:
            engine = self._engine()
            limit = self.limit_spin.value() or None
            estimate = engine.estimate(limit)
        except ExtractionError as exc:
            QMessageBox.warning(self, "Cannot extract yet", str(exc))
            return
        except Exception as exc:
            QMessageBox.critical(self, "Cannot extract yet", str(exc))
            return
        if estimate.n_calls == 0 and estimate.n_cached == 0:
            QMessageBox.information(
                self, "Nothing to extract",
                "Every included report has already been extracted. Include "
                "more reports on the Full-text page first.",
            )
            return
        if not confirm_cost(estimate, "Extract from included reports", self):
            return
        if self._task is not None and self._task.isRunning():
            return
        self._busy(True)
        task = Task(
            engine.run, on_progress=self._progress, should_stop=lambda: self._stop,
            limit=limit,
        )
        task.succeeded.connect(self._done)
        task.failed.connect(self._failed)
        task.finished.connect(lambda: self._busy(False))
        self._task = task
        task.start()

    def _edit_guide(self) -> None:
        if self.project is None:
            return
        info = self.project.info()
        dialog = ExtractionGuideDialog(
            info["extraction_guide"], info["extraction_questions"], self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        guide, questions = dialog.values()
        self.project.update_info(extraction_guide=guide, extraction_questions=questions)
        self.status_message.emit("Extraction guide saved")

    def _tidy(self) -> None:
        if self.project is None or (self._task is not None and self._task.isRunning()):
            return
        try:
            engine = self._engine()
            n_loose = self.project.db.scalar(
                "SELECT COUNT(*) FROM relationship WHERE coder_role = 'ai' "
                "AND quote <> '' AND quote_verified = 0") or 0
            n_open = len(unanswered(engine))
        except Exception as exc:
            QMessageBox.critical(self, "Cannot tidy up yet", str(exc))
            return
        if not n_loose and not n_open:
            QMessageBox.information(
                self, "Nothing to tidy",
                "Every quotation is on the page it cites, and every question has "
                "an answer.")
            return
        answer = QMessageBox.question(
            self, "Tidy up the extraction?",
            f"{n_of(n_loose, 'quotation')} did not match the page cited. The app looks "
            "for the article's own words and uses those, without AI. What it cannot "
            "place stays flagged for you, and the earlier wording is kept in the log."
            f"\n\n{n_of(n_open, 'report')} lack an answer to one of your questions. "
            + (f"That takes up to {n_of(n_open, 'call')} to {engine.client.provider.model}."
               if n_open else ""))
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._busy(True)
        task = Task(tidy, engine, on_progress=self._progress,
                    should_stop=lambda: self._stop)
        task.succeeded.connect(self._tidied)
        task.failed.connect(self._failed)
        task.finished.connect(lambda: self._busy(False))
        self._task = task
        task.start()

    def _tidied(self, outcome) -> None:
        self.progress.hide()
        self.refresh()
        self.data_changed.emit()
        QMessageBox.information(self, "Tidied up", outcome.describe())

    def _start_again(self) -> None:
        if self.project is None or (self._task is not None and self._task.isRunning()):
            return
        gone = what_would_go(self.project)
        if not gone["reports"]:
            QMessageBox.information(
                self, "Nothing to clear", "Nothing has been extracted yet.")
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Extract again")
        box.setText(
            f"Clear the extraction of {n_of(gone['reports'], 'report')} and start again?")
        box.setInformativeText(
            f"This removes {n_of(gone['relationships'], 'finding')}, the mapping of "
            f"labels, the datasets and {n_of(gone['hand_checks'], 'hand check')}. "
            f"{n_of(gone['propositions'], 'accepted proposition')} go back to drafts. "
            "Screening, the codebook, themes and shared surveys stay.\n\n"
            "A full copy of the review is saved first, in the review's folder.")
        late = None
        if gone["set_aside"]:
            late = QCheckBox(
                f"Also read again the {n_of(gone['set_aside'], 'study')} "
                "excluded after extraction, for the sensitivity check")
            late.setChecked(True)
            box.setCheckBox(late)
        go = box.addButton("Copy and clear", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
        box.exec()
        if box.clickedButton() is not go:
            return
        try:
            done = start_again(self.project, late_too=late is None or late.isChecked())
        except Exception as exc:
            QMessageBox.critical(self, "Nothing was cleared", str(exc))
            return
        self.refresh()
        self.data_changed.emit()
        QMessageBox.information(
            self, "Ready to extract again",
            f"The earlier review is saved in:\n{done['copy']}\n\n"
            "Try a few reports first, then run the rest.")

    def _done(self, outcome) -> None:
        self.progress.hide()
        self.status_message.emit(
            f"Extracted {n_of(outcome.n_done, 'report')} and "
            f"{n_of(outcome.n_relationships, 'relationship')}; "
            f"{outcome.n_queued} waiting for you."
        )
        for message in outcome.messages:
            QMessageBox.warning(self, "Extraction", message)
        self.refresh()
        self.data_changed.emit()

    def _import(self) -> None:
        if self.project is None or (self._task is not None and self._task.isRunning()):
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Import an extraction", "", "Extraction files (*.json)")
        if not path:
            return
        try:
            engine = self._engine()
            plan = plan_import(engine, read_extraction_file(path))
        except Exception as exc:
            QMessageBox.warning(self, "Cannot import this file", str(exc))
            return
        if not plan.matched:
            QMessageBox.information(self, "Nothing to import", plan.describe())
            return
        answer = QMessageBox.question(
            self, "Import this extraction?",
            plan.describe() + "\n\nEvery quotation is checked against your PDFs. "
            "No AI is called.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._busy(True)
        # Nothing to stop: an import is stored whole or not at all.
        self.stop_button.setEnabled(False)
        task = Task(import_extraction, engine, plan, source=Path(path).name,
                    on_progress=self._progress)
        task.succeeded.connect(self._imported)
        task.failed.connect(self._failed)
        task.finished.connect(lambda: self._busy(False))
        self._task = task
        task.start()

    def _import_corrections(self) -> None:
        if self.project is None or (self._task is not None and self._task.isRunning()):
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Import corrections", "", "Correction files (*.json)")
        if not path:
            return
        try:
            engine = self._engine()
            plan = plan_corrections(engine, read_correction_file(path))
            if not plan.matched:
                QMessageBox.information(self, "Nothing to change", plan.describe())
                return
            answer = QMessageBox.question(
                self, "Apply these corrections?", plan.describe() + "\n\nNo AI is called.")
            if answer != QMessageBox.StandardButton.Yes:
                return
            changed = apply_corrections(engine, plan, source=Path(path).name)
        except Exception as exc:
            QMessageBox.warning(self, "Cannot import these corrections", str(exc))
            return
        self.status_message.emit(f"{n_of(changed, 'finding')} corrected.")
        QMessageBox.information(
            self, "Corrections imported",
            f"{n_of(changed, 'finding')} were corrected.\n\nIf you have already harmonised or "
            "graded, do it again on the Synthesise page: harmonise the directions, build "
            "the datasets, then count and grade.")
        self.refresh()
        self.data_changed.emit()

    def _imported(self, outcome) -> None:
        self.status_message.emit(
            f"Imported {n_of(outcome.n_done, 'report')} and {outcome.n_relationships} "
            "relationships.")
        found = outcome.n_quotes_on_cited_page
        QMessageBox.information(
            self, "Extraction imported",
            f"{n_of(outcome.n_done, 'report')} and {n_of(outcome.n_relationships, 'relationship')} "
            f"were imported.\n\n{found} of {outcome.n_quotes_checked} quotations are on "
            f"the page they cite; {outcome.n_quotes_elsewhere} are on another page and "
            f"{outcome.n_quotes_not_found} were not found. {n_of(outcome.n_queued, 'item')} are "
            "waiting for you."
            + "".join(f"\n\n{m}" for m in outcome.messages))
        self.refresh()
        self.data_changed.emit()

    def _failed(self, message: str) -> None:
        self.progress.hide()
        QMessageBox.critical(self, "Extraction stopped", message)

    # -- the queue ---------------------------------------------------------

    def _selected_relationship(self) -> dict | None:
        row = self.relationship_table.currentRow()
        if row < 0 or row >= len(self._relationships):
            return None
        return self._relationships[row]

    def _select_relationship(self, row: int) -> None:
        relationship = (
            self._relationships[row]
            if 0 <= row < len(self._relationships)
            else None
        )
        enabled = relationship is not None
        self.apply_button.setEnabled(enabled)
        self.withdraw_button.setEnabled(enabled)
        if relationship is not None:
            index = self.direction_combo.findData(relationship["direction"])
            self.direction_combo.setCurrentIndex(max(index, 0))

    def _apply_direction(self) -> None:
        relationship = self._selected_relationship()
        if relationship is None or self.project is None:
            return
        direction = str(self.direction_combo.currentData())
        if direction == relationship["direction"]:
            QMessageBox.information(
                self, "No change", "That is already the recorded direction."
            )
            return
        reason, ok = QInputDialog.getText(
            self, "Why the change?",
            "This overrides what was extracted and is written to the audit "
            "log.\n\nReason:",
        )
        if not ok:
            return
        self._engine().correct_relationship(
            relationship["id"], direction=direction, reason=reason.strip()
        )
        self.status_message.emit(
            f"Relationship {relationship['id']} set to {direction}."
        )
        self.refresh()
        self.data_changed.emit()

    def _withdraw(self) -> None:
        relationship = self._selected_relationship()
        if relationship is None or self.project is None:
            return
        reason, ok = QInputDialog.getText(
            self, "Withdraw this relationship",
            "It stops being counted but stays in the record.\n\nWhy?",
        )
        if not ok:
            return
        try:
            self._engine().delete_relationship(relationship["id"], reason.strip())
        except ExtractionError as exc:
            QMessageBox.warning(self, "Cannot withdraw it", str(exc))
            return
        self.refresh()
        self.data_changed.emit()

    def _accept(self) -> None:
        row = self.queue_list.currentRow()
        if self.project is None or row < 0 or row >= len(self._queue):
            return
        item = self._queue[row]
        self._engine().resolve(item["record_id"], "checked by the reviewer")
        self.status_message.emit(f"Report {item['record_id']} accepted.")
        self.refresh()
        self.data_changed.emit()

    # -- the check by hand -------------------------------------------------

    def _hand_check(self) -> None:
        if self.project is None:
            return
        from ..hand_check_dialog import HandCheckDialog

        HandCheckDialog(self.project, self).exec()
        self.data_changed.emit()

    # -- the second coder --------------------------------------------------

    def _choose_sample(self) -> None:
        if self.project is None:
            return
        settings = ExtractionSettings()
        chosen = SecondCoder(self.project).choose_sample(
            settings.second_coder_fraction, settings.second_coder_minimum
        )
        if not chosen:
            QMessageBox.information(
                self, "Nothing to sample",
                "Extract from some reports first; the sample is drawn from "
                "what has been coded.",
            )
            return
        QMessageBox.information(
            self, "Second-coding sample",
            f"{n_of(len(chosen), 'report')} chosen: "
            + ", ".join(str(r) for r in chosen)
            + ".\n\nThe same reports are chosen on any machine, so the sample "
            "is reproducible.",
        )
        self.refresh()
        self.data_changed.emit()

    def _compare(self) -> None:
        if self.project is None:
            return
        comparison = SecondCoder(self.project).compare()
        QMessageBox.information(self, "Inter-coder agreement", comparison.describe())
        self.refresh()

    def _export(self) -> None:
        if self.project is None:
            return
        try:
            path = write_extraction_matrix(self.project)
        except Exception as exc:
            QMessageBox.critical(self, "Could not write the matrix", str(exc))
            return
        QMessageBox.information(
            self, "Extraction matrix written",
            f"Saved to the project's exports folder as {path.name}.",
        )
        self.status_message.emit(f"Extraction matrix written to {path.name}.")

    # -- display -----------------------------------------------------------

    @staticmethod
    def _found_label(relationship: dict) -> str:
        # Kept short on purpose: this column competes for width with the
        # quotation, which is the one a reviewer actually needs to read.
        if not relationship["quote"]:
            return "—"
        if relationship["quote_verified"]:
            return "cited page"
        if relationship["quote_found_on"]:
            return f"page {relationship['quote_found_on']}"
        return "NOT FOUND"

    @staticmethod
    def _check_label(relationship: dict) -> str:
        if relationship["verify_agrees"] is None:
            return relationship["verified_direction"] or "—"
        if relationship["verify_agrees"]:
            return "agrees"
        return relationship["verified_direction"] or "differs"

    def _show_item(self, row: int) -> None:
        if row < 0 or row >= len(self._queue):
            self.study_view.clear()
            self.relationship_table.fill([])
            self._relationships = []
            self._select_relationship(-1)
            return
        item = self._queue[row]

        def esc(value: object) -> str:
            return html.escape("" if value is None else str(value))

        extraction = item.get("extraction") or {}
        meta = [
            ("Why flagged", item.get("detail")),
            ("Country", extraction.get("country")),
            ("Design", f"{extraction.get('design') or '—'} "
                       f"({extraction.get('design_family') or '—'})"),
            ("Sample", extraction.get("sample_size")
             or extraction.get("sample_size_text") or "—"),
            ("Appraisal", f"{extraction.get('appraisal_instrument') or '—'}, "
                          f"concern {extraction.get('appraisal_concern') or '—'}"),
        ]
        if extraction.get("design_downgraded"):
            meta.append(("Design note", extraction.get("design_note")))
        rows = "".join(
            f"<tr><td style='color:#445564;padding-right:10px;white-space:nowrap;"
            f"vertical-align:top'>{esc(k)}</td><td>{esc(v)}</td></tr>"
            for k, v in meta
        )
        self.study_view.setHtml(
            f"<h3 style='margin:0 0 6px 0'>{esc(item.get('title'))}</h3>"
            f"<table style='font-size:12px'>{rows}</table>"
        )

        self._relationships = item.get("relationships", [])
        self.relationship_table.fill(
            [
                [
                    rel["predictor_label"], rel["outcome_label"], rel["direction"],
                    self._check_label(rel), rel["evidence_basis"],
                    rel["quote"] or "—",
                    rel["quote_page"] if rel["quote_page"] else "—",
                    self._found_label(rel),
                ]
                for rel in self._relationships
            ]
        )
        if self._relationships:
            self.relationship_table.selectRow(0)
        self._select_relationship(0 if self._relationships else -1)

    def refresh(self) -> None:
        if self.project is None:
            self._queue = []
            self.queue_list.clear()
            self.status_label.setText("")
            return
        try:
            engine = self._engine()
        except Exception as exc:
            self.blocker_label.setText(str(exc))
            self.blocker_label.show()
            return

        summary = engine.summary()
        locked = summary["protocol_locked"]
        self.blocker_label.setVisible(not locked)
        if not locked:
            self.blocker_label.setText(
                "The protocol has not been locked. Everything extracted here "
                "is counted in the synthesis, so it has to be traceable to a "
                "fixed protocol."
            )
        self.run_button.setEnabled(locked)
        self.import_button.setEnabled(locked)
        self.corrections_button.setEnabled(locked)

        self.status_label.setText(
            f"{n_of(summary.get('n_included', 0), 'included report')} · "
            f"{summary.get('n_extracted', 0)} extracted · "
            f"{n_of(summary.get('n_relationships', 0), 'relationship')} · "
            f"{summary.get('n_pending', 0)} still to extract · "
            f"{summary.get('n_awaiting_review', 0)} waiting for you"
            + (
                f" · {n_of(summary['n_direction_mismatches'], 'direction')} the check "
                "disagreed with"
                if summary.get("n_direction_mismatches") else ""
            )
            + (
                f" · {n_of(summary['n_designs_downgraded'], 'design')} downgraded"
                if summary.get("n_designs_downgraded") else ""
            )
        )

        self._queue = engine.review_queue()
        self.queue_list.clear()
        for item in self._queue:
            self.queue_list.addItem(
                QListWidgetItem(
                    f"#{item['record_id']}  "
                    f"{_REASON_LABELS.get(item['reason'], item['reason'])}\n"
                    f"{(item.get('title') or '')[:62]}"
                )
            )
        has_items = bool(self._queue)
        self.accept_button.setEnabled(has_items)
        if has_items:
            self.queue_list.setCurrentRow(0)
        else:
            self._show_item(-1)

        self.inventory_table.fill(
            [
                [
                    f"#{row['record_id']}", row["title"], row["predictor_label"],
                    row["outcome_label"], row["relationship_type"], row["direction"],
                    row["evidence_basis"], row["statistic"] or "—",
                    row["quote_page"] if row["quote_page"] else "—",
                    "yes" if row["quote_verified"] else "no",
                    "" if row["verify_agrees"] is None
                    else ("agrees" if row["verify_agrees"] else "DISAGREES"),
                ]
                for row in engine.inventory()
            ]
        )

        second = SecondCoder(self.project)
        self.sample_table.fill(
            [
                [
                    f"#{row['record_id']}", row["title"],
                    (row["chosen_at"] or "").replace("T", " ").replace("Z", ""),
                    "yes" if row["coded"] else "not yet",
                ]
                for row in second.sample()
            ]
        )
        self.agreement_table.fill(
            [
                [
                    row["scope"], row["n"], row["n_agree"],
                    f"{row['percent_agreement']:.1%}",
                    "—" if row["kappa"] is None else f"{row['kappa']:.3f}",
                    "—" if row["pabak"] is None else f"{row['pabak']:.3f}",
                    (row["created_at"] or "").replace("T", " ").replace("Z", ""),
                ]
                for row in second.latest()
            ]
        )
        self.runs_table.fill(
            [
                [
                    run["status"], run["n_records"], run["n_relationships"],
                    run["model"], run["n_calls"], f"{run['cost_usd']:.4f}",
                    (run["started_at"] or "").replace("T", " ").replace("Z", ""),
                ]
                for run in engine.runs()
            ]
        )
