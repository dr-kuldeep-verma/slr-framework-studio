"""An assistant inside the application: ask how to do something, or what went wrong.

It answers from three things only: a short manual of the application, a
summary of where this review stands (counts per stage, the next step, the
chosen model, the latest errors in the error log) and the conversation so far.
It is not sent records, abstracts or full texts.

It can offer actions -- "Go to Retrieve", "Download the list (Excel)" -- but
an action runs only when the reviewer clicks it, and then does exactly what
the application's own button does, with that button's confirmations and
cost estimate. The assistant never decides a record, changes the protocol or
edits data by itself.

Every message is one AI call through the ordinary client, so it is logged
with the rest (stage "assistant") and counted in the AI-use statement.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

__all__ = [
    "ACTIONS",
    "Action",
    "AssistantAnswer",
    "AssistantSession",
    "MANUAL",
    "build_context",
]

PROMPT_VERSION = "assistant-1.0"


@dataclass(frozen=True)
class Action:
    id: str
    label: str
    what: str  # told to the model, so it offers the right one


_PAGES = [
    ("Project", "the protocol: aims, criteria, framework; lock it before screening"),
    ("Import", "bring in database exports (RIS, PubMed, EndNote XML, CSV)"),
    ("Deduplicate", "find and merge the same study found twice"),
    ("Screen", "pilot, screening by two AI screeners, records needing the reviewer"),
    ("Retrieve", "find and attach full-text PDFs"),
    ("Full-text", "judge each full text against the criteria"),
    ("Extract", "extract study details and relationships with quotations"),
    ("Synthesise", "codebook, mapping, directions, datasets, graded evidence"),
    ("Framework", "themes, propositions and framework figures"),
    ("Gap Finder", "research gaps and agenda"),
    ("Write", "draft the paper section by section from the graded evidence, edit it, save it as Word"),
    ("Export", "PRISMA diagram, tables, methods text, AI-use statement"),
]

ACTIONS: dict[str, Action] = {
    **{
        f"go:{page}": Action(f"go:{page}", f"Go to {page}", f"open the {page} page ({what})")
        for page, what in _PAGES
    },
    "next_step": Action("next_step", "Show the next step", "show the next step and how to do it"),
    "model_settings": Action("model_settings", "Open Model settings",
                             "open Tools → Model settings to choose or fix the AI model"),
    "run_dedup": Action("run_dedup", "Run deduplication", "press Run deduplication"),
    "run_pilot": Action("run_pilot", "Run the pilot",
                        "press Run pilot on the Screen page (asks before using the model)"),
    "screen_all": Action("screen_all", "Screen all records",
                         "press Screen all records (shows the estimate first; resumes a paused run)"),
    "settle_unclear": Action("settle_unclear", "Let the AI settle unclear records",
                             "press Let the AI settle unclear records… (asks first)"),
    "find_open_access": Action("find_open_access", "Find open-access copies",
                               "press Find open-access copies on the Retrieve page"),
    "retrieval_list": Action("retrieval_list", "Download the list (Excel)",
                             "save the Excel list of papers to retrieve, with links and file names"),
    "screening_log": Action("screening_log", "Export the screening log",
                            "save the screening log as Excel"),
    "verify_audit": Action("verify_audit", "Verify the audit trail",
                           "check the hash-chained audit log for tampering"),
    "open_error_log": Action("open_error_log", "Open the error log",
                             "open the file where the application records unexpected errors"),
    "add_shortcuts": Action("add_shortcuts", "Add Desktop and Start-menu shortcuts",
                            "Windows: shortcuts so one click opens the app and it can be pinned"),
}

MANUAL = """\
SLR Framework Studio runs a systematic literature review on the reviewer's
own computer, stage by stage, in the left-hand list:
""" + "\n".join(f"- {page}: {what}." for page, what in _PAGES) + """

