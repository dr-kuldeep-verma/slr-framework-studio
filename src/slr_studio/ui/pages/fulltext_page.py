"""Stage 7: assessing retrieved reports for eligibility."""

from __future__ import annotations

import html
from collections import Counter

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ...ai.client import AIClient
from ...ai.settings import load_settings, provider_from_settings
from ...core.protocol import ProtocolError
from ...fulltext import EligibilityEngine, EligibilitySettings
from ...fulltext.decision_list import read_exclusion_list
from ...fulltext.engine import EligibilityError
from ..dialogs import NewCodesDialog, confirm_cost
from ..widgets import (
    FlowLayout, SimpleTable, StopButton, mark_who, n_of, section_label, set_empty_text,
)
from ..workers import Task
from .base import StagePage

__all__ = ["FullTextPage"]

OTHER_CODE = "Other"

_REASON_LABELS = {
    "quote_failed": "Quotation not found",
    "unclear": "Assessor unsure",
    "conflict": "Needs a second look",
    "confirm_inclusion": "Confirm inclusion",
}


class FullTextPage(StagePage):
    title = "Full-text"
    subtitle = (
        "Each report checked against your criteria, with the page the "
        "decision rests on"
    )

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._task: Task | None = None
        self._code_task: Task | None = None
        self._stop = False
        self._rechecked = None
        self._queue: list[dict] = []

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self._layout.addWidget(self.status_label)

        self.blocker_label = QLabel()
        self.blocker_label.setWordWrap(True)
        self.blocker_label.setObjectName("blockerLabel")
        self.blocker_label.hide()
        self._layout.addWidget(self.blocker_label)

        controls = FlowLayout()  # wraps instead of running off the edge
        self.run_button = QPushButton("Assess retrieved reports")
        self.run_button.clicked.connect(self._run)
        controls.addWidget(self.run_button)
        self.accept_button = QPushButton("Accept all inclusions…")
        self.accept_button.setToolTip(
            "Add every report the AI included to the review in one step.")
        self.accept_button.clicked.connect(self._accept_inclusions)
        controls.addWidget(self.accept_button)
        self.settle_button = QPushButton("Let the AI settle the unsure ones…")
        self.settle_button.setToolTip(
            "The AI reads each unclear report in full and includes it, or "
            "excludes it with a code.")
        self.settle_button.clicked.connect(self._settle_unclear)
        controls.addWidget(self.settle_button)
        self.stop_button = StopButton()
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._request_stop)
        controls.addWidget(self.stop_button)
        controls.addStretch(1)
        self._layout.addLayout(controls)

        self.progress = QProgressBar()
        self.progress.hide()
        self._layout.addWidget(self.progress)

        tabs = QTabWidget()
        tabs.addTab(self._build_queue_tab(), "Needs your decision")
        tabs.addTab(self._build_included_tab(), "Included studies")
        self._layout.addWidget(tabs, 1)

    def _build_queue_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)

        hint = QLabel(
            "Reports the AI was unsure of. An exclusion here goes into the "
            "PRISMA diagram. The page the AI quoted is shown below the "
            "assessment."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #445564;")
        layout.addWidget(hint)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.queue_list = QListWidget()
        set_empty_text(self.queue_list, "Nothing is waiting for you")
        self.queue_list.setMaximumWidth(300)
        self.queue_list.setWordWrap(True)
        self.queue_list.setHorizontalScrollBarPolicy(  # its text wraps
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.queue_list.setMinimumWidth(190)
        self.queue_list.currentRowChanged.connect(self._show_item)
        splitter.addWidget(self.queue_list)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 0, 0, 0)

        self.record_view = QTextBrowser()
        set_empty_text(self.record_view, "Choose a report on the left to read its record")
        self.record_view.setMaximumHeight(170)
        right_layout.addWidget(self.record_view)

        right_layout.addWidget(section_label("The assessment"))
        self.assessment_table = SimpleTable(
            ["Assessor", "Decision", "Code", "Reason", "Quotation", "Page", "Checked"],
            stretch_columns=[3, 4],
        )
        self.assessment_table.fit_to_rows(4)
        right_layout.addWidget(self.assessment_table)

        self.page_label = section_label("The cited page")
        right_layout.addWidget(self.page_label)
        self.page_view = QTextBrowser()
        set_empty_text(self.page_view, "The page the AI quoted appears here, with the passage marked")
        right_layout.addWidget(self.page_view, 1)

        decision_row = QHBoxLayout()
        decision_row.addWidget(QLabel("Exclusion code"))
        self.code_combo = QComboBox()
        self.code_combo.setMinimumWidth(190)
        decision_row.addWidget(self.code_combo)
        self.new_codes_button = QPushButton("Add codes (AI)…")
        self.new_codes_button.setToolTip(
            "The AI proposes exclusion codes your list lacks (one call). You "
            "choose and edit them; the protocol is amended with your reason.")
        self.new_codes_button.clicked.connect(self._propose_codes)
        decision_row.addWidget(self.new_codes_button)
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("Reason (recorded with your decision)")
        decision_row.addWidget(self.note_edit, 1)
        right_layout.addLayout(decision_row)
        self.code_note = QLabel()
        self.code_note.setWordWrap(True)
        self.code_note.setStyleSheet("color: #445564;")
        right_layout.addWidget(self.code_note)

        buttons = QHBoxLayout()
        self.include_button = QPushButton("Include in the review")
        self.include_button.clicked.connect(lambda: self._resolve("include"))
        buttons.addWidget(self.include_button)
        self.exclude_button = QPushButton("Exclude")
        self.exclude_button.clicked.connect(lambda: self._resolve("exclude"))
        buttons.addWidget(self.exclude_button)
        self.unclear_button = QPushButton("Still unclear")
        self.unclear_button.clicked.connect(lambda: self._resolve("unclear"))
        buttons.addWidget(self.unclear_button)
        right_layout.addLayout(buttons)

        splitter.addWidget(right)
        splitter.setSizes([300, 760])
        layout.addWidget(splitter, 1)
        return page

    def _build_included_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.addWidget(section_label("The studies the synthesis will be built from"))
        self.included_table = SimpleTable(["Record", "Meets", "Year", "Title", "Journal", "DOI"],
                                          stretch_columns=[3])
        self.included_table.setMinimumHeight(260)
        layout.addWidget(self.included_table, 1)
        row = FlowLayout()
        self.exclude_selected_button = QPushButton("Exclude the selected…")
        self.exclude_selected_button.setToolTip(
            "Click a study, or several with Ctrl or Shift. Anything extracted from "
            "them leaves the synthesis, and comes back if you include them again.")
        self.exclude_selected_button.clicked.connect(self._exclude_selected)
        row.addWidget(self.exclude_selected_button)
        self.exclude_list_button = QPushButton("Exclude from an Excel list…")
        self.exclude_list_button.setToolTip(
            "A sheet with the columns ID, Code and Reason, one study a row.")
        self.exclude_list_button.clicked.connect(self._exclude_from_list)
        row.addWidget(self.exclude_list_button)
        layout.addLayout(row)

        layout.addWidget(section_label("Excluded at full text, with reasons"))
        self.exclusion_table = SimpleTable(["Code", "Criterion", "Reports"])
        self.exclusion_table.fit_to_rows(8)
        layout.addWidget(self.exclusion_table)

        layout.addWidget(section_label("Runs"))
        self.runs_table = SimpleTable(
            ["Status", "Reports", "Model", "Calls", "Cost (USD)", "Started"]
        )
        self.runs_table.fit_to_rows(5)
        layout.addWidget(self.runs_table)
        return page

    # -- engine ------------------------------------------------------------

    def _engine(self) -> EligibilityEngine:
        settings = load_settings(self.project)
        client = AIClient(
            self.project,
            provider_from_settings(settings),
            stage="fulltext",
            use_cache=settings.use_cache,
        )
        return EligibilityEngine(
            self.project, client, EligibilitySettings(
                budget_usd=settings.budget_usd, trim=settings.save_tokens)
        )

    def _busy(self, busy: bool) -> None:
        self.run_button.setEnabled(not busy)
        for button in (self.accept_button, self.settle_button):
            button.setEnabled(not busy and button.property("wanted") is not False)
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
            estimate = engine.estimate()
        except EligibilityError as exc:
            QMessageBox.warning(self, "Cannot assess yet", str(exc))
            return
        except Exception as exc:
            QMessageBox.critical(self, "Cannot assess yet", str(exc))
            return
        if estimate.n_calls == 0 and estimate.n_cached == 0:
            QMessageBox.information(
                self, "Nothing to assess",
                "Every retrieved report already has an eligibility decision. "
                "Add more PDFs on the Retrieve page first.",
            )
            return
        if not confirm_cost(estimate, "Assess retrieved reports", self):
            return
        self._start_run(engine)

    def _start_run(self, engine, **options) -> None:
        if self._task is not None and self._task.isRunning():
            return
        self._busy(True)
        task = Task(
            engine.run, on_progress=self._progress, should_stop=lambda: self._stop,
            **options,
        )
        task.succeeded.connect(self._done)
        task.failed.connect(self._failed)
        task.finished.connect(lambda: self._busy(False))
        self._task = task
        task.start()

    def _settle_unclear(self) -> None:
        if self.project is None:
            return
        try:
            engine = self._engine()
            n = len(engine.unclear_to_settle())
            estimate = engine.estimate_second_look() if n else None
        except Exception as exc:
            QMessageBox.critical(self, "Cannot do that yet", str(exc))
            return
        if not n:
            QMessageBox.information(self, "Nothing to settle", "No report is unclear.")
            return
        answer = QMessageBox.question(
            self, "Let the AI settle the unsure ones",
            f"{n_of(n, 'report')} are unclear. The AI reads each one again, this time "
            "the whole paper, and either includes it or excludes it under the "
            "first code it fails. If the paper never shows that it meets a "
            "criterion, it is excluded under that criterion's code.\n\n"
            "Only a file that is the wrong paper, or cannot be read, stays with "
            "you. Its decisions replace the 'unclear', including your own, and "
            "the AI-use statement reports it.\n\nGo ahead?",
        )
        if answer == QMessageBox.StandardButton.Yes and confirm_cost(
                estimate, "Second look at unsure reports", self):
            self._start_run(engine, second_look=True)

    def _accept_inclusions(self) -> None:
        if self.project is None:
            return
        engine = self._engine()
        n = len(engine.inclusions_to_confirm())
        if not n:
            QMessageBox.information(
                self, "Nothing to accept", "No inclusion is waiting for you.")
            return
        suggested = min(20, n // 2)
        keep, ok = QInputDialog.getInt(
            self, "Accept all inclusions",
            f"The AI included {n_of(n, 'report')} as meeting {engine.inclusion_codes()}, "
            "each with a quotation found on the page it cites. Accepting them "
            "adds them to the review and to the next step.\n\n"
            "Your Methods section will say they were accepted together. Checking "
            "a random few yourself lets you report how often the AI was right.\n\n"
            "How many should stay here for you to check? (0 accepts all)",
            suggested, 0, n)
        if not ok:
            return
        accepted = engine.accept_inclusions(keep=keep)
        self.status_message.emit(
            f"{n_of(accepted, 'report')} added to the review; {n - accepted} left for you to check.")
        self.refresh()
        self.data_changed.emit()

    def _done(self, outcome) -> None:
        self.progress.hide()
        self.status_message.emit(
            f"Assessed {n_of(outcome.n_done, 'report')}; "
            f"{n_of(outcome.n_quotes_on_cited_page, 'quotation')} verified on the "
            f"page cited; {outcome.n_queued} waiting for you."
        )
        for message in outcome.messages:
            QMessageBox.warning(self, "Full-text assessment", message)
        self.refresh()
        self.data_changed.emit()

    def _failed(self, message: str) -> None:
        self.progress.hide()
        QMessageBox.critical(self, "Assessment stopped", message)

    # -- the queue ---------------------------------------------------------

    def _resolve(self, decision: str) -> None:
        row = self.queue_list.currentRow()
        if self.project is None or row < 0 or row >= len(self._queue):
            return
        if self._code_task is not None and self._code_task.isRunning():
            return
        item = self._queue[row]
        code = str(self.code_combo.currentData() or "")
        if decision == "exclude" and not code:
            self._find_code(item["record_id"])
            return
        self._record(item["record_id"], decision, code, self.note_edit.text().strip())

    def _find_code(self, record_id: int) -> None:
        """Nothing on file names a code: have the model name it, then confirm."""
        if self._task is not None and self._task.isRunning():
            QMessageBox.information(
                self, "Choose the exclusion code",
                "The assessment is still running, so the AI cannot be asked for "
                "the code just now. Choose it from the Exclusion code list.")
            return
        note = self.note_edit.text().strip()
        try:
            engine = self._engine()
        except Exception as exc:
            QMessageBox.warning(self, "Choose the exclusion code", str(exc))
            return
        self._deciding(False)
        self.code_note.setText("Finding the exclusion code…")
        task = Task(engine.choose_code, record_id, note)
        task.succeeded.connect(lambda choice: self._code_found(record_id, note, choice))
        task.failed.connect(self._code_failed)
        self._code_task = task
        task.start()

    def _deciding(self, on: bool) -> None:
        for widget in (self.include_button, self.exclude_button, self.unclear_button,
                       self.queue_list, self.code_combo, self.note_edit,
                       self.new_codes_button):
            widget.setEnabled(on)

    def _code_failed(self, message: str) -> None:
        self._deciding(bool(self._queue))
        self.code_note.setText("Choose the exclusion code from the list.")
        QMessageBox.warning(
            self, "Choose the exclusion code",
            f"The AI could not name a code: {message}\n\nNothing was recorded. "
            "Choose the code from the list, then press Exclude.")

    def _code_found(self, record_id: int, note: str, choice) -> None:
        self._deciding(bool(self._queue))
        row = self.queue_list.currentRow()
        if not (0 <= row < len(self._queue)) or self._queue[row]["record_id"] != record_id:
            return
        index = self.code_combo.findData(choice.exclusion_code) if choice.exclusion_code else -1
        if index < 0:
            self.code_note.setText(
                "No code fits. The report may belong in the review; otherwise "
                "choose a code, Other with a reason, or Add codes (AI)…")
            answer = QMessageBox.question(
                self, "No exclusion code fits",
                "The AI found no code this report fails"
                + (f": {choice.reason}" if choice.reason else ".")
                + "\n\nNothing was recorded. A report that fails no criterion "
                "normally belongs in the review: press No, then Include.\n\n"
                "If your list is missing a rule that should apply to every "
                "report, shall the AI propose new codes?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._propose_codes()
            return
        self.code_combo.setCurrentIndex(index)
        self.code_note.setText(f"Selected by the AI: {choice.reason}")
        answer = QMessageBox.question(
            self, "Exclude this report?",
            f"Exclusion code: {self.code_combo.currentText()}\n\n{choice.reason}\n\n"
            "Exclude the report under this code? Press No to choose another.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._record(record_id, "exclude", choice.exclusion_code,
                         note or f"{choice.reason} (code named by the AI, "
                         "confirmed by the reviewer)".strip())

    # -- new codes ---------------------------------------------------------

    def _propose_codes(self) -> None:
        row = self.queue_list.currentRow()
        if self.project is None or not (0 <= row < len(self._queue)):
            return
        if any(t is not None and t.isRunning() for t in (self._task, self._code_task)):
            QMessageBox.information(
                self, "Add exclusion codes",
                "Wait for the AI to finish, or press Stop, then try again.")
            return
        note, ok = QInputDialog.getText(
            self, "Add exclusion codes",
            "What should the new code rule out? (You can leave this empty.)",
            text=self.note_edit.text().strip())
        if not ok:
            return
        try:
            engine = self._engine()
        except Exception as exc:
            QMessageBox.warning(self, "Add exclusion codes", str(exc))
            return
        self._deciding(False)
        self.code_note.setText("The AI is looking for rules your list lacks…")
        task = Task(engine.propose_codes, self._queue[row]["record_id"], note.strip())
        task.succeeded.connect(self._codes_proposed)
        task.failed.connect(self._proposal_failed)
        self._code_task = task
        task.start()

    def _proposal_failed(self, message: str) -> None:
        self._deciding(bool(self._queue))
        self.code_note.setText("")
        QMessageBox.warning(self, "Add exclusion codes",
                            f"The AI could not propose codes: {message}")

    def _codes_proposed(self, proposals) -> None:
        self._deciding(bool(self._queue))
        self.code_note.setText("")
        if self.project is None:
            return
        dialog = NewCodesDialog(
            proposals, amending=self.project.protocol.is_locked(), parent=self)
        if dialog.exec():
            self._add_codes(dialog.codes(), dialog.reason())

    def _add_codes(self, codes: list[dict[str, str]], reason: str) -> None:
        try:
            added = self.project.add_exclusion_codes(codes, reason=reason)
        except ProtocolError as exc:
            QMessageBox.warning(self, "The codes were not added", str(exc))
            return
        engine = self._engine()
        earlier = len(engine.judged_by_ai_only())
        if earlier:
            answer = QMessageBox.question(
                self, "Check the earlier reports too?",
                f"Added {', '.join(added)}. Reports assessed from now on use the "
                f"longer list.\n\n{n_of(earlier, 'report')} were kept or left unclear "
                "before it existed. For the review to treat every report alike "
                "they need assessing again. That is about "
                f"{earlier} more calls when you press Assess retrieved reports; "
                "nothing is sent now. Your own decisions and existing exclusions "
                "stay as they are.\n\nPut them back in line?",
            )
            if answer == QMessageBox.StandardButton.Yes:
                engine.reopen_for_new_codes()
        self.status_message.emit(f"Added {', '.join(added)} to the exclusion codes.")
        self.refresh()
        self.data_changed.emit()

    def _exclude_selected(self) -> None:
        if self.project is None:
            return
        rows = sorted({i.row() for i in self.included_table.selectedIndexes()})
        ids = [int(self.included_table.item(r, 0).text().lstrip("#")) for r in rows]
        if not ids:
            QMessageBox.information(self, "Nothing selected",
                                    "Click the studies to exclude in the table first.")
            return
        codes = {f"{c['code']}  {c['label']}": c["code"]
                 for c in self.project.exclusion_codes()}
        choice, ok = QInputDialog.getItem(
            self, "Exclude", f"Exclude {n_of(len(ids), 'study')} under which code?",
            list(codes), 0, False)
        if not ok:
            return
        reason, ok = QInputDialog.getText(
            self, "Exclude", "Why? This is kept with the decision.")
        if ok:
            self._exclude([(i, codes[choice], reason.strip()) for i in ids])

    def _exclude_from_list(self) -> None:
        if self.project is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Exclude from an Excel list", "", "Excel files (*.xlsx)")
        if not path:
            return
        try:
            items = read_exclusion_list(path, self._engine().included_records())
        except (EligibilityError, OSError) as exc:
            QMessageBox.warning(self, "Cannot use this list", str(exc))
            return
        self._exclude(items)

    def _exclude(self, items: list[tuple[int, str, str]]) -> None:
        tally = ", ".join(f"{code} {n}" for code, n in sorted(
            Counter(code for _, code, _ in items).items()))
        answer = QMessageBox.question(
            self, "Exclude these studies?",
            f"{n_of(len(items), 'included study')} will be excluded ({tally}). This is "
            "recorded as your decision.\n\nAnything extracted from them leaves the "
            "synthesis, and comes back if you include them again.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            n = self._engine().exclude_many(items)
        except EligibilityError as exc:
            QMessageBox.warning(self, "Nothing was excluded", str(exc))
            return
        self.status_message.emit(f"{n_of(n, 'study')} excluded.")
        self.refresh()
        self.data_changed.emit()

    def _record(self, record_id: int, decision: str, code: str, reason: str) -> None:
        if decision == "exclude" and code == OTHER_CODE and not reason:
            reason, ok = QInputDialog.getText(
                self, "Why is it excluded?",
                "'Other' needs the reason, in a few words. PRISMA reports it.")
            reason = (reason or "").strip()
            if not ok or not reason:
                return
        row = self.queue_list.currentRow()
        try:
            self._engine().resolve(
                record_id, decision, exclusion_code=code, reason=reason,
            )
        except EligibilityError as exc:
            QMessageBox.warning(self, "Cannot record that", str(exc))
            return
        self.note_edit.clear()
        self.status_message.emit(
            f"Report {record_id} recorded as {decision}"
            + (f" under {code}." if decision == "exclude" else "."))
        self.refresh()
        self.data_changed.emit()
        if self.queue_list.count():
            self.queue_list.setCurrentRow(min(max(row, 0), self.queue_list.count() - 1))

    def _show_item(self, row: int) -> None:
        if row < 0 or row >= len(self._queue):
            self.record_view.clear()
            self.assessment_table.fill([])
            self.page_view.clear()
            self.code_note.clear()
            return
        item = self._queue[row]
        self._select_code(item["record_id"])

        def esc(value: object) -> str:
            return html.escape("" if value is None else str(value))

        meta = [
            ("Year", item.get("year")),
            ("Publication", item.get("journal")),
            ("Authors", "; ".join(str(a) for a in item.get("authors") or [])),
            ("File", f"{item.get('filename') or '—'} ({item.get('n_pages') or 0} pages)"),
            ("Flagged because", item.get("review_reason") or item.get("detail")),
        ]
        rows = "".join(
            f"<tr><td style='color:#445564;padding-right:10px;white-space:nowrap'>"
            f"{esc(k)}</td><td>{esc(v)}</td></tr>"
            for k, v in meta
        )
        self.record_view.setHtml(
            f"<h3 style='margin:0 0 6px 0'>{esc(item.get('title'))}</h3>"
            f"<table style='font-size:12px'>{rows}</table>"
        )

        assessments = item.get("assessments", [])
        self.assessment_table.fill(
            [
                [
                    "AI" if a["reviewer_role"] == "assessor" else "You",
                    a["decision"],
                    a["exclusion_code"] or "—",
                    a["reason"],
                    a["quote"] or "—",
                    a["quote_page"] if a["quote_page"] else "—",
                    _quote_state(a),
                ]
                for a in assessments
            ]
        )
        mark_who(self.assessment_table, [
            "ai" if a["reviewer_role"] == "assessor" else "you" for a in assessments])

        cited = next(
            (a for a in reversed(assessments)  # the latest, after a reassessment
             if a["reviewer_role"] == "assessor" and a["quote_page"]),
            None,
        )
        if cited is None:
            self.page_label.setText("The cited page")
            self.page_view.setPlainText(
                "The assessment quoted nothing, so there is no page to show."
            )
            return
        page_no = cited["quote_found_on"] or cited["quote_page"]
        text = self._engine().page_text(item["record_id"], page_no)
        self.page_label.setText(
            f"PDF page {page_no}"
            + (
                " (where the quotation actually is)"
                if cited["quote_found_on"] and cited["quote_found_on"] != cited["quote_page"]
                else ""
            )
        )
        self.page_view.setHtml(_highlight(text, cited["quote"]))

    def _select_code(self, record_id: int) -> None:
        """Select the code already on file, so Exclude is one press."""
        code, source = self._engine().suggested_code(record_id)
        index = self.code_combo.findData(code) if code else -1
        self.code_combo.setCurrentIndex(max(index, 0))
        self.code_note.setText(
            f"{code} selected automatically, {source}. It is used only if you "
            "press Exclude; change it if another fits better."
            if index > 0 else
            "No code on file. If you press Exclude, the AI reads the report "
            "(one call) and names the code for you to confirm."
        )

    # -- display -----------------------------------------------------------

    def refresh(self) -> None:
        if self.project is None:
            self._queue = []
            self.queue_list.clear()
            self.status_label.setText("")
            return

        self.code_combo.clear()
        self.code_combo.addItem("— none —", "")
        for code in self.project.exclusion_codes():
            self.code_combo.addItem(f"{code['code']} {code['label']}", code["code"])
        self.code_combo.addItem("Other — give the reason", OTHER_CODE)

        try:
            engine = self._engine()
        except Exception as exc:
            self.blocker_label.setText(str(exc))
            self.blocker_label.show()
            return

        if self.project is not self._rechecked and not (
                self._task is not None and self._task.isRunning()):
            self._rechecked = self.project  # once per opened review
            fixed = engine.recheck_quotes()
            if fixed:
                self.status_message.emit(
                    f"{n_of(fixed, 'quotation')} once reported missing were found in "
                    "their reports on rechecking.")
        summary = engine.summary()
        locked = summary["protocol_locked"]
        self.blocker_label.setVisible(not locked)
        if not locked:
            self.blocker_label.setText(
                "The protocol has not been locked. An exclusion at full text "
                "is final and is reported in the PRISMA diagram, so it must "
                "be traceable to a fixed protocol."
            )
        self.run_button.setEnabled(locked)

        self.status_label.setText(
            f"{n_of(summary.get('n_retrieved', 0), 'report')} retrieved · "
            f"{summary.get('n_assessed', 0)} assessed · "
            f"{summary.get('n_included', 0)} included · "
            f"{summary.get('n_excluded', 0)} excluded · "
            f"{summary.get('n_unclear', 0)} unclear · "
            f"{summary.get('n_pending', 0)} still to assess · "
            f"{summary.get('n_awaiting_review', 0)} waiting for you"
            + (
                f" · {n_of(summary['quotes_not_found'], 'quotation')} not found in their report"
                if summary.get("quotes_not_found")
                else ""
            )
        )

        for button, n in ((self.accept_button, len(engine.inclusions_to_confirm())),
                          (self.settle_button, summary.get("n_unclear", 0))):
            button.setProperty("wanted", bool(n))
            button.setEnabled(bool(n) and locked and self.run_button.isEnabled())

        self._queue = engine.review_queue()
        self.queue_list.clear()
        for item in self._queue:
            self.queue_list.addItem(
                QListWidgetItem(
                    f"#{item['record_id']}  "
                    f"{_REASON_LABELS.get(item['reason'], item['reason'])}\n"
                    f"{(item.get('title') or '')[:65]}"
                )
            )
        has_items = bool(self._queue)
        for button in (self.include_button, self.exclude_button, self.unclear_button,
                       self.new_codes_button):
            button.setEnabled(has_items)
        if has_items:
            self.queue_list.setCurrentRow(0)
        else:
            self._show_item(-1)

        meets = engine.inclusion_codes()
        self.included_table.fill(
            [
                [
                    f"#{r['id']}", meets, r["year"], r["title"], r["journal"], r["doi"] or "—",
                ]
                for r in engine.included_records()
            ]
        )
        self.exclusion_table.fill(
            [[r["exclusion_code"], r["label"], r["n"]] for r in engine.exclusion_reasons()]
        )
        self.runs_table.fill(
            [
                [
                    run["status"], run["n_records"], run["model"], run["n_calls"],
                    f"{run['cost_usd']:.4f}",
                    (run["started_at"] or "").replace("T", " ").replace("Z", ""),
                ]
                for run in engine.runs()
            ]
        )


def _quote_state(assessment: dict) -> str:
    if not assessment["quote"]:
        return "no quotation"
    if assessment["quote_verified"]:
        return "on the cited page"
    if assessment["quote_found_on"]:
        return f"on page {assessment['quote_found_on']} instead"
    return "NOT IN THE REPORT"


def _highlight(text: str, quote: str) -> str:
    """Show the page with the quoted words marked.

    The span is located in the normalised form and mapped back, because a
    quotation almost always runs across a line break and a literal search
    would find nothing on exactly the pages it matters most.
    """
    from ...fulltext.pdf import locate_quote_span

    text = text or ""
    span = locate_quote_span(text, quote) if quote else None
    if span is None:
        return (
            "<pre style='white-space:pre-wrap;font-family:inherit'>"
            f"{html.escape(text)}</pre>"
        )
    start, end = span
    marked = (
        html.escape(text[:start])
        + "<mark style='background:#fff2a8'>"
        + html.escape(text[start:end])
        + "</mark>"
        + html.escape(text[end:])
    )
    return f"<pre style='white-space:pre-wrap;font-family:inherit'>{marked}</pre>"
