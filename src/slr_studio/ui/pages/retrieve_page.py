"""Stage 6: finding and attaching the full texts."""

from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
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

from ...fulltext.retrieval import RetrievalService
from ...fulltext.unpaywall import UnpaywallClient, UnpaywallError
from ..widgets import (
    DropArea, FlowLayout, SimpleTable, StopButton, n_of, quiet, section_label,
    set_empty_text,
)
from ..workers import Task
from .base import StagePage

__all__ = ["RetrievePage"]

_STATUS_LABELS = {
    "pending": "not yet",
    "retrieved": "retrieved",
    "not_retrieved": "not retrieved",
    "abstract_only": "abstract only",
}


class RetrievePage(StagePage):
    title = "Retrieve"
    subtitle = "Find the full texts and bring them into the project"

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._task: Task | None = None
        self._stop = False
        self._rows: list[dict] = []
        self._unmatched: list[dict] = []

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self._layout.addWidget(self.status_label)

        notice = QLabel(
            "The app finds links to free copies. It never downloads from a "
            "paywalled site, uses your university login or gets past a "
            "CAPTCHA. Open a link, check that you may read it, and save the "
            "file yourself."
        )
        notice.setWordWrap(True)
        notice.setStyleSheet("color: #445564;")
        self._layout.addWidget(notice)

        controls = FlowLayout()  # wraps instead of running off the edge
        self.lookup_button = QPushButton("Find open-access copies")
        self.lookup_button.setToolTip(
            "Asks Unpaywall, using the contact email on the Project page, "
            "where a free copy of each report is published."
        )
        self.lookup_button.clicked.connect(self._lookup)
        controls.addWidget(self.lookup_button)

        self.open_button = QPushButton("Open the selected link")
        self.open_button.clicked.connect(self._open_link)
        controls.addWidget(self.open_button)

        self.not_retrieved_button = QPushButton("Mark as not retrieved…")
        self.not_retrieved_button.clicked.connect(
            lambda: self._set_status("not_retrieved")
        )
        controls.addWidget(self.not_retrieved_button)

        self.rest_button = QPushButton("Mark the rest as not retrieved…")
        self.rest_button.setToolTip(
            "When you have every full text you can get: records every report "
            "still to find as not retrieved, with one reason, so you can move "
            "on to the full-text assessment.")
        self.rest_button.clicked.connect(self._mark_rest)
        controls.addWidget(self.rest_button)

        self.abstract_button = QPushButton("Abstract only…")
        self.abstract_button.clicked.connect(lambda: self._set_status("abstract_only"))
        controls.addWidget(self.abstract_button)

        self.stop_button = StopButton()
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._request_stop)
        controls.addWidget(self.stop_button)
        controls.addStretch(1)

        self.list_button = QPushButton("Download the list (Excel)…")
        self.list_button.setToolTip(
            "Every report to retrieve, with DOI and free-copy links and the file "
            "name to save each PDF under, as a spreadsheet to work from."
        )
        quiet(self.list_button)
        self.list_button.clicked.connect(self._download_list)
        controls.addWidget(self.list_button)
        self._layout.addLayout(controls)

        self.progress = QProgressBar()
        self.progress.hide()
        self._layout.addWidget(self.progress)

        self.drop = DropArea(
            "Drop the PDFs you have saved here",
            suffixes=(".pdf",),
            file_filter="PDF files (*.pdf);;All files (*)",
        )
        self.drop.files_dropped.connect(self._add_pdfs)
        self._layout.addWidget(self.drop)

        tabs = QTabWidget()
        tabs.addTab(self._build_list_tab(), "Reports sought")
        tabs.addTab(self._build_unmatched_tab(), "Files to match by hand")
        self._tabs = tabs
        self._layout.addWidget(tabs, 1)

    # -- tabs --------------------------------------------------------------

    def _build_list_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.record_list = QListWidget()
        set_empty_text(self.record_list, "No records need a full text yet")
        self.record_list.setMaximumWidth(330)
        self.record_list.setWordWrap(True)
        self.record_list.setHorizontalScrollBarPolicy(  # its text wraps
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.record_list.setMinimumWidth(190)
        self.record_list.currentRowChanged.connect(self._show_record)
        splitter.addWidget(self.record_list)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 0, 0, 0)
        self.record_view = QTextBrowser()
        set_empty_text(self.record_view, "Choose a record on the left")
        self.record_view.setOpenExternalLinks(True)
        right_layout.addWidget(self.record_view, 1)

        right_layout.addWidget(section_label("Where a free copy is published"))
        self.links_table = SimpleTable(
            ["Link", "Host", "Version", "Licence", "Best"], stretch_columns=[0]
        )
        self.links_table.fit_to_rows(6)
        right_layout.addWidget(self.links_table)

        splitter.addWidget(right)
        splitter.setSizes([330, 730])
        layout.addWidget(splitter, 1)
        return page

    def _build_unmatched_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        hint = QLabel(
            "The app could not tell which record these files belong to. "
            "Nothing is attached until you choose."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #445564;")
        layout.addWidget(hint)

        self.unmatched_list = QListWidget()
        set_empty_text(self.unmatched_list, "No files to match")
        self.unmatched_list.setWordWrap(True)
        self.unmatched_list.setHorizontalScrollBarPolicy(  # its text wraps
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.unmatched_list.currentRowChanged.connect(self._show_unmatched)
        layout.addWidget(self.unmatched_list, 1)

        self.unmatched_detail = QLabel()
        self.unmatched_detail.setWordWrap(True)
        self.unmatched_detail.setStyleSheet("color: #445564;")
        layout.addWidget(self.unmatched_detail)

        row = QHBoxLayout()
        row.addWidget(QLabel("Belongs to"))
        self.match_combo = QComboBox()
        self.match_combo.setMinimumWidth(420)
        row.addWidget(self.match_combo, 1)
        self.match_button = QPushButton("Attach to this record")
        self.match_button.clicked.connect(self._match_selected)
        row.addWidget(self.match_button)
        self.discard_button = QPushButton("Not part of this review")
        self.discard_button.clicked.connect(self._discard_selected)
        row.addWidget(self.discard_button)
        layout.addLayout(row)
        return page

    # -- service -----------------------------------------------------------

    def _service(self) -> RetrievalService:
        return RetrievalService(self.project)

    def _busy(self, busy: bool) -> None:
        for button in (self.lookup_button, self.not_retrieved_button,
                       self.abstract_button, self.rest_button):
            button.setEnabled(not busy)
        self.drop.setEnabled(not busy)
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

    def _start(self, fn, *args, **kwargs) -> None:
        if self._task is not None and self._task.isRunning():
            return
        self._busy(True)
        task = Task(fn, *args, **kwargs)
        task.succeeded.connect(self._done)
        task.failed.connect(self._failed)
        task.finished.connect(lambda: self._busy(False))
        self._task = task
        task.start()

    def _done(self, result) -> None:
        self.progress.hide()
        if isinstance(result, dict):
            self.status_message.emit(
                f"Looked up {n_of(result.get('n_looked_up', 0), 'DOI')}; "
                f"{result.get('n_open_access', 0)} have a free copy; "
                f"{result.get('n_errors', 0)} could not be checked."
            )
        elif isinstance(result, list):
            again = [o for o in result if o.already_attached]
            matched = sum(1 for o in result if o.matched and not o.already_attached)
            second = [o for o in result if o.held_as_second_copy]
            unmatched = [o for o in result if not o.matched]
            summary = (
                f"Added {n_of(len(result), 'file')}: {matched} matched automatically"
                + (f", {len(again)} were already attached (skipped)" if again else "")
                + (f", {len(second)} second copies held back" if second else "")
                + (f", {len(unmatched) - len(second)} need matching by hand"
                   if len(unmatched) > len(second) else "")
                + "."
            )
            self.status_message.emit(summary)
            if unmatched:
                shown = [o.message for o in unmatched[:8]]
                if len(unmatched) > 8:
                    shown.append(f"…and {len(unmatched) - 8} more on the "
                                 "'Files to match by hand' tab.")
                QMessageBox.information(
                    self, "Some files need you",
                    summary + "\n\n" + "\n\n".join(shown),
                )
                self._tabs.setCurrentIndex(1)
        self.refresh()
        self.data_changed.emit()

    def _failed(self, message: str) -> None:
        self.progress.hide()
        QMessageBox.critical(self, "Retrieval stopped", message)

    # -- actions -----------------------------------------------------------

    def _lookup(self) -> None:
        if self.project is None:
            return
        email = (self.project.info().get("contact_email") or "").strip()
        if not email:
            # Asked for here, where it is needed, rather than leaving the
            # button greyed out with the reason in small print elsewhere.
            email, ok = QInputDialog.getText(
                self, "Email for Unpaywall",
                "Unpaywall, the free service that finds legal open-access "
                "copies, asks everyone who uses it for a contact email.\n\n"
                "Only the records' DOIs and this email are sent to Unpaywall; "
                "no titles, abstracts or decisions. The email is saved with "
                "this review.\n\nYour email:",
            )
            email = (email or "").strip()
            if not ok or not email:
                return
            if "@" not in email or "." not in email.split("@")[-1]:
                QMessageBox.warning(self, "Not an email address",
                                    f"{email!r} does not look like an email address.")
                return
            self.project.update_info(contact_email=email)
        try:
            client = UnpaywallClient(email)
        except UnpaywallError as exc:
            QMessageBox.warning(self, "An email address is needed", str(exc))
            return
        service = self._service()
        self._start(
            service.find_open_access,
            client=client,
            on_progress=self._progress,
            should_stop=lambda: self._stop,
        )

    def _download_list(self) -> None:
        if self.project is None:
            return
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtWidgets import QFileDialog

        from ...exports import write_retrieval_list

        default = str(self.project.exports_dir / "retrieval-list.xlsx")
        target, _ = QFileDialog.getSaveFileName(
            self, "Save the list of reports to retrieve", default,
            "Excel workbook (*.xlsx)",
        )
        if not target:
            return
        if not target.lower().endswith(".xlsx"):
            target += ".xlsx"
        try:
            path = write_retrieval_list(self.project, target)
        except PermissionError:
            QMessageBox.warning(
                self, "Could not save the list",
                "The file is open in another program, probably Excel. Close it "
                "and try again, or save under another name.",
            )
            return
        except Exception as exc:
            QMessageBox.critical(self, "Could not save the list", str(exc))
            return
        box = QMessageBox(self)
        box.setWindowTitle("List saved")
        box.setText(f"Saved as {path.name}.")
        box.setInformativeText(
            "Work down the orange rows: open each free copy or DOI link, save "
            "the PDF under the name in 'Save the PDF as', then drop the files "
            "here. The R-number in the name ties each file to its record."
        )
        open_button = box.addButton("Open it", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is open_button:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        self.status_message.emit(f"Retrieval list saved as {path.name}.")

    def _add_pdfs(self, paths: list[str]) -> None:
        if self.project is None or not paths:
            return
        service = self._service()
        self._start(service.attach_many, list(paths), on_progress=self._progress)

    def _selected_record(self) -> dict | None:
        row = self.record_list.currentRow()
        if row < 0 or row >= len(self._rows):
            return None
        return self._rows[row]

    def _open_link(self) -> None:
        record = self._selected_record()
        if record is None:
            return
        links = [loc["url"] for loc in record["oa_locations"]] or [record["doi_link"]]
        links = [link for link in links if link]
        if not links:
            QMessageBox.information(
                self, "No link", "This record has no DOI and no known free copy."
            )
            return
        QDesktopServices.openUrl(QUrl(links[0]))

    def _set_status(self, status: str) -> None:
        record = self._selected_record()
        if record is None or self.project is None:
            return
        prompt = (
            "Why could the full text not be retrieved?"
            if status == "not_retrieved"
            else "Why is only the abstract available?"
        )
        reason, ok = QInputDialog.getText(
            self, "Reason required",
            f"{prompt}\n\nPRISMA asks for the reports not retrieved and why.",
        )
        if not ok or not reason.strip():
            return
        self._service().set_status(record["id"], status, reason=reason.strip())
        self.status_message.emit(
            f"Record {record['id']} marked as {_STATUS_LABELS[status]}."
        )
        self.refresh()
        self.data_changed.emit()

    def _mark_rest(self) -> None:
        if self.project is None:
            return
        service = self._service()
        rest = service.still_to_find()
        if not rest:
            QMessageBox.information(
                self, "Nothing left to find",
                "Every report sought is already attached or accounted for.")
            return
        sample = "\n".join(
            f"  #{r['id']}  {(r['title'] or '')[:70]}" for r in rest[:12])
        more = f"\n  …and {len(rest) - 12} more" if len(rest) > 12 else ""
        reasons = [
            "Not available open access or through the institution's subscriptions",
            "Not available open access, through the institution, or from the authors on request",
            "No full text exists (conference abstract or record only)",
        ]
        reason, ok = QInputDialog.getItem(
            self, "Mark the rest as not retrieved",
            f"{n_of(len(rest), 'report')} are still to find:\n{sample}{more}\n\n"
            "They will be reported in PRISMA as 'reports not retrieved', with "
            "this reason. Choose one or type your own. If a full text turns up "
            "later, attach it and it counts as retrieved.\n\nReason:",
            reasons, 0, True,
        )
        if not ok or not reason.strip():
            return
        n = service.mark_rest_not_retrieved(reason)
        self.status_message.emit(
            f"{n_of(n, 'report')} marked as not retrieved. Next: the full-text assessment.")
        self.refresh()
        self.data_changed.emit()

    def _match_selected(self) -> None:
        row = self.unmatched_list.currentRow()
        if self.project is None or row < 0 or row >= len(self._unmatched):
            return
        record_id = self.match_combo.currentData()
        if record_id is None:
            QMessageBox.information(
                self, "Choose a record", "Pick the record this file belongs to."
            )
            return
        item = self._unmatched[row]
        service = self._service()
        current = service.current_file(int(record_id))
        if current is not None and current["file_sha256"] != item["file_sha256"]:
            box = QMessageBox(self)
            box.setWindowTitle("This paper already has a full text")
            box.setIcon(QMessageBox.Question)
            box.setText(
                f"Record {record_id} already has a full text: {current['filename']}"
                f" ({current['n_pages']} pages).\n\n"
                f"Keep that file, or replace it with {item['filename']}?"
            )
            box.setInformativeText(
                "Keep the publisher's version of record where you have it. "
                "Either way the choice is written to the audit trail."
            )
            keep = box.addButton("Keep the current file", QMessageBox.AcceptRole)
            replace = box.addButton("Replace it", QMessageBox.DestructiveRole)
            box.addButton(QMessageBox.Cancel)
            box.setDefaultButton(keep)
            box.exec()
            if box.clickedButton() is keep:
                service.discard_unmatched(
                    item["id"],
                    f"a second copy of record {record_id}; kept {current['filename']}",
                )
                self.status_message.emit(
                    f"Kept {current['filename']} for record {record_id}; "
                    f"{item['filename']} set aside."
                )
                self.refresh()
                self.data_changed.emit()
                return
            if box.clickedButton() is not replace:
                return
        outcome = service.resolve_unmatched(item["id"], int(record_id))
        self.status_message.emit(outcome.message)
        self.refresh()
        self.data_changed.emit()

    def _discard_selected(self) -> None:
        row = self.unmatched_list.currentRow()
        if self.project is None or row < 0 or row >= len(self._unmatched):
            return
        reason, ok = QInputDialog.getText(
            self, "Set this file aside",
            "Why is this file not part of the review?",
        )
        if not ok:
            return
        self._service().discard_unmatched(self._unmatched[row]["id"], reason.strip())
        self.refresh()
        self.data_changed.emit()

    # -- display -----------------------------------------------------------

    def _show_record(self, row: int) -> None:
        if row < 0 or row >= len(self._rows):
            self.record_view.clear()
            self.links_table.fill([])
            return
        record = self._rows[row]

        def esc(value: object) -> str:
            return html.escape("" if value is None else str(value))

        status = _STATUS_LABELS.get(record.get("status") or "pending", "not yet")
        meta = [
            ("Year", record.get("year")),
            ("Publication", record.get("journal")),
            ("Authors", "; ".join(str(a) for a in record.get("authors") or [])),
            ("Screened as", record.get("screening_decision")),
            ("Full text", status + (f" — {record['reason']}" if record.get("reason") else "")),
        ]
        if record.get("filename"):
            meta.append(("File", f"{record['filename']} ({record['n_pages']} pages)"))
        rows = "".join(
            f"<tr><td style='color:#445564;padding-right:10px;white-space:nowrap'>"
            f"{esc(k)}</td><td>{esc(v)}</td></tr>"
            for k, v in meta
        )
        link = record.get("doi_link")
        link_html = (
            f"<p><a href='{esc(link)}'>{esc(link)}</a></p>" if link else
            "<p style='color:#445564'>This record has no DOI.</p>"
        )
        self.record_view.setHtml(
            f"<h3 style='margin:0 0 8px 0'>{esc(record.get('title'))}</h3>"
            f"<table style='font-size:12px'>{rows}</table>{link_html}"
        )
        self.links_table.fill(
            [
                [
                    loc["url"], loc["host_type"] or "—", loc["version"] or "—",
                    loc["license"] or "—", "yes" if loc["is_best"] else "",
                ]
                for loc in record["oa_locations"]
            ]
        )

    def _show_unmatched(self, row: int) -> None:
        if row < 0 or row >= len(self._unmatched):
            self.unmatched_detail.clear()
            return
        item = self._unmatched[row]
        parts = [f"{item['filename']}"]
        if item["detected_doi"]:
            parts.append(f"DOI read from the file: {item['detected_doi']}")
        if item["detected_title"]:
            parts.append(f"Title read from the file: {item['detected_title']}")
        if item["best_guess_record_id"]:
            parts.append(
                f"Closest record: {item['best_guess_record_id']} "
                f"({item['best_guess_score']:.0%} title similarity) — "
                f"{item['guess_title'] or ''}"
            )
        else:
            parts.append("No record came close enough to suggest.")
        if item["best_guess_record_id"] and self.project is not None:
            current = self._service().current_file(int(item["best_guess_record_id"]))
            if current is not None:
                parts.append(
                    f"That record already has a full text: {current['filename']} "
                    f"({current['n_pages']} pages). Attaching asks whether to "
                    "keep it or replace it."
                )
        self.unmatched_detail.setText("\n".join(parts))
        if item["best_guess_record_id"]:
            index = self.match_combo.findData(item["best_guess_record_id"])
            if index >= 0:
                self.match_combo.setCurrentIndex(index)

    def refresh(self) -> None:
        if self.project is None:
            self._rows = []
            self.record_list.clear()
            self.status_label.setText("")
            return
        service = self._service()
        summary = service.summary()
        email = summary.get("contact_email") or ""
        # Always available: without an email, pressing it asks for one.
        self.lookup_button.setEnabled(True)
        self.status_label.setText(
            f"{n_of(summary.get('n_sought', 0), 'report')} sought · "
            f"{summary.get('n_retrieved', 0)} retrieved · "
            f"{summary.get('n_not_retrieved', 0)} not retrieved · "
            f"{summary.get('n_abstract_only', 0)} abstract only · "
            f"{summary.get('n_pending', 0)} still to find · "
            f"{n_of(summary.get('n_unmatched_pdfs', 0), 'file')} to match"
            + ("" if email else "  —  Find open-access copies will ask for "
                               "the contact email Unpaywall requires")
        )

        self._rows = service.retrieval_list()
        self.record_list.clear()
        for record in self._rows:
            status = _STATUS_LABELS.get(record.get("status") or "pending", "")
            self.record_list.addItem(
                QListWidgetItem(
                    f"#{record['id']}  [{status}]\n{(record.get('title') or '')[:70]}"
                )
            )
        if self._rows:
            self.record_list.setCurrentRow(0)
        else:
            self._show_record(-1)

        self.match_combo.clear()
        for record in self._rows:
            self.match_combo.addItem(
                f"#{record['id']}  {(record.get('title') or '')[:70]}", record["id"]
            )

        self._unmatched = service.unmatched()
        self.unmatched_list.clear()
        for item in self._unmatched:
            label = f"{item['filename']}\n{item['detected_title'][:70]}"
            guess = item["best_guess_record_id"]
            if guess and service.current_file(int(guess)) is not None:
                label = f"[second copy of record {guess}]  " + label
            self.unmatched_list.addItem(QListWidgetItem(label))
        has_unmatched = bool(self._unmatched)
        self.match_button.setEnabled(has_unmatched)
        self.discard_button.setEnabled(has_unmatched)
        if has_unmatched:
            self.unmatched_list.setCurrentRow(0)
        else:
            self._show_unmatched(-1)