How it works, in brief:
- The protocol is locked before screening; later changes are amendments.
- Screening: a pilot first (the reviewer labels about 60 records; the AI
  screens the same ones; agreement is reported). Then two AI screeners read
  every record independently; disagreements go to an AI adjudicator. Records
  the abstract cannot settle go straight to full text. The reviewer is asked
  only about records with no usable abstract, an exclusion of a record a
  screener wanted, and a random audit of agreed decisions.
- "Let the AI settle unclear records…" on the Screen page re-reads unclear
  records and decides those the abstract allows; the rest go to full text.
- Retrieve: Find open-access copies (asks for an email Unpaywall requires;
  sends only DOIs). Download the list (Excel) gives links and a file name
  per paper (R0123 Smith 2024.pdf); PDFs saved under that name and dropped on
  the page attach to their record. The app never downloads from paywalled
  sites or uses a library login.
- Models (Tools → Model settings): free on this computer with Ollama; a
  ChatGPT subscription through Sign in with ChatGPT; or a pay-as-you-go API
  key (Anthropic, OpenAI or compatible). Runs pause at a spending or plan
  limit or a busy server and resume where they stopped.
- Everything is saved as it happens; closing the app loses nothing decided.
- A blue Next step bar under each page title says what to do next.
- Unexpected errors are written to an error log.
- Started from source with "Start SLR Framework Studio.bat"; the packaged
  dist\\SLRFrameworkStudio.exe does not pick up code changes until rebuilt.
  After new code arrives, close every copy of the app and start it again.
"""


class AssistantAnswer(BaseModel):
    reply: str = Field(description="The answer, in plain words, at most about 150 words.")
    actions: list[str] = Field(
        default_factory=list,
        description="Up to three action ids from the list, most useful first; may be empty.",
    )


def _one(db, sql: str) -> Any:
    try:
        return db.scalar(sql)
    except Exception:
        return None


def build_context(project, *, current_page: str = "") -> str:
    """Where the review stands, for the assistant. No records or abstracts."""
    from .. import __version__
    from ..ai.settings import load_settings
    from ..core.next_step import next_step

    lines = [f"Application version: {__version__}"]
    if project is None:
        lines.append("No review is open.")
        return "\n".join(lines)
    info = project.info()
    lines.append(f"Review: {info.get('title') or '(untitled)'}")
    lines.append(f"Framework: {info.get('framework_type') or '—'}")
    lines.append(f"Protocol locked: {'yes' if project.protocol.is_locked() else 'no'}")
    if current_page:
        lines.append(f"The reviewer is on the {current_page} page.")
    try:
        settings = load_settings(project)
        model = settings.resolved_model() or "(none chosen)"
        lines.append(
            f"Model: {settings.provider}, {model}"
            + (" — demonstration screener on" if settings.offline else "")
        )
    except Exception:
        pass
    views = {
        "Records": "v_prisma_identification",
        "Full text": "v_prisma_fulltext",
        "Extraction": "v_extraction_progress",
        "Synthesis": "v_synthesis_progress",
        "Framework": "v_framework_progress",
    }
    for label, view in views.items():
        try:
            row = project.db.query_one(f"SELECT * FROM {view}")
        except Exception:
            row = None
        if row:
            pairs = ", ".join(f"{k.removeprefix('n_')}={v}" for k, v in dict(row).items()
                              if v not in (None, "", 0))
            if pairs:
                lines.append(f"{label}: {pairs}")
    decided = project.db.query(
        "SELECT decision, COUNT(*) AS n FROM screening_status GROUP BY decision"
    ) if _one(project.db, "SELECT COUNT(*) FROM screening_status") else []
    if decided:
        lines.append("Screening: " + ", ".join(f"{r['decision']}={r['n']}" for r in decided))
    waiting = _one(project.db, "SELECT COUNT(*) FROM review_queue WHERE resolved_at IS NULL")
    if waiting:
        lines.append(f"Records waiting for the reviewer at screening: {waiting}")
    runs = project.db.query(
        "SELECT kind, status, note FROM screening_run ORDER BY id DESC LIMIT 2"
    ) if _one(project.db, "SELECT COUNT(*) FROM screening_run") else []
    for run in runs:
        lines.append(f"Last screening run: {run['kind']}, {run['status']}"
                     + (f" ({run['note'][:160]})" if run["note"] else ""))
    try:
        step = next_step(project)
        lines.append(f"Next step: {step.headline}"
                     + (f" ({step.progress})" if step.progress else "")
                     + f", on the {step.page} page")
    except Exception:
        pass
    lines += _recent_errors()
    return "\n".join(lines)


def _recent_errors(limit: int = 2, chars: int = 700, days: int = 7) -> list[str]:
    """The last few entries of the error log from the past week, shortened."""
    from datetime import datetime, timedelta, timezone

    from ..errorlog import log_path

    try:
        text = log_path().read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    out = []
    for entry in [e.strip() for e in text.split("\n=== ") if e.strip()][::-1]:
        head, _, body = entry.partition("\n")
        head = head.strip("= ").strip()
        try:
            when = datetime.strptime(head[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if when < cutoff:
            break
        last = [line for line in body.splitlines() if line.strip()][-1:] or [""]
        out.append(f"Error log ({head}): {last[0][:chars]}")
        if len(out) == limit:
            break
    return out[::-1]


def _system_prompt() -> str:
    actions = "\n".join(f"- {a.id}: {a.what}" for a in ACTIONS.values())
    return "\n\n".join([
        "You are the help assistant inside SLR Framework Studio, a desktop "
        "application for systematic literature reviews. You help the reviewer "
        "use it and get unstuck.",
        "THE APPLICATION\n" + MANUAL,
        "ACTIONS YOU MAY OFFER (by id; the reviewer clicks to run one)\n" + actions,
        "RULES\n"
        "- Answer from the manual and the review summary. If you do not know, "
        "say so; never invent buttons, menus or features.\n"
        "- Short and practical: at most about 150 words; numbered steps for "
        "how-to answers; name buttons exactly as the manual does.\n"
        "- Offer up to three actions that would do or start what you suggest. "
        "Never say you have done something: the reviewer runs actions.\n"
        "- You cannot change screening or other review decisions, the protocol "
        "or data, and must not suggest editing the project file by hand.\n"
        "- On a methodological question (what to include, how to report), "
        "give general guidance and say the reviewer decides.\n"
        "- When an error appears in the summary, explain it in plain words and "
        "the fix.\n"
        "- Reply in the language the reviewer writes in.\n"
        "- Answer as JSON: {\"reply\": \"...\", \"actions\": [\"id\", ...]}.",
    ])


@dataclass
class Turn:
    role: str  # "reviewer" or "assistant"
    text: str


@dataclass
class AssistantSession:
    """One conversation with the assistant about one review."""

    project: Any
    client: Any
    history: list[Turn] = field(default_factory=list)
    max_turns: int = 8

    def ask(self, question: str, *, current_page: str = "") -> AssistantAnswer:
        question = question.strip()
        if not question:
            raise ValueError("Type a question first.")
        recent = self.history[-self.max_turns:]
        conversation = "\n".join(
            f"{'Reviewer' if t.role == 'reviewer' else 'Assistant'}: {t.text}" for t in recent
        )
        user = "\n\n".join(filter(None, [
            "REVIEW SUMMARY\n" + build_context(self.project, current_page=current_page),
            ("CONVERSATION SO FAR\n" + conversation) if conversation else "",
            "QUESTION\n" + question,
        ]))
        result = self.client.ask(
            "assistant:chat",
            system=_system_prompt(),
            user=user,
            schema=AssistantAnswer,
            entity="assistant",
            entity_id=None,
            max_tokens=900,
        )
        answer: AssistantAnswer = result.value
        answer.actions = [a for a in answer.actions if a in ACTIONS][:3]
        self.history.append(Turn("reviewer", question))
        self.history.append(Turn("assistant", answer.reply))
        return answer
