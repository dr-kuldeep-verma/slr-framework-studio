"""The synthesis engine: from author labels to a graded inventory.

Seven steps, in a fixed order, each of which the human can stop at:

1. **Codebook.** The model proposes constructs from the objectives and the
   extracted labels. Nothing may be mapped until a person approves it.
2. **Mapping.** Each label is placed against a construct by what was
   measured. Doubtful placements are flagged and queued.
3. **Orientation.** The person fixes which pole of each construct counts as
   "more". This is never the model's decision: it determines the sign of
   every finding downstream.
4. **Harmonisation.** Every relationship is re-expressed against those
   orientations, and each sign flip is recorded with its reason.
5. **Linkage.** Reports that share a body of fieldwork are detected and,
   once the person confirms, collapsed into one dataset that votes once.
6. **Grading.** Votes are counted at dataset level and graded.
7. **Sensitivity and contradictions.** The same counting under different
   rules, and an explanation for each contested link.

The order is enforced, not merely documented: each step refuses to run until
the one before it has been done. The reason is that every step after the
codebook inherits its decisions, and a codebook changed after mapping would
leave mappings pointing at constructs that no longer mean what they meant.

This module does the orchestration and the database work. The counting rules
live in `grading.py` and the statistics in `stats.py`, both free of any
database, which is what lets the sensitivity analyses re-run the same rules
over a filtered set of votes.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, Iterable, Sequence

from ..ai.base import RateLimitError, ResponseFormatError
from ..ai.client import AIClient, BudgetExceeded, CostEstimate
from ..ai.providers import parse_json_object
from ..core.db import utc_now
from ..importers.normalise import normalise_title
from .direction import DirectionRules, Result, coefficient, count_links, effect_sign
from .grading import GradedLink, GradingRules, Vote, grade_link
from .linkage import score_shared_dataset
from .prompts import (
    PROMPT_VERSION,
    codebook_system,
    codebook_user,
    contradiction_system,
    contradiction_user,
    linkage_system,
    linkage_user,
    mapping_system,
    mapping_user,
)
from .schemas import (
    LabelMapping,
    RESIDUAL_CONSTRUCT,
    CodebookProposal,
    ContradictionExplanation,
    LinkageJudgement,
    MappingAnswer,
)

__all__ = [
    "SynthesisEngine",
    "SynthesisError",
    "SynthesisSettings",
    "StepOutcome",
]

ProgressFn = Callable[[int, int, str], None]
StopFn = Callable[[], bool]

#: Designs that describe other people's data rather than collecting any. They
#: are kept in the review and may be cited, but they do not get a vote: a
#: literature review agreeing with the studies it reviewed is not independent
#: evidence, it is the same evidence counted twice.
NON_VOTING_FAMILIES = ("review", "conceptual")


#: Words that begin like a reversal and are not one. Without this, "source
#: disclosure" or "understanding" had their finding's sign turned round.
_NOT_REVERSALS = re.compile(
    r"\b(?:dis(?:clos|count|cours|cuss|cover|play|tan[ct]|tinct|tribut|trict|crim|cret|crep|"
    r"posi|posab|cern|cipl|semin|ease|aster|sert|sect|patch)\w*"
    r"|un(?:derst|derl|dert|derg|i(?:que|t|ver|on|form|fi|later))\w*"
    r"|under\b|until\b|unless\b"
    r"|mis(?:sion|sing)\w*|anti(?:cipat|qu)\w*|nonverbal\w*)")


def _flip(direction: str) -> str:
    """The opposite sign. Anything that is not directional is unchanged."""
    return {"positive": "negative", "negative": "positive"}.get(direction, direction)


class SynthesisError(RuntimeError):
    pass


_UNANSWERED = "the model did not answer for this label"
#: The note put after each label in the question, which some models repeat.
_USED_AS = re.compile(r"\s*\(used as (\w+), \d+x\)\s*$")


def _by_label(mappings: Iterable[LabelMapping]) -> dict[tuple[str, str | None], LabelMapping]:
    """Answers by label, and by label and role where the answer repeats the role."""
    answers: dict[tuple[str, str | None], LabelMapping] = {}
    for mapping in mappings:
        note = _USED_AS.search(mapping.label)
        label = normalise_title(_USED_AS.sub("", mapping.label))
        answers.setdefault((label, None), mapping)
        if note:
            answers[(label, note[1])] = mapping
    return answers


def _answer_for(row: dict[str, Any], answers: dict) -> LabelMapping | None:
    label = normalise_title(row["label"])
    return answers.get((label, row["role"])) or answers.get((label, None))


@dataclass
class SynthesisSettings:
    max_tokens: int = 4000
    budget_usd: float | None = None
    #: Labels sent in one mapping call. Batched because a review has hundreds
    #: of labels and one call each would be slow and expensive, but kept small
    #: enough that the model is not asked to hold too much at once.
    mapping_batch: int = 12
    #: Batches of labels asked about at the same time.
    at_once: int = 3
    #: Below this the model's own confidence makes a mapping contestable.
    contestable_below: float = 0.70
    #: Pairs scoring at least this on the offline signals are put to the model.
    linkage_threshold: float = 0.45
    #: And at least this to be proposed to the human at all.
    linkage_propose_above: float = 0.55
    grading: GradingRules = field(default_factory=GradingRules)
    direction: DirectionRules = field(default_factory=DirectionRules)

    def as_dict(self) -> dict[str, Any]:
        return {
            "max_tokens": self.max_tokens,
            "budget_usd": self.budget_usd,
            "mapping_batch": self.mapping_batch,
            "contestable_below": self.contestable_below,
            "linkage_threshold": self.linkage_threshold,
            "linkage_propose_above": self.linkage_propose_above,
            "grading": self.grading.as_dict(),
            "prompt_version": PROMPT_VERSION,
        }


@dataclass
class StepOutcome:
    """What one step of the synthesis did."""

    run_id: int
    step: str
    status: str = "finished"
    counts: dict[str, int] = field(default_factory=dict)
    n_calls: int = 0
    n_cached: int = 0
    cost_usd: float = 0.0
    messages: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "step": self.step,
            "status": self.status,
            "counts": dict(self.counts),
            "n_calls": self.n_calls,
            "n_cached": self.n_cached,
            "cost_usd": round(self.cost_usd, 6),
            "messages": list(self.messages),
        }

    #: How each step's counts read in a sentence, in the order they belong.
    #: Keyed by step as well as by count, because the same name means
    #: different things in different steps: `n_proposed` is constructs in the
    #: codebook and shared samples in the linkage, and a single table keyed on
    #: the count alone would misreport one of them.
    _PHRASES: ClassVar[dict[str, dict[str, str]]] = {
        "codebook": {
            "n_labels": "{} label(s) read",
            "n_proposed": "{} construct(s) proposed",
        },
        "mapping": {
            "n_labels": "{} label(s)",
            "n_mapped": "{} mapped",
            "n_residual": "{} to the residual code",
            "n_contestable": "{} flagged as contestable",
            "n_unanswered": "{} the model did not answer for",
        },
        "harmonise": {
            "n_counted": "{} relationship(s) will be counted",
            "n_flipped": "{} sign(s) flipped",
            "n_non_voting": "{} from reviews or conceptual papers",
            "n_no_direction": "{} with no usable direction",
            "n_unmapped": "{} whose labels are unmapped",
        },
        "linkage": {
            "n_studies": "{} report(s) compared",
            "n_candidates": "{} candidate pair(s)",
            "n_proposed": "{} shared sample(s) proposed",
        },
        "datasets": {
            "n_reports": "{} report(s)",
            "n_datasets": "{} dataset(s)",
            "n_shared": "{} reported more than once",
        },
        "sensitivity": {
            "n_analyses": "{} analysis(es)",
            "n_changed": "{} link-and-analysis combination(s) changed",
        },
        "contradiction": {
            "n_contested": "{} contested link(s)",
            "n_explained": "{} explained",
        },
    }

    #: Grading names a count per grade, so its phrases are built rather than
    #: listed: `n_links` plus one `n_<grade>` for each grade awarded.
    def _parts(self) -> list[str]:
        if self.step == "grade":
            parts = []
            if "n_links" in self.counts:
                parts.append(f"{self.counts['n_links']} graded link(s)")
            parts.extend(
                f"{value} {key[2:]}"
                for key, value in self.counts.items()
                if key != "n_links" and key.startswith("n_") and value
            )
            return parts
        phrases = self._PHRASES.get(self.step, {})
        return [
            phrase.format(self.counts[key])
            for key, phrase in phrases.items()
            if key in self.counts
        ]

    def describe(self) -> str:
        """One readable paragraph, for the command line and the status bar."""
        head = self.step.replace("_", " ").capitalize()
        if self.status != "finished":
            head += f" ({self.status})"
        parts = self._parts()
        lines = [f"{head}: " + (", ".join(parts) if parts else "nothing to do") + "."]
        if self.n_calls or self.cost_usd:
            cached = f", {self.n_cached} from cache" if self.n_cached else ""
            lines.append(
                f"  {self.n_calls} call(s){cached}, ${self.cost_usd:.4f}."
            )
        lines.extend(f"  {message}" for message in self.messages)
        return "\n".join(lines)


class SynthesisEngine:
    def __init__(
        self,
        project,
        client: AIClient,
        settings: SynthesisSettings | None = None,
    ) -> None:
        self.project = project
        self.db = project.db
        self.audit = project.audit
        self.client = client
        self.settings = settings or SynthesisSettings()
        if self.settings.budget_usd is not None:
            self.client.set_budget(self.settings.budget_usd)
        #: Datasets whose own reports disagreed about a link, filled in by
        #: `collect_votes` and read back when the votes are stored.
        self._conflicts: list[tuple[tuple[int, int], int]] = []

    # -- shared ------------------------------------------------------------

    def counts(self) -> dict[str, int]:
        row = self.db.query_one("SELECT * FROM v_synthesis_progress")
        if row is None:
            return {}
        counts = dict(row)
        # The view counts labels as they were typed, because SQL cannot apply
        # the same folding `labels()` does. Taking the figure from `labels()`
        # keeps the number on screen equal to the list underneath it.
        counts["n_labels"] = len(self.labels())
        return counts

    def _protocol(self) -> tuple[str, int | None]:
        current = self.project.protocol.current()
        if current is None:
            raise SynthesisError(
                "The protocol has not been locked. The synthesis decides what "
                "the review concludes, so it has to rest on a fixed protocol."
            )
        return current.content, current.id

    def _start_run(self, kind: str) -> tuple[int, tuple[int, int, float]]:
        _, protocol_id = self._protocol()
        baseline = (self.client.n_calls, self.client.n_cached, self.client.spent_usd)
        run_id = self.db.insert(
            "synthesis_run",
            {
                "kind": kind,
                "status": "running",
                "started_at": utc_now(),
                "provider": self.client.provider.name,
                "model": self.client.provider.model,
                "temperature": self.client.temperature,
                "prompt_version": PROMPT_VERSION,
                "protocol_version": protocol_id,
                "settings": json.dumps(self.settings.as_dict()),
            },
        )
        return run_id, baseline

    def _finish_run(
        self, outcome: StepOutcome, baseline: tuple[int, int, float], actor: str
    ) -> StepOutcome:
        outcome.n_calls = self.client.n_calls - baseline[0]
        outcome.n_cached = self.client.n_cached - baseline[1]
        outcome.cost_usd = round(self.client.spent_usd - baseline[2], 6)
        self.db.execute(
            "UPDATE synthesis_run SET status = ?, finished_at = ?, n_calls = ?, "
            "n_cached = ?, cost_usd = ?, summary = ? WHERE id = ?",
            (
                outcome.status,
                utc_now() if outcome.status != "paused" else None,
                outcome.n_calls,
                outcome.n_cached,
                outcome.cost_usd,
                json.dumps(outcome.counts),
                outcome.run_id,
            ),
        )
        self.audit.log(
            "synthesise",
            f"synthesis:{outcome.step}",
            entity="synthesis_run",
            entity_id=outcome.run_id,
            detail=outcome.as_dict(),
            actor=actor,
        )
        return outcome

    # =====================================================================
    # 1. the codebook
    # =====================================================================

    def labels(self) -> list[dict[str, Any]]:
        """Every distinct label extraction recorded, commonest first.

        Distinct by what was measured, not by how it was typed. One author
        writes "Community Trust" and another "community trust"; they are one
        label, and the mapping table says so by allowing a single row per
        normalised label and role. Folding here rather than in the view keeps
        the folding rule identical to the one the unique index is built on --
        `normalise_title` strips accents and punctuation, which SQL cannot
        reproduce without a custom function that would make the project file
        unreadable outside this application.

        The surface form kept is the commonest one, which is what a reviewer
        should see on screen; `v_label_inventory` still holds every spelling
        for anyone who needs them.
        """
        folded: dict[tuple[str, str], dict[str, Any]] = {}
        for row in self.db.query(
            "SELECT label, role, n_uses, first_record_id FROM v_label_inventory "
            "ORDER BY n_uses DESC, label"
        ):
            entry = dict(row)
            key = (normalise_title(entry["label"]), entry["role"])
            kept = folded.get(key)
            if kept is None:
                entry["spellings"] = 1
                folded[key] = entry
                continue
            # Rows arrive commonest first, so the one already kept is the
            # spelling to show.
            kept["n_uses"] += entry["n_uses"]
            kept["spellings"] += 1
            kept["first_record_id"] = min(
                kept["first_record_id"], entry["first_record_id"]
            )
        return sorted(
            folded.values(), key=lambda r: (-r["n_uses"], r["label"])
        )

    def constructs(self, *, status: str | None = "approved") -> list[dict[str, Any]]:
        sql = "SELECT * FROM construct"
        params: tuple[Any, ...] = ()
        if status:
            sql += " WHERE status = ?"
            params = (status,)
        sql += " ORDER BY position, id"
        return [dict(r) for r in self.db.query(sql, params)]

    def propose_codebook(self, *, actor: str | None = None) -> StepOutcome:
        """Ask for a codebook. Proposed only -- nothing is approved by this.

        What the model is asked to do depends on how the reviewer said the
        framework would be built, which is recorded in the protocol:

        *bottom_up* -- derive the constructs from the extracted labels. The
        model proposes the taxonomy.

        *top_down* -- the constructs are the reviewer's, declared in advance
        and locked into the protocol. The model writes their definitions and
        boundaries against the label inventory, and may not add to the list
        or take anything off it.
        """
        actor = actor or self.audit.actor
        labels = self.labels()
        if not labels:
            raise SynthesisError(
                "There are no extracted labels to build a codebook from. Run "
                "the extraction stage first."
            )
        info = self.project.info()
        declared = self._a_priori_constructs(info)
        protocol_text, _ = self._protocol()
        run_id, baseline = self._start_run("codebook")
        outcome = StepOutcome(run_id=run_id, step="codebook")

        result = self.client.ask(
            "synthesise:codebook",
            system=codebook_system(
                protocol_text,
                info.get("objectives", ""),
                a_priori=declared or None,
            ),
            user=codebook_user(labels, a_priori=bool(declared)),
            schema=CodebookProposal,
            entity="synthesis_run",
            entity_id=run_id,
            max_tokens=self.settings.max_tokens,
        )
        proposal: CodebookProposal = result.value

        if declared:
            counts, messages = self._write_a_priori_codebook(
                declared, proposal, run_id, result.ai_call_id
            )
        else:
            counts, messages = self._write_proposed_codebook(
                proposal, run_id, result.ai_call_id
            )

        counts["n_labels"] = len(labels)
        counts["n_returned"] = len(proposal.constructs)
        outcome.counts = counts
        outcome.messages.extend(messages)
        outcome.messages.append(
            "Read and edit the constructs, then approve the codebook; "
            "nothing can be mapped until you do."
        )
        return self._finish_run(outcome, baseline, actor)

    # -- the two kinds of codebook -----------------------------------------

    def _a_priori_constructs(self, info: dict[str, Any]) -> list[tuple[str, str]]:
        """The reviewer's declared constructs, if this is a top-down review.

        Empty for a bottom-up review, which is what makes the caller take
        the inductive path. Anything left in the field by a reviewer who
        changed their mind about the approach is ignored, not quietly used.
        """
        from ..core.protocol import (
            framework_development_section,
            parse_a_priori_constructs,
        )

        if (info.get("framework_approach") or "bottom_up") != "top_down":
            return []
        declared = parse_a_priori_constructs(info.get("a_priori_constructs", ""))
        if not declared:
            raise SynthesisError(
                "This review is set to build its framework top-down, and no "
                "constructs have been declared. A deductive codebook is the "
                "constructs the reviewer specified in advance; there is "
                "nothing here to code into. Enter them on the Project page, "
                "or change the approach to bottom-up to derive them from "
                "the extracted labels instead."
            )

        # The constructs have to be the ones the locked protocol commits to.
        # Otherwise a reviewer could read the evidence, retype the list, and
        # get a codebook the protocol never mentioned -- while the Methods
        # section went on calling it a priori.
        current = self.project.protocol.current()
        expected = framework_development_section(info)
        if current is not None and expected not in current.content:
            raise SynthesisError(
                "The declared constructs are not the ones in the locked "
                f"protocol (version {current.version}). A top-down codebook "
                "is only a priori if the constructs were fixed before the "
                "evidence was coded, so this step will not use a list that "
                "the protocol does not contain. Lock the change as an "
                "amendment on the Project page -- it will be recorded with "
                "your reason and reported in the Methods section -- or put "
                "the constructs back to the locked wording."
            )
        return declared

    def _write_proposed_codebook(
        self,
        proposal: CodebookProposal,
        run_id: int,
        ai_call_id: int | None,
    ) -> tuple[dict[str, int], list[str]]:
        """Bottom-up: the constructs the model proposed become the codebook."""
        with self.db.transaction():
            # A fresh proposal replaces any earlier one that nobody approved;
            # approved constructs are left exactly as they are.
            self.db.execute("DELETE FROM construct WHERE status = 'proposed'")
            n_new = 0
            for position, construct in enumerate(proposal.constructs):
                name_norm = normalise_title(construct.name)
                existing = self.db.query_one(
                    "SELECT id, status FROM construct WHERE name_norm = ?",
                    (name_norm,),
                )
                if existing:
                    continue
                self.db.insert(
                    "construct",
                    {
                        "name": construct.name,
                        "name_norm": name_norm,
                        "definition": construct.definition,
                        "includes": json.dumps(construct.includes),
                        "excludes": json.dumps(construct.excludes),
                        "status": "proposed",
                        "source": "ai",
                        "position": position,
                        "run_id": run_id,
                        "ai_call_id": ai_call_id,
                        "created_at": utc_now(),
                    },
                )
                n_new += 1
            self._ensure_residual()
        return (
            {"n_proposed": n_new},
            [f"{n_new} construct(s) proposed from the extracted labels."],
        )

    def _write_a_priori_codebook(
        self,
        declared: list[tuple[str, str]],
        proposal: CodebookProposal,
        run_id: int,
        ai_call_id: int | None,
    ) -> tuple[dict[str, int], list[str]]:
        """Top-down: the reviewer's list is the codebook, whatever came back.

        The model's answer is used for the definitions and boundaries only.
        A construct it invented is dropped and reported; a construct it
        skipped is still created, because the reviewer declared it and a
        model's silence must not be able to narrow a protocol.
        """
        returned = {
            construct.name.casefold(): construct for construct in proposal.constructs
        }
        declared_keys = {name.casefold() for name, _ in declared}
        discarded = [
            construct.name
            for key, construct in returned.items()
            if key not in declared_keys
        ]

        written = 0
        undefined: list[str] = []
        with self.db.transaction():
            self.db.execute("DELETE FROM construct WHERE status = 'proposed'")
            for position, (name, reviewer_definition) in enumerate(declared):
                name_norm = normalise_title(name)
                if self.db.query_one(
                    "SELECT id FROM construct WHERE name_norm = ?", (name_norm,)
                ):
                    continue
                answer = returned.get(name.casefold())
                # The reviewer's own definition wins where they wrote one:
                # they are the one committing to it. The model's wording is
                # kept in the note so nothing is lost and both are visible
                # to whoever approves the codebook.
                definition = reviewer_definition or (
                    answer.definition if answer else ""
                )
                note = ""
                if answer and reviewer_definition:
                    note = f"Model's proposed wording: {answer.definition}"
                elif not answer:
                    note = (
                        "The model did not return this construct. It is here "
                        "because the protocol declares it; its definition and "
                        "boundaries need writing by hand."
                    )
                    undefined.append(name)
                self.db.insert(
                    "construct",
                    {
                        "name": name,
                        "name_norm": name_norm,
                        "definition": definition,
                        "includes": json.dumps(answer.includes if answer else []),
                        "excludes": json.dumps(answer.excludes if answer else []),
                        "status": "proposed",
                        # The construct is the reviewer's; only its wording
                        # came from the model, which `ai_call_id` records.
                        "source": "human",
                        "note": note,
                        "position": position,
                        "run_id": run_id,
                        "ai_call_id": ai_call_id,
                        "created_at": utc_now(),
                    },
                )
                written += 1
            self._ensure_residual()

        messages = [
            f"{written} construct(s) from the protocol's declared list, with "
            "definitions written against the extracted labels."
        ]
        if discarded:
            messages.append(
                f"{len(discarded)} construct(s) the model added were "
                "discarded: this review's codebook is closed by its "
                "protocol. Discarded: " + ", ".join(sorted(discarded)) + "."
            )
        if undefined:
            messages.append(
                "The model returned no definition for "
                + ", ".join(sorted(undefined))
                + ". They are in the codebook because the protocol declares "
                "them, and need a definition written by hand before approval."
            )
        return (
            {
                "n_proposed": written,
                "n_declared": len(declared),
                "n_discarded": len(discarded),
                "n_undefined": len(undefined),
            },
            messages,
        )

    def _ensure_residual(self) -> int:
        """The 'other' code, always present and always approved.

        It exists so that a label which fits nothing has somewhere honest to
        go. Forcing such a label into the nearest construct is how a review
        ends up counting two different things as one.
        """
        row = self.db.query_one(
            "SELECT id FROM construct WHERE is_residual = 1 LIMIT 1"
        )
        if row:
            return row["id"]
        return self.db.insert(
            "construct",
            {
                "name": RESIDUAL_CONSTRUCT,
                "name_norm": normalise_title(RESIDUAL_CONSTRUCT),
                "definition": (
                    "Residual code: a label that does not fit any construct in "
                    "the codebook. Labels here are not counted in any link."
                ),
                "includes": json.dumps(["anything the codebook does not cover"]),
                "excludes": json.dumps(["anything a construct does cover"]),
                "is_residual": 1,
                "status": "approved",
                "source": "human",
                "position": 999,
                "created_at": utc_now(),
            },
        )

    def add_construct(
        self,
        name: str,
        *,
        definition: str = "",
        includes: Sequence[str] = (),
        excludes: Sequence[str] = (),
        actor: str | None = None,
    ) -> int:
        """A construct the person adds themselves."""
        actor = actor or self.audit.actor
        name_norm = normalise_title(name)
        if not name_norm:
            raise SynthesisError("A construct needs a name.")
        if self.db.query_one("SELECT 1 FROM construct WHERE name_norm = ?", (name_norm,)):
            raise SynthesisError(f"There is already a construct called {name!r}.")
        construct_id = self.db.insert(
            "construct",
            {
                "name": name.strip(),
                "name_norm": name_norm,
                "definition": definition,
                "includes": json.dumps(list(includes)),
                "excludes": json.dumps(list(excludes)),
                "status": "proposed",
                "source": "human",
                "created_at": utc_now(),
            },
        )
        self.audit.log(
            "synthesise", "construct_added", entity="construct",
            entity_id=construct_id, detail={"name": name}, actor=actor,
        )
        return construct_id

    def edit_construct(
        self, construct_id: int, *, actor: str | None = None, **fields: Any
    ) -> None:
        """Change a construct, recording what the model had said."""
        actor = actor or self.audit.actor
        before = self.db.query_one(
            "SELECT * FROM construct WHERE id = ?", (construct_id,)
        )
        if before is None:
            raise SynthesisError(f"No construct {construct_id}.")
        allowed = {"name", "definition", "includes", "excludes", "note"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        if "includes" in updates and not isinstance(updates["includes"], str):
            updates["includes"] = json.dumps(list(updates["includes"]))
        if "excludes" in updates and not isinstance(updates["excludes"], str):
            updates["excludes"] = json.dumps(list(updates["excludes"]))
        if "name" in updates:
            updates["name_norm"] = normalise_title(updates["name"])
        assignments = ", ".join(f"{k} = ?" for k in updates)
        self.db.execute(
            f"UPDATE construct SET {assignments} WHERE id = ?",
            (*updates.values(), construct_id),
        )
        for field_name, value in updates.items():
            if field_name == "name_norm" or before[field_name] == value:
                continue
            self.audit.log_override(
                "synthesise", "construct", construct_id, field_name,
                before[field_name], value, actor=actor,
                reason="codebook edited before approval",
            )

    def reject_construct(
        self, construct_id: int, *, reason: str = "", actor: str | None = None
    ) -> None:
        actor = actor or self.audit.actor
        self.db.execute(
            "UPDATE construct SET status = 'rejected', note = ? WHERE id = ?",
            (reason, construct_id),
        )
        self.audit.log(
            "synthesise", "construct_rejected", entity="construct",
            entity_id=construct_id, detail={"reason": reason}, actor=actor,
        )

    def codebook_hash(self) -> str:
        """A fingerprint of exactly what is being approved.

        Stored with the approval so that a codebook edited afterwards can be
        detected: the mapping was done against a particular set of
        definitions, and if those change the mapping has to be revisited.
        """
        rows = self.db.query(
            "SELECT name, definition, includes, excludes FROM construct "
            "WHERE status IN ('proposed','approved') ORDER BY name_norm"
        )
        digest = hashlib.sha256()
        for row in rows:
            digest.update(
                f"{row['name']}|{row['definition']}|{row['includes']}|"
                f"{row['excludes']}\n".encode()
            )
        return digest.hexdigest()

    def approve_codebook(
        self, *, actor: str | None = None, note: str = ""
    ) -> int:
        """Sign off the codebook. Nothing may be mapped before this."""
        actor = actor or self.audit.actor
        pending = self.db.query(
            "SELECT id FROM construct WHERE status = 'proposed'"
        )
        if not pending and not self.db.query_one(
            "SELECT 1 FROM construct WHERE status = 'approved' AND is_residual = 0"
        ):
            raise SynthesisError(
                "There is nothing to approve. Propose a codebook, or add "
                "constructs yourself, first."
            )
        now = utc_now()
        with self.db.transaction():
            self.db.execute(
                "UPDATE codebook_approval SET superseded_at = ? "
                "WHERE superseded_at IS NULL",
                (now,),
            )
            self.db.execute(
                "UPDATE construct SET status = 'approved', approved_by = ?, "
                "approved_at = ? WHERE status = 'proposed'",
                (actor, now),
            )
            self._ensure_residual()
            n = self.db.scalar(
                "SELECT COUNT(*) FROM construct WHERE status = 'approved'"
            )
            approval_id = self.db.insert(
                "codebook_approval",
                {
                    "n_constructs": n,
                    "construct_hash": self.codebook_hash(),
                    "approved_by": actor,
                    "approved_at": now,
                    "note": note,
                },
            )
        self.audit.log(
            "synthesise", "codebook_approved", entity="codebook_approval",
            entity_id=approval_id, detail={"n_constructs": n, "note": note},
            actor=actor,
        )
        return approval_id

    def codebook_approved(self) -> bool:
        return bool(
            self.db.query_one(
                "SELECT 1 FROM codebook_approval WHERE superseded_at IS NULL"
            )
        )

    def codebook_changed_since_approval(self) -> bool:
        """Whether the codebook has been edited since it was signed off."""
        row = self.db.query_one(
            "SELECT construct_hash FROM codebook_approval "
            "WHERE superseded_at IS NULL ORDER BY id DESC LIMIT 1"
        )
        if row is None:
            return False
        return row["construct_hash"] != self.codebook_hash()

    def _require_codebook(self) -> list[dict[str, Any]]:
        if not self.codebook_approved():
            raise SynthesisError(
                "The codebook has not been approved. Mapping labels onto "
                "constructs nobody has read would make the model's vocabulary "
                "the review's, which is the one thing this stage exists to "
                "prevent."
            )
        constructs = self.constructs(status="approved")
        if not [c for c in constructs if not c["is_residual"]]:
            raise SynthesisError(
                "The approved codebook contains only the residual code."
            )
        return constructs

    # =====================================================================
    # 2. mapping labels onto constructs
    # =====================================================================

    def map_labels(
        self,
        *,
        actor: str | None = None,
        on_progress: ProgressFn | None = None,
        should_stop: StopFn | None = None,
    ) -> StepOutcome:
        """Place every unmapped label against an approved construct."""
        actor = actor or self.audit.actor
        constructs = self._require_codebook()
        by_name = {normalise_title(c["name"]): c for c in constructs}
        residual_id = self._ensure_residual()

        run_id, baseline = self._start_run("mapping")
        outcome = StepOutcome(run_id=run_id, step="mapping")
        tally: Counter[str] = Counter()
        found = self._answers_in_the_log()
        if found:
            with self.db.transaction():
                for row, answer, call_id in found:
                    tally[self._take_answer(
                        row, answer, run_id, call_id, by_name, residual_id, actor)] += 1
            outcome.messages.append(
                f"{len(found)} label(s) had been answered but not recognised. Their "
                "answers were taken from the log, without asking again.")
        pending = self._with_examples(self._pending_labels())
        if not pending and not found:
            outcome.messages.append("Every label is already mapped.")
            return self._finish_run(outcome, baseline, actor)

        system = mapping_system(constructs)
        batches = [
            pending[i : i + self.settings.mapping_batch]
            for i in range(0, len(pending), self.settings.mapping_batch)
        ]
        at_once = self.settings.at_once if self.client.can_ask_together() else 1
        pool = ThreadPoolExecutor(at_once, "map") if at_once > 1 else None
        asked: dict[int, Future | None] = {}
        stopping = False
        for index, batch in enumerate(batches, start=1):
            stopping = stopping or (should_stop is not None and should_stop())
            if stopping and index not in asked:
                outcome.status = "paused"
                outcome.messages.append(
                    f"Paused after {index - 1} of {len(batches)} batches. "
                    "Labels already mapped will not be asked again."
                )
                break
            if pool is not None and not stopping:
                for ahead in range(index, min(index + at_once, len(batches) + 1)):
                    if ahead not in asked:
                        asked[ahead] = self.client.start(
                            pool, system=system, user=mapping_user(batches[ahead - 1]),
                            schema=MappingAnswer, max_tokens=self.settings.max_tokens)
            try:
                result = self.client.ask(
                    "synthesise:map",
                    system=system,
                    user=mapping_user(batch),
                    schema=MappingAnswer,
                    entity="synthesis_run",
                    entity_id=run_id,
                    max_tokens=self.settings.max_tokens,
                    started=asked.get(index),
                )
            except (BudgetExceeded, RateLimitError) as exc:
                outcome.status = "paused"
                outcome.messages.append(str(exc))
                break

            answered = _by_label(result.value.mappings)
            with self.db.transaction():
                for row in batch:
                    tally[self._take_answer(
                        row, _answer_for(row, answered), run_id, result.ai_call_id,
                        by_name, residual_id, actor)] += 1
            if on_progress:
                on_progress(index, len(batches), f"Mapped batch {index} of {len(batches)}")
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

        n_missing = tally["unanswered"]
        n_mapped = tally.total() - n_missing
        n_contestable = tally["contestable"] + tally["residual, contestable"]
        n_residual = tally["residual"] + tally["residual, contestable"]
        outcome.counts = {
            "n_labels": len(pending) + len(found),
            "n_mapped": n_mapped,
            "n_contestable": n_contestable,
            "n_residual": n_residual,
            "n_unanswered": n_missing,
        }
        if n_contestable:
            outcome.messages.append(
                f"{n_contestable} mapping(s) are flagged for you to confirm. "
                "They are counted as mapped meanwhile; confirming or changing "
                "one is logged as an override."
            )
        if n_residual:
            outcome.messages.append(
                f"{n_residual} label(s) fit no construct and went to "
                f"{RESIDUAL_CONSTRUCT!r}. They take part in no link."
            )
        return self._finish_run(outcome, baseline, actor)

    def _take_answer(
        self, row, mapping, run_id, call_id, by_name, residual_id, actor,
    ) -> str:
        """Store what was answered for one label; say what became of it."""
        self.db.execute(
            "DELETE FROM label_mapping WHERE label_norm = ? AND role = ? "
            "AND construct_id IS NULL AND status = 'proposed'",
            (normalise_title(row["label"]), row["role"]))
        self.db.execute(
            "UPDATE review_queue SET resolved_at = ?, resolution = 'answered' "
            "WHERE reason = 'unmapped_label' AND detail = ? AND resolved_at IS NULL",
            (utc_now(), f"{row['role']}: {row['label']}"))
        if mapping is None:
            # Asked about and not answered. Recorded as unmapped rather than
            # dropped, and queued, because a label nobody placed is a hole in
            # the count.
            self._store_mapping(
                row, None, run_id, call_id, measured_as="", rationale="",
                confidence=None, contestable=True, contest_reason=_UNANSWERED)
            self._queue_label(row, "unmapped_label", actor)
            return "unanswered"

        target = by_name.get(normalise_title(mapping.construct_name))
        contest_reason, contestable = mapping.contest_reason, mapping.contestable
        residual = False
        if target is None:
            # A construct that is not in the approved codebook. Sent to the
            # residual code and flagged, never created: the approval stage
            # exists to stop that.
            target = {"id": residual_id, "name": RESIDUAL_CONSTRUCT}
            contestable = True
            contest_reason = (f"the model answered {mapping.construct_name!r}, which "
                              "is not in the approved codebook")
        else:
            residual = bool(target["is_residual"])
        if (mapping.confidence is not None and not contestable
                and mapping.confidence < self.settings.contestable_below):
            contestable = True
            contest_reason = f"the model's own confidence was {mapping.confidence:.0%}"
        self._store_mapping(
            row, target["id"], run_id, call_id,
            measured_as=mapping.measured_as, rationale=mapping.rationale,
            confidence=mapping.confidence, contestable=contestable,
            contest_reason=contest_reason, reversed_=mapping.runs_backwards)
        if contestable:
            self._queue_label(row, "contestable_mapping", actor)
        return ("residual, contestable" if residual and contestable else
                "residual" if residual else "contestable" if contestable else "mapped")

    def _answers_in_the_log(self) -> list[tuple[dict[str, Any], LabelMapping, int]]:
        """Answers logged for labels that are stored as unanswered."""
        uses = {(normalise_title(r["label"]), r["role"]): r
                for r in self.labels() + self._late_labels()}
        calls: dict[int, dict] = {}
        found = []
        for stored in self.db.query(
                "SELECT label_norm, role, ai_call_id FROM label_mapping "
                "WHERE construct_id IS NULL AND status = 'proposed' "
                "AND contest_reason = ? AND ai_call_id IS NOT NULL ORDER BY id",
                (_UNANSWERED,)):
            row = uses.get((stored["label_norm"], stored["role"]))
            if row is None:
                continue
            call_id = stored["ai_call_id"]
            if call_id not in calls:
                text = self.db.scalar("SELECT output FROM ai_call WHERE id = ?", (call_id,))
                try:
                    calls[call_id] = _by_label(
                        MappingAnswer.model_validate(parse_json_object(text or "")).mappings)
                except ValueError:
                    calls[call_id] = {}
            answer = _answer_for(row, calls[call_id])
            if answer is not None:
                found.append((row, answer, call_id))
        return found

    def doubtful_labels(self) -> list[dict[str, Any]]:
        """Labels flagged as doubtful or left without a construct, and not yet
        decided by a person."""
        wanted = {(r["label_norm"], r["role"]) for r in self.db.query(
            "SELECT m.label_norm, m.role FROM label_mapping m "
            "LEFT JOIN construct c ON c.id = m.construct_id "
            "WHERE m.status = 'proposed' AND "
            "(m.contestable = 1 OR m.construct_id IS NULL OR c.is_residual = 1)")}
        return [row for row in self.labels() + self._late_labels()
                if (normalise_title(row["label"]), row["role"]) in wanted]

    def map_doubtful(
        self, *, actor: str | None = None, on_progress: ProgressFn | None = None,
        should_stop: StopFn | None = None,
    ) -> StepOutcome:
        """Ask again about the doubtful labels. A person's decisions stay."""
        actor = actor or self.audit.actor
        self._require_codebook()
        rows = self.doubtful_labels()
        before = {}
        with self.db.transaction():
            for row in rows:
                key = (normalise_title(row["label"]), row["role"])
                before[" | ".join(key)] = self.db.scalar(
                    "SELECT construct_id FROM label_mapping WHERE label_norm = ? AND role = ?",
                    key)
                self.db.execute(
                    "DELETE FROM label_mapping WHERE label_norm = ? AND role = ?", key)
                self.db.execute(
                    "UPDATE review_queue SET resolved_at = ?, resolution = 'asked again' "
                    "WHERE stage = 'synthesise' AND detail = ? AND resolved_at IS NULL",
                    (utc_now(), f"{row['role']}: {row['label']}"))
            self.audit.log("synthesise", "doubtful_labels_asked_again", actor=actor,
                           detail={"n": len(rows), "constructs_before": before})
        return self.map_labels(actor=actor, on_progress=on_progress, should_stop=should_stop)

    def _with_examples(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Each label with up to three findings it was used in.

        "ITI", or "behavioural intention", means nothing without its study.
        """
        wanted = {(normalise_title(r["label"]), r["role"]) for r in rows}
        if not wanted:
            return rows
        titles = {r["id"]: r["title"] or "" for r in self.db.query("SELECT id, title FROM record")}
        findings = [dict(r) for r in self.db.query(
            "SELECT * FROM relationship WHERE coder_role = 'ai' ORDER BY record_id, position")]
        for aside in self.db.query("SELECT record_id, rows FROM set_aside_extraction"):
            findings += [f | {"record_id": aside["record_id"]} for f in
                         json.loads(aside["rows"]).get("relationship") or []
                         if f["coder_role"] == "ai"]
        seen: dict[tuple[str, str], dict[int, str]] = {}
        for finding in findings:
            for role in ("predictor", "outcome", "mediator", "moderator"):
                key = (normalise_title(finding.get(f"{role}_label") or ""), role)
                studies = seen.setdefault(key, {}) if key in wanted else None
                if studies is None or finding["record_id"] in studies or len(studies) == 3:
                    continue
                text = (f"{titles.get(finding['record_id'], '')[:120]} — "
                        f"{finding['predictor_label']} → {finding['outcome_label']}")
                if finding.get("quote"):
                    text += f" (“{finding['quote'][:180]}”)"
                studies[finding["record_id"]] = " ".join(text.split())
        return [row | {"example": "\n  seen in: ".join(
                    seen.get((normalise_title(row["label"]), row["role"]), {}).values())}
                for row in rows]

    def _late_labels(self) -> list[dict[str, Any]]:
        """Labels only the studies excluded after extraction use.

        They take part in no count but the check that puts those studies back,
        which would lose a finding whose label had no construct.
        """
        known = {(normalise_title(r["label"]), r["role"]) for r in self.labels()}
        late: dict[tuple[str, str], dict[str, Any]] = {}
        for aside in self.db.query("SELECT record_id, rows FROM set_aside_extraction"):
            for rel in json.loads(aside["rows"]).get("relationship") or []:
                if rel["coder_role"] != "ai":
                    continue
                for role in ("predictor", "outcome"):
                    label = (rel[f"{role}_label"] or "").strip()
                    key = (normalise_title(label), role)
                    if not label or key in known:
                        continue
                    row = late.setdefault(key, {
                        "label": label, "role": role, "n_uses": 0,
                        "first_record_id": aside["record_id"]})
                    row["n_uses"] += 1
        return sorted(late.values(), key=lambda r: (-r["n_uses"], r["label"]))

    def _pending_labels(self) -> list[dict[str, Any]]:
        mapped = {
            (r["label_norm"], r["role"])
            for r in self.db.query(
                "SELECT label_norm, role FROM label_mapping WHERE NOT ("
                "construct_id IS NULL AND status = 'proposed' AND contest_reason = ?)",
                (_UNANSWERED,))
        }
        pending = []
        for row in self.labels() + self._late_labels():
            if (normalise_title(row["label"]), row["role"]) in mapped:
                continue
            pending.append(row)
        return pending

    def _store_mapping(
        self,
        row: dict[str, Any],
        construct_id: int | None,
        run_id: int,
        ai_call_id: int | None,
        *,
        measured_as: str,
        rationale: str,
        confidence: float | None,
        contestable: bool,
        contest_reason: str,
        reversed_: bool | None = None,
    ) -> int:
        return self.db.insert(
            "label_mapping",
            {
                "reversed": None if reversed_ is None else int(reversed_),
                "label": row["label"],
                "label_norm": normalise_title(row["label"]),
                "role": row["role"],
                "construct_id": construct_id,
                "measured_as": measured_as,
                "rationale": rationale,
                "confidence": confidence,
                "contestable": int(contestable),
                "contest_reason": contest_reason,
                "n_uses": row.get("n_uses", 0),
                "run_id": run_id,
                "ai_call_id": ai_call_id,
                "created_at": utc_now(),
            },
        )

    def _queue_label(self, row: dict[str, Any], reason: str, actor: str) -> None:
        record_id = row.get("first_record_id")
        if not record_id:
            return
        self.db.execute(
            "INSERT OR IGNORE INTO review_queue"
            "(record_id, reason, detail, stage, created_at) "
            "VALUES(?, ?, ?, 'synthesise', ?)",
            (record_id, reason, f"{row['role']}: {row['label']}", utc_now()),
        )

    def contestable_mappings(self, find: str = "") -> list[dict[str, Any]]:
        """The flagged labels, those used in most studies first.

        With *find*, every label holding those words, flagged or not: a
        reviewer may disagree with a mapping the model was sure of.
        """
        studies: dict[tuple[str, str], set[int]] = {}
        for role in ("predictor", "outcome", "mediator", "moderator"):
            for r in self.db.query(
                    f"SELECT DISTINCT {role}_label AS label, record_id FROM relationship "
                    f"WHERE coder_role = 'ai' AND {role}_label <> ''"):
                studies.setdefault((normalise_title(r["label"]), role), set()).add(
                    r["record_id"])
        words = normalise_title(find)
        rows = [
            dict(r) | {"n_studies": len(studies.get((r["label_norm"], r["role"]), ()))}
            for r in self.db.query(
                "SELECT m.*, c.name AS construct_name FROM label_mapping m "
                "LEFT JOIN construct c ON c.id = m.construct_id "
                + ("" if words else "WHERE m.contestable = 1 AND m.status = 'proposed'"))
            if words in r["label_norm"]
        ]
        return sorted(rows, key=lambda r: (-r["n_studies"], -r["n_uses"], r["label"]))

    def confirm_mapping(
        self,
        mapping_id: int,
        *,
        construct_id: int | None = None,
        backwards: bool | None = None,
        reason: str = "",
        actor: str | None = None,
    ) -> None:
        """Accept a mapping, or move the label to a different construct.

        Either way the mapping stops being contestable; moving it is recorded
        as an override against the construct the model chose. *backwards* says
        that more of the label means less of the construct.
        """
        actor = actor or self.audit.actor
        before = self.db.query_one(
            "SELECT * FROM label_mapping WHERE id = ?", (mapping_id,)
        )
        if before is None:
            raise SynthesisError(f"No mapping {mapping_id}.")
        now = utc_now()
        if construct_id is not None and construct_id != before["construct_id"]:
            if not self.db.query_one(
                "SELECT 1 FROM construct WHERE id = ? AND status = 'approved'",
                (construct_id,),
            ):
                raise SynthesisError(
                    f"Construct {construct_id} is not in the approved codebook."
                )
            self.db.execute(
                "UPDATE label_mapping SET construct_id = ?, reversed = ?, status = 'overridden', "
                "overridden_from = ?, override_reason = ?, decided_by = ?, "
                "decided_at = ?, contestable = 0 WHERE id = ?",
                (construct_id, None if backwards is None else int(backwards),
                 before["construct_id"], reason, actor, now, mapping_id),
            )
            self.audit.log_override(
                "synthesise", "label_mapping", mapping_id, "construct_id",
                before["construct_id"], construct_id, reason=reason, actor=actor,
            )
        else:
            if backwards is not None and bool(before["reversed"]) != backwards:
                self.db.execute("UPDATE label_mapping SET reversed = ? WHERE id = ?",
                                (int(backwards), mapping_id))
                self.audit.log_override(
                    "synthesise", "label_mapping", mapping_id, "reversed",
                    before["reversed"], int(backwards), reason=reason, actor=actor)
            self.db.execute(
                "UPDATE label_mapping SET status = 'accepted', decided_by = ?, "
                "decided_at = ?, contestable = 0 WHERE id = ?",
                (actor, now, mapping_id),
            )
            self.audit.log(
                "synthesise", "mapping_confirmed", entity="label_mapping",
                entity_id=mapping_id, detail={"label": before["label"]}, actor=actor,
            )
        self.db.execute(
            "UPDATE review_queue SET resolved_at = ?, resolution = ? "
            "WHERE stage = 'synthesise' AND resolved_at IS NULL "
            "AND reason IN ('contestable_mapping','unmapped_label') AND detail = ?",
            (now, "settled", f"{before['role']}: {before['label']}"),
        )

    # =====================================================================
    # 3. orientation, and 4. harmonisation
    # =====================================================================

    def set_orientation(
        self, construct_id: int, orientation: str, *, actor: str | None = None
    ) -> None:
        """Fix which pole of a construct counts as "more".

        Always the person's decision. It determines the sign of every finding
        that touches the construct, so a model choosing it would be choosing
        what the review concludes.
        """
        actor = actor or self.audit.actor
        text = " ".join(orientation.split())
        if not text:
            raise SynthesisError(
                "An orientation has to say which direction counts as more, "
                'for example "higher trust in local government".'
            )
        before = self.db.query_one(
            "SELECT orientation FROM construct WHERE id = ?", (construct_id,)
        )
        if before is None:
            raise SynthesisError(f"No construct {construct_id}.")
        self.db.execute(
            "UPDATE construct SET orientation = ?, orientation_set_by = ?, "
            "orientation_set_at = ? WHERE id = ?",
            (text, actor, utc_now(), construct_id),
        )
        self.audit.log(
            "synthesise", "orientation_set", entity="construct",
            entity_id=construct_id,
            detail={"from": before["orientation"], "to": text}, actor=actor,
        )

    def constructs_without_orientation(self) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.query(
                "SELECT * FROM construct WHERE status = 'approved' "
                "AND is_residual = 0 AND orientation = '' ORDER BY position, id"
            )
        ]

    #: Words that mark a label as naming the *absence* or *reverse* of the
    #: thing its construct is oriented on. A relationship to "distrust" when
    #: the construct is oriented on "higher trust" runs the other way, and
    #: counting it unflipped would record two agreeing studies as a
    #: disagreement.
    _REVERSE_MARKERS = (
        "dis", "mis", "un", "non", "anti", "lack of", "absence of", "loss of",
        "low ", "lower ", "reduced ", "decreased ", "declining ", "negative ",
        "barrier", "obstacle", "constraint", "opposition", "resistance",
    )

    def harmonise(self, *, actor: str | None = None) -> StepOutcome:
        """Re-express every relationship against the reference orientations.

        A relationship is only counted when both of its ends map to a real
        construct with an orientation set. Everything else is stored with the
        reason it does not count, so the inventory can always account for a
        relationship that went missing between extraction and grading.
        """
        actor = actor or self.audit.actor
        self._require_codebook()
        missing = self.constructs_without_orientation()
        if missing:
            raise SynthesisError(
                "These constructs have no reference orientation yet: "
                + ", ".join(c["name"] for c in missing)
                + ". Until each one says which direction counts as more, a "
                "positive finding and a negative one cannot be compared."
            )

        run_id, baseline = self._start_run("harmonise")
        outcome = StepOutcome(run_id=run_id, step="harmonise")

        mappings = {
            (r["label_norm"], r["role"]): r
            for r in self.db.query(
                "SELECT m.*, c.name AS construct_name, c.orientation, "
                "c.is_residual FROM label_mapping m "
                "LEFT JOIN construct c ON c.id = m.construct_id"
            )
        }
        relationships = self.db.query(
            "SELECT rel.*, ex.design_family, ex.country, ex.appraisal_concern "
            "FROM relationship rel "
            "LEFT JOIN report_extraction ex "
            "  ON ex.record_id = rel.record_id AND ex.coder_role = rel.coder_role "
            "WHERE rel.coder_role = 'ai' ORDER BY rel.record_id, rel.position"
        )

        counts = {
            "n_relationships": len(relationships),
            "n_counted": 0,
            "n_flipped": 0,
            "n_unmapped": 0,
            "n_residual": 0,
            "n_non_voting": 0,
            "n_no_direction": 0,
        }
        with self.db.transaction():
            # Counted from the directions being replaced.
            self.db.execute("DELETE FROM direction_link")
            self.db.execute(
                "DELETE FROM harmonised_relationship WHERE relationship_id IN "
                "(SELECT id FROM relationship WHERE coder_role = 'ai')"
            )
            for rel in relationships:
                self._harmonise_one(dict(rel), mappings, run_id, counts)

        outcome.counts = counts
        outcome.messages.append(
            f"{counts['n_counted']} of {len(relationships)} relationship(s) "
            f"will be counted; {counts['n_flipped']} had their sign flipped "
            "to match the reference orientations."
        )
        if counts["n_non_voting"]:
            outcome.messages.append(
                f"{counts['n_non_voting']} relationship(s) come from reviews "
                "or conceptual papers and do not vote."
            )
        if counts["n_unmapped"] or counts["n_residual"]:
            outcome.messages.append(
                f"{counts['n_unmapped'] + counts['n_residual']} relationship(s) "
                "have an end that maps to no construct, so they cannot be "
                "counted. They are listed with the reason."
            )
        return self._finish_run(outcome, baseline, actor)

    def _harmonise_one(
        self,
        rel: dict[str, Any],
        mappings: dict[tuple[str, str], Any],
        run_id: int,
        counts: dict[str, int],
    ) -> None:
        def construct_for(label: str, role: str) -> Any:
            if not label:
                return None
            found = mappings.get((normalise_title(label), role))
            # Asked about and never placed is not mapped.
            return None if found is None or found["construct_id"] is None else found

        predictor = construct_for(rel["predictor_label"], "predictor")
        outcome_map = construct_for(rel["outcome_label"], "outcome")
        mediator = construct_for(rel["mediator_label"], "mediator")
        moderator = construct_for(rel["moderator_label"], "moderator")

        counted, excluded_reason = 1, ""
        if predictor is None or outcome_map is None:
            counted, excluded_reason = 0, "an end of this relationship is not mapped"
            counts["n_unmapped"] += 1
        elif predictor["is_residual"] or outcome_map["is_residual"]:
            counted, excluded_reason = 0, (
                f"an end maps to the residual code {RESIDUAL_CONSTRUCT!r}"
            )
            counts["n_residual"] += 1
        elif (rel.get("design_family") or "") in NON_VOTING_FAMILIES:
            counted, excluded_reason = 0, (
                f"the report is a {rel['design_family']}, which reports other "
                "studies' data rather than collecting its own"
            )
            counts["n_non_voting"] += 1
        elif rel["direction"] in ("unclear",):
            counted, excluded_reason = 0, "the report does not say which way it runs"
            counts["n_no_direction"] += 1

        direction = rel["direction"]
        flipped = 0
        flip_reason = ""
        if counted:
            flips = []
            for side, mapping in (("predictor", predictor), ("outcome", outcome_map)):
                label = rel[f"{side}_label"]
                if self._runs_against(label, mapping):
                    flips.append(
                        f"{side} {label!r} names the reverse of "
                        f"{mapping['construct_name']!r} "
                        f"(oriented on {mapping['orientation']!r})"
                    )
            # Two reversals cancel: lower distrust raising lower dissatisfaction
            # is the same finding as higher trust raising higher satisfaction.
            if len(flips) % 2 == 1:
                direction = _flip(direction)
                flipped = 1
                flip_reason = "; ".join(flips)
            elif flips:
                flip_reason = (
                    "both ends name reverses, which cancel: "
                    + "; ".join(flips)
                )
            counts["n_counted"] += 1
            counts["n_flipped"] += flipped

        self.db.insert(
            "harmonised_relationship",
            {
                "relationship_id": rel["id"],
                "record_id": rel["record_id"],
                "predictor_construct": predictor["construct_id"] if predictor else None,
                "outcome_construct": outcome_map["construct_id"] if outcome_map else None,
                "mediator_construct": mediator["construct_id"] if mediator else None,
                "moderator_construct": moderator["construct_id"] if moderator else None,
                "original_direction": rel["direction"],
                "direction": direction,
                "flipped": flipped,
                "flip_reason": flip_reason,
                "counts": counted,
                "excluded_reason": excluded_reason,
                "run_id": run_id,
                "created_at": utc_now(),
            },
        )

    @classmethod
    def _runs_against(cls, label: str, mapping: Any) -> bool:
        """Whether a label names the reverse of its construct's orientation.

        A deliberately cautious test. It fires only when the label carries a
        reversing marker that the orientation does not, so "distrust" against
        an orientation of "higher trust" flips, while "distrust" against an
        orientation of "higher distrust" does not. Every flip is recorded
        with this reasoning attached, so a reviewer can see and undo it.
        """
        stated = mapping["reversed"] if "reversed" in mapping.keys() else None
        if stated is not None:
            return bool(stated)
        orientation = _NOT_REVERSALS.sub(" ", (mapping["orientation"] or "").casefold())
        text = _NOT_REVERSALS.sub(" ", (label or "").casefold())
        construct = (mapping["construct_name"] or "").casefold()
        for marker in cls._REVERSE_MARKERS:
            if marker.endswith(" "):
                hit = marker in f"{text} "
                in_orientation = marker in f"{orientation} "
            else:
                hit = bool(re.search(rf"\b{re.escape(marker)}", text))
                in_orientation = bool(
                    re.search(rf"\b{re.escape(marker)}", orientation)
                )
            if hit and not in_orientation and marker not in construct:
                return True
        return False

    def sign_flips(self) -> list[dict[str, Any]]:
        """Every flip, for the reviewer to check and the Methods to report."""
        return [
            dict(r)
            for r in self.db.query(
                "SELECT h.*, r.predictor_label, r.outcome_label, rec.title "
                "FROM harmonised_relationship h "
                "JOIN relationship r ON r.id = h.relationship_id "
                "JOIN record rec ON rec.id = h.record_id "
                "WHERE h.flipped = 1 ORDER BY h.record_id"
            )
        ]

    def uncounted_relationships(self) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.query(
                "SELECT h.*, r.predictor_label, r.outcome_label "
                "FROM harmonised_relationship h "
                "JOIN relationship r ON r.id = h.relationship_id "
                "WHERE h.counts = 0 ORDER BY h.record_id"
            )
        ]

    # =====================================================================
    # 5. dataset linkage
    # =====================================================================

    def study_descriptions(self) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.query(
                "SELECT r.id AS record_id, r.title, r.authors, r.year, "
                "ex.country, ex.setting, ex.population, ex.design, "
                "ex.design_family, ex.sampling, ex.sample_size, "
                "ex.sample_size_text, ex.time_horizon, ex.appraisal_concern "
                "FROM record r "
                "JOIN report_extraction ex ON ex.record_id = r.id "
                "  AND ex.coder_role = 'ai' "
                "WHERE r.active = 1 ORDER BY r.id"
            )
        ]

    def find_dataset_links(self, *, actor: str | None = None) -> StepOutcome:
        """Look for reports that share a body of fieldwork.

        Two passes. The first is offline and cheap: it scores every pair on
        shared authors, country, setting, sample size and time horizon. Only
        pairs that clear a threshold are put to the model, because a review
        of 80 reports has 3,160 pairs and almost all of them are obviously
        unrelated.

        Nothing is merged here. Every candidate is stored as a proposal for
        the person to confirm or reject, because a wrong merge silently
        deletes a vote and a wrong split silently doubles one.
        """
        actor = actor or self.audit.actor
        studies = self.study_descriptions()
        run_id, baseline = self._start_run("linkage")
        outcome = StepOutcome(run_id=run_id, step="linkage")

        candidates: list[tuple[dict[str, Any], dict[str, Any], float, dict[str, Any]]] = []
        for i, a in enumerate(studies):
            for b in studies[i + 1 :]:
                score, signals = score_shared_dataset(a, b)
                if score >= self.settings.linkage_threshold:
                    candidates.append((a, b, score, signals))

        n_asked = n_proposed = n_unusable = 0
        for a, b, score, signals in candidates:
            judgement = None
            try:
                result = self.client.ask(
                    "synthesise:linkage",
                    system=linkage_system(),
                    user=linkage_user(a, b),
                    schema=LinkageJudgement,
                    entity="record",
                    entity_id=a["record_id"],
                    max_tokens=600,
                )
                judgement = result.value
                n_asked += 1
            except (BudgetExceeded, RateLimitError) as exc:
                outcome.status = "paused"
                outcome.messages.append(str(exc))
                break
            except ResponseFormatError:
                # One unusable answer must not end the run. The pair is judged
                # on what is stored, and put to the reviewer if it scores high.
                n_unusable += 1

            combined = (score + judgement.confidence) / 2 if judgement else score
            if judgement and judgement.same_dataset == "no":
                continue
            if combined < self.settings.linkage_propose_above:
                continue
            reason = (
                (judgement.reason or "the model gave no reason") if judgement
                else "matched on stored fields"
            )
            if judgement:
                signals = {**signals, "model": judgement.shared_signals}
            self.db.execute(
                "INSERT OR IGNORE INTO dataset_link"
                "(record_a, record_b, score, signals, reason, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (
                    min(a["record_id"], b["record_id"]),
                    max(a["record_id"], b["record_id"]),
                    round(combined, 4),
                    json.dumps(signals),
                    reason,
                    utc_now(),
                ),
            )
            n_proposed += 1

        outcome.counts = {
            "n_studies": len(studies),
            "n_pairs": len(studies) * (len(studies) - 1) // 2,
            "n_candidates": len(candidates),
            "n_asked": n_asked,
            "n_proposed": n_proposed,
        }
        if n_unusable:
            outcome.messages.append(
                f"The model's answer could not be used for {n_unusable} pair(s); "
                "those were judged on their stored details alone."
            )
        outcome.messages.append(
            f"{n_proposed} possible shared dataset(s) found among "
            f"{len(studies)} reports. Confirm or reject each one; reports "
            "are only collapsed into a single vote once you confirm."
        )
        return self._finish_run(outcome, baseline, actor)

    def proposed_links(self) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.query(
                "SELECT l.*, ra.title AS title_a, rb.title AS title_b "
                "FROM dataset_link l "
                "JOIN record ra ON ra.id = l.record_a "
                "JOIN record rb ON rb.id = l.record_b "
                "WHERE l.status = 'proposed' ORDER BY l.score DESC"
            )
        ]

    def decide_link(
        self,
        link_id: int,
        *,
        confirmed: bool,
        reason: str = "",
        actor: str | None = None,
    ) -> None:
        actor = actor or self.audit.actor
        row = self.db.query_one("SELECT * FROM dataset_link WHERE id = ?", (link_id,))
        if row is None:
            raise SynthesisError(f"No dataset link {link_id}.")
        self.db.execute(
            "UPDATE dataset_link SET status = ?, decided_by = ?, decided_at = ?, "
            "decision_reason = ? WHERE id = ?",
            (
                "confirmed" if confirmed else "rejected",
                actor,
                utc_now(),
                reason,
                link_id,
            ),
        )
        self.audit.log(
            "synthesise",
            "dataset_link_confirmed" if confirmed else "dataset_link_rejected",
            entity="dataset_link", entity_id=link_id,
            detail={
                "record_a": row["record_a"],
                "record_b": row["record_b"],
                "reason": reason,
            },
            actor=actor,
        )

    def build_datasets(self, *, actor: str | None = None) -> StepOutcome:
        """Group reports into datasets using the confirmed links only.

        A report with no confirmed link is its own dataset of one, which is
        the usual case. Confirmed links are transitive: if A shares a sample
        with B and B with C, all three are one dataset, because they are all
        the same fieldwork.
        """
        actor = actor or self.audit.actor
        run_id, baseline = self._start_run("linkage")
        outcome = StepOutcome(run_id=run_id, step="datasets")

        studies = {s["record_id"]: s for s in self.study_descriptions()}
        parent = {record_id: record_id for record_id in studies}

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        n_links = 0
        for row in self.db.query(
            "SELECT record_a, record_b FROM dataset_link WHERE status = 'confirmed'"
        ):
            a, b = row["record_a"], row["record_b"]
            if a not in parent or b not in parent:
                continue
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
                n_links += 1

        groups: dict[int, list[int]] = {}
        for record_id in studies:
            groups.setdefault(find(record_id), []).append(record_id)

        with self.db.transaction():
            self.db.execute("DELETE FROM direction_link")
            # The votes were counted on the datasets being replaced.
            stale = self.db.execute("DELETE FROM link_vote").rowcount
            self.db.execute("UPDATE harmonised_relationship SET dataset_id = NULL")
            self.db.execute("DELETE FROM dataset_member")
            self.db.execute("DELETE FROM dataset")
            for root, members in sorted(groups.items()):
                members.sort()
                primary = studies[members[0]]
                dataset_id = self.db.insert(
                    "dataset",
                    {
                        "label": (primary["title"] or f"record {members[0]}")[:120],
                        "country": primary.get("country") or "",
                        "note": (
                            f"{len(members)} reports share this dataset"
                            if len(members) > 1
                            else ""
                        ),
                        "created_at": utc_now(),
                    },
                )
                for record_id in members:
                    self.db.insert(
                        "dataset_member",
                        {
                            "dataset_id": dataset_id,
                            "record_id": record_id,
                            "is_primary": int(record_id == members[0]),
                            "added_at": utc_now(),
                        },
                    )
            self.db.execute(
                "UPDATE harmonised_relationship SET dataset_id = ("
                "  SELECT dataset_id FROM dataset_member m "
                "   WHERE m.record_id = harmonised_relationship.record_id)"
            )

        shared = sum(1 for members in groups.values() if len(members) > 1)
        outcome.counts = {
            "n_reports": len(studies),
            "n_datasets": len(groups),
            "n_shared": shared,
            "n_links_applied": n_links,
        }
        outcome.messages.append(
            f"{len(studies)} report(s) form {len(groups)} dataset(s); "
            f"{shared} dataset(s) are reported more than once and vote once."
        )
        if stale:
            outcome.messages.append(
                "The links were graded on the earlier datasets. Count and grade "
                "them again."
            )
        return self._finish_run(outcome, baseline, actor)

    # =====================================================================
    # 6. counting and grading
    # =====================================================================

    def _vote_rows(self) -> list[dict[str, Any]]:
        """Every direct test that counts, with its study context.

        A moderation says whether something changes a link, not which way the
        link runs, and an indirect effect is one part of a link that its
        direct test already reports. Neither is a vote on the link.
        """
        return [
            dict(r)
            for r in self.db.query(
                "SELECT h.id, h.dataset_id, h.record_id, "
                # Not significant is no effect here, whichever way it leaned.
                "       CASE WHEN rel.significance = 'not_significant' "
                "                 AND h.direction IN ('positive', 'negative') "
                "            THEN 'none' ELSE h.direction END AS direction, "
                "       h.predictor_construct, h.outcome_construct, "
                "       p.name AS predictor_name, o.name AS outcome_name, "
                "       rel.evidence_basis, rel.significance, "
                "       rel.predictor_label, rel.outcome_label, "
                "       ex.design_family, ex.country, ex.appraisal_concern, "
                "       ex.sample_size "
                "FROM harmonised_relationship h "
                "JOIN relationship rel ON rel.id = h.relationship_id "
                "JOIN construct p ON p.id = h.predictor_construct "
                "JOIN construct o ON o.id = h.outcome_construct "
                "LEFT JOIN report_extraction ex "
                "  ON ex.record_id = h.record_id AND ex.coder_role = 'ai' "
                "WHERE h.counts = 1 AND h.dataset_id IS NOT NULL "
                "  AND rel.relationship_type NOT IN ('mediation', 'moderation')"
            )
        ]

    @staticmethod
    def _reconcile(directions: list[str]) -> tuple[str, bool]:
        """One dataset's verdict when its reports say different things.

        Reports of the same fieldwork disagreeing is a real occurrence --
        different models, different subsamples. The dataset votes 'mixed',
        which counts in the denominator but for neither side, and the
        conflict is flagged. Picking a winner here would hide inside one
        vote a disagreement the review ought to show.
        """
        distinct = set(directions)
        if len(distinct) == 1:
            return directions[0], False
        directional = {d for d in distinct if d in ("positive", "negative")}
        if len(directional) > 1:
            return "mixed", True
        if directional:
            # A direction and some nulls: the direction stands, flagged.
            return directional.pop(), True
        return "mixed", True

    def collect_votes(
        self, rows: Sequence[dict[str, Any]] | None = None
    ) -> dict[tuple[int, int], list[Vote]]:
        """One vote per dataset per construct pair."""
        rows = self._vote_rows() if rows is None else rows
        grouped: dict[tuple[int, int], dict[int, list[dict[str, Any]]]] = {}
        for row in rows:
            key = (row["predictor_construct"], row["outcome_construct"])
            grouped.setdefault(key, {}).setdefault(row["dataset_id"], []).append(row)

        votes: dict[tuple[int, int], list[Vote]] = {}
        for key, by_dataset in grouped.items():
            for dataset_id, members in by_dataset.items():
                direction, conflict = self._reconcile([m["direction"] for m in members])
                first = members[0]
                votes.setdefault(key, []).append(
                    Vote(
                        dataset_id=dataset_id,
                        direction=direction,
                        country=first.get("country") or "",
                        design_family=first.get("design_family") or "",
                        evidence_basis=_strongest_basis(
                            [m.get("evidence_basis") or "asserted" for m in members]
                        ),
                        appraisal_concern=_worst_concern(
                            [m.get("appraisal_concern") or "unclear" for m in members]
                        ),
                        n_reports=len({m["record_id"] for m in members}),
                    )
                )
                if conflict:
                    self._conflicts.append((key, dataset_id))
        return votes

    def grade(self, *, actor: str | None = None) -> StepOutcome:
        """Count the votes and grade every link."""
        actor = actor or self.audit.actor
        self._require_codebook()
        if not self.db.query_one("SELECT 1 FROM harmonised_relationship"):
            raise SynthesisError(
                "Nothing has been harmonised yet. Run the harmonisation step "
                "so that every finding is expressed against the same "
                "reference orientations before they are counted together."
            )
        if not self.db.query_one("SELECT 1 FROM dataset"):
            raise SynthesisError(
                "The datasets have not been built. Until reports are grouped "
                "into datasets, a team that published one survey four times "
                "would out-vote four independent studies."
            )

        run_id, baseline = self._start_run("grade")
        outcome = StepOutcome(run_id=run_id, step="grade")
        self._conflicts = []
        votes = self.collect_votes()
        names = {
            r["id"]: r["name"] for r in self.db.query("SELECT id, name FROM construct")
        }

        by_grade: dict[str, int] = {}
        with self.db.transaction():
            self.db.execute("DELETE FROM link_vote")
            # A link keeps its id when it is graded again: explanations,
            # propositions and figures all point at it.
            earlier = {
                r["link_key"]: dict(r)
                for r in self.db.query("SELECT * FROM graded_link ORDER BY id")
            }
            current = {link_key(names[p], names[o]) for p, o in votes}
            outcome.messages.extend(
                self._drop_links([r for k, r in earlier.items() if k not in current])
            )
            # The checks were run on the grades being replaced.
            self.db.execute("DELETE FROM sensitivity_result")
            for (predictor, outcome_id), link_votes in sorted(votes.items()):
                key = link_key(names[predictor], names[outcome_id])
                for vote in link_votes:
                    self.db.insert(
                        "link_vote",
                        {
                            "run_id": run_id,
                            "predictor_construct": predictor,
                            "outcome_construct": outcome_id,
                            "dataset_id": vote.dataset_id,
                            "direction": vote.direction,
                            "n_relationships": vote.n_reports,
                            "within_dataset_conflict": int(
                                ((predictor, outcome_id), vote.dataset_id)
                                in self._conflicts
                            ),
                            "country": vote.country,
                            "design_family": vote.design_family,
                            "evidence_basis": vote.evidence_basis,
                            "appraisal_concern": vote.appraisal_concern,
                            "created_at": utc_now(),
                        },
                    )
                graded = grade_link(link_votes, self.settings.grading)
                by_grade[graded.grade] = by_grade.get(graded.grade, 0) + 1
                self._store_graded(
                    run_id, key, predictor, outcome_id, graded, earlier.get(key)
                )

        outcome.counts = {"n_links": len(votes), **{f"n_{k}": v for k, v in by_grade.items()}}
        note = self.settings.grading.unreachable_note()
        if note:
            outcome.messages.append(note)
        if self._conflicts:
            outcome.messages.append(
                f"In {len(self._conflicts)} case(s) one dataset gives more "
                "than one result for the same link (for example significant "
                "for one group and not for another). The dataset still votes "
                "once: with its direction if every directional result agrees, "
                "as mixed if not. Each case is marked."
            )
        outcome.messages.append(
            f"{len(votes)} link(s) graded: "
            + ", ".join(f"{v} {k}" for k, v in sorted(by_grade.items()))
            + "."
        )
        return self._finish_run(outcome, baseline, actor)

    def _store_graded(
        self,
        run_id: int,
        key: str,
        predictor: int,
        outcome_id: int,
        graded: GradedLink,
        earlier: dict[str, Any] | None = None,
    ) -> int:
        values = {
            "run_id": run_id,
            "link_key": key,
            "predictor_construct": predictor,
            "outcome_construct": outcome_id,
            "direction": graded.direction,
            "grade": graded.grade,
            "grade_reason": graded.grade_reason,
            "rule_applied": graded.rule_applied,
            "n_datasets": graded.n_datasets,
            "n_reports": graded.n_reports,
            "n_agree": graded.n_agree,
            "n_oppose": graded.n_oppose,
            "n_null": graded.n_null,
            "n_unclear": graded.n_unclear,
            "n_countries": graded.n_countries,
            "countries": json.dumps(graded.countries),
            "proportion": graded.interval.proportion,
            "ci_low": graded.interval.low,
            "ci_high": graded.interval.high,
            "ci_level": graded.interval.level,
            "sign_p": graded.sign.p_value,
            "sign_significant": int(graded.sign.significant),
            "evidence_bases": json.dumps(graded.evidence_bases),
            "design_families": json.dumps(graded.design_families),
            "created_at": utc_now(),
        }
        if earlier is None:
            return self.db.insert("graded_link", values)
        if earlier["grade_overridden"]:
            # The reviewer's grade stands; what the rules now say sits beside it.
            values["original_grade"] = values["grade"]
            values["grade"] = earlier["grade"]
        self.db.execute(
            f"UPDATE graded_link SET {', '.join(f'{c} = :{c}' for c in values)} "
            "WHERE id = :id",
            {**values, "id": earlier["id"]},
        )
        return earlier["id"]

    def _drop_links(self, links: list[dict[str, Any]]) -> list[str]:
        """Remove links no dataset supports any more, and what rests on them."""
        if not links:
            return []
        n_cited = 0
        for link in links:
            n_cited += self.db.scalar(
                "SELECT COUNT(*) FROM proposition_link WHERE graded_link_id = ?",
                (link["id"],),
            ) or 0
            for table in ("proposition_link", "framework_element", "contradiction"):
                self.db.execute(
                    f"DELETE FROM {table} WHERE graded_link_id = ?", (link["id"],)
                )
            self.db.execute("DELETE FROM graded_link WHERE id = ?", (link["id"],))
        message = (
            f"{len(links)} link(s) no longer have a dataset behind them and were removed."
        )
        if n_cited:
            message += (
                f" Propositions cited them {n_cited} time(s): read those propositions again."
            )
        return [message]

    def graded_inventory(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.query("SELECT * FROM v_graded_inventory")]

    def override_grade(
        self,
        graded_link_id: int,
        grade: str,
        *,
        reason: str,
        actor: str | None = None,
    ) -> None:
        """A reviewer overruling a grade. The original is kept beside it."""
        actor = actor or self.audit.actor
        if not reason.strip():
            raise SynthesisError(
                "An overridden grade needs a reason: it is the only thing "
                "that explains the inventory to a reader who recounts it."
            )
        before = self.db.query_one(
            "SELECT * FROM graded_link WHERE id = ?", (graded_link_id,)
        )
        if before is None:
            raise SynthesisError(f"No graded link {graded_link_id}.")
        self.db.execute(
            "UPDATE graded_link SET grade = ?, grade_overridden = 1, "
            "original_grade = ?, override_reason = ?, overridden_by = ?, "
            "overridden_at = ? WHERE id = ?",
            (
                grade,
                before["original_grade"] or before["grade"],
                reason,
                actor,
                utc_now(),
                graded_link_id,
            ),
        )
        self.audit.log_override(
            "synthesise", "graded_link", graded_link_id, "grade",
            before["grade"], grade, reason=reason, actor=actor,
        )

    # =====================================================================
    # 6b. counting by direction of effect
    # =====================================================================

    #: The main count and two checks on it. Each is the same rule over
    #: different studies.
    DIRECTION_ANALYSES = {
        "all": "Every included study",
        "no_high_concern": "Without studies of high methodological concern",
        "late_exclusions_back": "With the studies excluded after extraction put back",
    }

    def set_single_direction(
        self, construct_id: int, single: bool, *, actor: str | None = None
    ) -> None:
        """Say whether "more" of a construct means one thing.

        A construct such as traveller profile holds age, gender and income
        together. Its links can be graded, but counting which way they point
        would add up unlike things, so the direction count leaves them out.
        """
        self.db.execute(
            "UPDATE construct SET no_single_direction = ? WHERE id = ?",
            (int(not single), construct_id),
        )
        self.audit.log(
            "synthesise", "single_direction_set", actor=actor or self.audit.actor,
            entity="construct", entity_id=construct_id, detail={"single": single},
        )

    def _direction_results(self, analysis: str) -> list[Result]:
        rows = [dict(r) for r in self.db.query(
            "SELECT h.dataset_id, h.flipped, h.direction, h.predictor_construct AS p, "
            "       h.outcome_construct AS o, rel.direction AS reported, rel.strength, "
            "       rel.statistic, rel.significance, rel.relationship_type, ex.design_family, "
            "       ex.appraisal_concern "
            "FROM harmonised_relationship h "
            "JOIN relationship rel ON rel.id = h.relationship_id "
            "LEFT JOIN report_extraction ex "
            "  ON ex.record_id = h.record_id AND ex.coder_role = 'ai' "
            "WHERE h.counts = 1 AND h.dataset_id IS NOT NULL")]
        if analysis == "no_high_concern":
            rows = [r for r in rows if r["appraisal_concern"] != "high"]
        elif analysis == "late_exclusions_back":
            rows += self._set_aside_rows()
        skip = {r["id"] for r in self.db.query(
            "SELECT id FROM construct WHERE no_single_direction = 1")}
        out = []
        for row in rows:
            if (row["relationship_type"] in ("mediation", "moderation") or row["p"] == row["o"]
                    or {row["p"], row["o"]} & skip):
                continue
            pointed = row["direction"] in ("positive", "negative")
            # A direction noted for a result that was not significant says
            # which way it leaned. It is not a clear result.
            clear = pointed and row.get("significance") != "not_significant"
            turn = -1 if row["flipped"] else 1
            if pointed:
                sign = 1 if row["direction"] == "positive" else -1
            else:
                sign = effect_sign(row["strength"], row["statistic"])
                sign = None if sign is None else sign * turn
            beta = None
            if (row["relationship_type"] in ("association", "prediction")
                    and row["design_family"] not in
                    ("randomised_experiment", "quasi_experiment", "qualitative")):
                beta = coefficient(row["strength"])
                beta = None if beta is None else beta * turn
            out.append(Result((row["p"], row["o"]), row["dataset_id"], sign, clear, beta))
        return out

    def _set_aside_rows(self) -> list[dict[str, Any]]:
        """The findings of studies excluded after extraction, put in line with the rest."""
        mappings = {
            (r["label_norm"], r["role"]): r
            for r in self.db.query(
                "SELECT m.*, c.name AS construct_name, c.orientation, c.is_residual "
                "FROM label_mapping m LEFT JOIN construct c ON c.id = m.construct_id")
        }
        members = {r["record_id"]: r["dataset_id"]
                   for r in self.db.query("SELECT record_id, dataset_id FROM dataset_member")}
        shared: dict[int, int] = {}
        for link in self.db.query(
                "SELECT record_a, record_b FROM dataset_link WHERE status = 'confirmed'"):
            for one, other in ((link["record_a"], link["record_b"]),
                               (link["record_b"], link["record_a"])):
                if one not in members and other in members:
                    shared[one] = members[other]
        rows = []
        for aside in self.db.query("SELECT record_id, rows FROM set_aside_extraction"):
            kept = json.loads(aside["rows"])
            study = next(iter(kept.get("report_extraction") or []), {})
            if (study.get("design_family") or "") in NON_VOTING_FAMILIES:
                continue
            for rel in kept.get("relationship") or []:
                if rel["coder_role"] != "ai" or rel["direction"] == "unclear":
                    continue
                ends = [mappings.get((normalise_title(rel[f"{role}_label"]), role))
                        for role in ("predictor", "outcome")]
                if any(e is None or e["construct_id"] is None or e["is_residual"] for e in ends):
                    continue
                flipped = sum(self._runs_against(rel[f"{role}_label"], e) for role, e in
                              zip(("predictor", "outcome"), ends)) % 2
                rows.append({
                    "dataset_id": shared.get(aside["record_id"], -aside["record_id"]),
                    "flipped": flipped,
                    "direction": _flip(rel["direction"]) if flipped else rel["direction"],
                    "p": ends[0]["construct_id"], "o": ends[1]["construct_id"],
                    "reported": rel["direction"], "strength": rel["strength"],
                    "statistic": rel["statistic"],
                    "significance": rel.get("significance") or "",
                    "relationship_type": rel["relationship_type"],
                    "design_family": study.get("design_family"),
                    "appraisal_concern": study.get("appraisal_concern"),
                })
        return rows

    def count_directions(self, *, actor: str | None = None) -> StepOutcome:
        """Count which way each sample points, for every link and both checks."""
        actor = actor or self.audit.actor
        self._require_codebook()
        if not self.db.query_one("SELECT 1 FROM harmonised_relationship WHERE counts = 1"):
            raise SynthesisError(
                "Nothing has been harmonised yet. Press Harmonise the directions first.")
        if not self.db.query_one("SELECT 1 FROM dataset"):
            raise SynthesisError(
                "The datasets have not been built yet. Press Build the datasets first.")
        run_id, baseline = self._start_run("grade")
        outcome = StepOutcome(run_id=run_id, step="direction")
        names = {r["id"]: r["name"] for r in self.db.query("SELECT id, name FROM construct")}
        rules = self.settings.direction
        has_late = self.db.scalar("SELECT COUNT(*) FROM set_aside_extraction WHERE rows <> '{}'")
        with self.db.transaction():
            self.db.execute("DELETE FROM direction_link")
            for analysis in self.DIRECTION_ANALYSES:
                if analysis == "late_exclusions_back" and not has_late:
                    continue
                for link in count_links(self._direction_results(analysis), rules).values():
                    self.db.insert("direction_link", {
                        "run_id": run_id, "analysis": analysis,
                        "link_key": link_key(names[link.link[0]], names[link.link[1]]),
                        "predictor_construct": link.link[0], "outcome_construct": link.link[1],
                        "n_samples": link.n, "n_positive": link.n_positive,
                        "n_negative": link.n_negative, "n_unclear": link.n_unclear,
                        "n_clear_positive": link.n_clear_positive,
                        "n_clear_negative": link.n_clear_negative,
                        "share": link.share, "sign_p": link.sign_p,
                        "median_beta": link.median_beta, "verdict": link.verdict,
                        "created_at": utc_now(),
                    })
        unsettled = [r for r in self._direction_results("all") if not r.clear]
        main = self.direction_links()
        judged = [r for r in main if r["verdict"] != "too few"]
        kept = [r for r in judged if r["verdict"] == "consistent"]
        outcome.counts = {
            "n_links": len(main), "n_judged": len(judged), "n_consistent": len(kept),
            "n_not_significant": len(unsettled),
            "n_sign_read": sum(r.sign is not None for r in unsettled),
        }
        outcome.messages.append(
            f"{len(judged)} links were tested in at least {rules.min_samples} samples. "
            f"{len(kept)} are consistent and {len(judged) - len(kept)} contested. "
            + rules.describe())
        return self._finish_run(outcome, baseline, actor)

    def direction_links(self, analysis: str = "all") -> list[dict[str, Any]]:
        """The links with the most samples first."""
        return [dict(r) for r in self.db.query(
            "SELECT * FROM direction_link WHERE analysis = ? "
            "ORDER BY n_samples DESC, link_key", (analysis,))]

    # =====================================================================
    # 7a. sensitivity analyses
    # =====================================================================

    #: Each analysis is the same counting over a filtered set of votes, which
    #: is why the grading rules take plain data and know nothing of the
    #: database. The alternative strong rule is the one exception: it changes
    #: the thresholds rather than the evidence.
    SENSITIVITY = {
        "alternative_strong_rule": (
            "A stricter strong rule: seven datasets and three countries.",
            None,
        ),
        "exclude_high_concern": (
            "Studies with a high appraisal concern removed.",
            lambda row: row.get("appraisal_concern") != "high",
        ),
        "quantitative_only": (
            "Only findings resting on a reported statistic.",
            lambda row: row.get("evidence_basis") == "statistical",
        ),
        "experiments_only": (
            "Only randomised and quasi-experimental designs.",
            lambda row: row.get("design_family")
            in ("randomised_experiment", "quasi_experiment"),
        ),
        "observational_only": (
            "Only observational designs.",
            lambda row: row.get("design_family")
            in ("cross_sectional", "longitudinal", "case_study"),
        ),
    }

    def run_sensitivity(self, *, actor: str | None = None) -> StepOutcome:
        """Re-count under each variant and report what moved."""
        actor = actor or self.audit.actor
        base = {
            row["link_key"]: row
            for row in self.db.query("SELECT * FROM graded_link")
        }
        if not base:
            raise SynthesisError("Nothing has been graded yet.")

        run_id, baseline = self._start_run("sensitivity")
        outcome = StepOutcome(run_id=run_id, step="sensitivity")
        rows = self._vote_rows()
        names = {
            r["id"]: r["name"] for r in self.db.query("SELECT id, name FROM construct")
        }
        self._conflicts = []

        n_changed = 0
        with self.db.transaction():
            self.db.execute("DELETE FROM sensitivity_result")
            for analysis, (description, predicate) in self.SENSITIVITY.items():
                if analysis == "alternative_strong_rule":
                    rules = GradingRules(
                        **{
                            **self.settings.grading.as_dict(),
                            "strong_min_datasets": 7,
                            "strong_min_countries": 3,
                            "asserted_bases": tuple(
                                self.settings.grading.asserted_bases
                            ),
                        }
                    )
                    kept = rows
                else:
                    rules = self.settings.grading
                    kept = [r for r in rows if predicate(r)]

                votes = self.collect_votes(kept)
                for key_pair, link_votes in votes.items():
                    key = link_key(names[key_pair[0]], names[key_pair[1]])
                    original = base.get(key)
                    if original is None:
                        continue
                    graded = grade_link(link_votes, rules)
                    changed_grade = graded.grade != original["grade"]
                    changed_sign = (
                        graded.direction != original["direction"]
                        and graded.direction in ("positive", "negative")
                        and original["direction"] in ("positive", "negative")
                    )
                    if not (changed_grade or changed_sign):
                        continue
                    n_changed += 1
                    self.db.insert(
                        "sensitivity_result",
                        {
                            "run_id": run_id,
                            "analysis": analysis,
                            "description": description,
                            "link_key": key,
                            "base_grade": original["grade"],
                            "new_grade": graded.grade,
                            "base_direction": original["direction"],
                            "new_direction": graded.direction,
                            "changed_grade": int(changed_grade),
                            "changed_sign": int(changed_sign),
                            "n_datasets": graded.n_datasets,
                            "base_n_datasets": original["n_datasets"],
                            "detail": json.dumps(graded.as_dict()),
                            "created_at": utc_now(),
                        },
                    )
                # A link that disappears entirely under a filter is itself a
                # finding: the evidence rested on the studies removed.
                for key, original in base.items():
                    if key in {
                        link_key(names[a], names[b]) for a, b in votes
                    }:
                        continue
                    n_changed += 1
                    self.db.insert(
                        "sensitivity_result",
                        {
                            "run_id": run_id,
                            "analysis": analysis,
                            "description": description,
                            "link_key": key,
                            "base_grade": original["grade"],
                            "new_grade": "none",
                            "base_direction": original["direction"],
                            "new_direction": "none",
                            "changed_grade": 1,
                            "changed_sign": 0,
                            "n_datasets": 0,
                            "base_n_datasets": original["n_datasets"],
                            "detail": json.dumps(
                                {"note": "no datasets remain under this analysis"}
                            ),
                            "created_at": utc_now(),
                        },
                    )

        outcome.counts = {"n_analyses": len(self.SENSITIVITY), "n_changed": n_changed}
        outcome.messages.append(
            f"{n_changed} link-and-analysis combination(s) changed grade or "
            f"sign across {len(self.SENSITIVITY)} analyses."
            if n_changed
            else "No link changed grade or sign under any analysis."
        )
        return self._finish_run(outcome, baseline, actor)

    def sensitivity_results(self) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.query(
                "SELECT * FROM sensitivity_result ORDER BY analysis, link_key"
            )
        ]

    # =====================================================================
    # 7b. contradictions
    # =====================================================================

    def explain_contradictions(
        self,
        *,
        actor: str | None = None,
        on_progress: ProgressFn | None = None,
    ) -> StepOutcome:
        """Explain each contested link from the study characteristics."""
        actor = actor or self.audit.actor
        contested = [
            dict(r)
            for r in self.db.query(
                "SELECT * FROM graded_link WHERE grade = 'contested' "
                "ORDER BY link_key"
            )
        ]
        run_id, baseline = self._start_run("contradiction")
        outcome = StepOutcome(run_id=run_id, step="contradiction")
        if not contested:
            # Zeroes rather than an empty dict: a step that ran and found
            # nothing should read differently from a step that never ran.
            outcome.counts = {"n_contested": 0, "n_explained": 0}
            outcome.messages.append("No link is contested.")
            return self._finish_run(outcome, baseline, actor)

        decided = {
            r["link_key"]
            for r in self.db.query(
                "SELECT DISTINCT link_key FROM contradiction WHERE status <> 'proposed'"
            )
        }
        contested = [link for link in contested if link["link_key"] not in decided]
        rows = self._vote_rows()
        names = {
            r["id"]: r["name"] for r in self.db.query("SELECT id, name FROM construct")
        }
        n_explained = 0
        for index, link in enumerate(contested, 1):
            if on_progress:
                on_progress(index - 1, len(contested), f"Link {index} of {len(contested)}")
            predictor = names.get(link["predictor_construct"], "?")
            outcome_name = names.get(link["outcome_construct"], "?")
            relevant = [
                r
                for r in rows
                if r["predictor_construct"] == link["predictor_construct"]
                and r["outcome_construct"] == link["outcome_construct"]
            ]
            sides = {"positive": [], "negative": [], "none": []}
            for row in relevant:
                if row["direction"] in sides:
                    sides[row["direction"]].append(
                        {
                            # Which study, and what it called the two things:
                            # without these the model cannot tell a real
                            # disagreement from one study split across sides,
                            # nor see that the studies tested different things.
                            "dataset": row.get("dataset_id"),
                            "tested": (
                                f"{row.get('predictor_label') or ''} -> "
                                f"{row.get('outcome_label') or ''}"
                            ),
                            "country": row.get("country"),
                            "design_family": row.get("design_family"),
                            "sample_size": row.get("sample_size"),
                            "appraisal_concern": row.get("appraisal_concern"),
                        }
                    )
            try:
                result = self.client.ask(
                    "synthesise:contradiction",
                    system=contradiction_system(),
                    user=contradiction_user(
                        predictor,
                        outcome_name,
                        sides["positive"],
                        sides["negative"],
                        sides["none"],
                    ),
                    schema=ContradictionExplanation,
                    entity="graded_link",
                    entity_id=link["id"],
                    max_tokens=900,
                )
            except (BudgetExceeded, RateLimitError) as exc:
                outcome.status = "paused"
                outcome.messages.append(str(exc))
                break
            except ResponseFormatError as exc:
                outcome.messages.append(
                    f"No usable explanation came back for {link['link_key']} "
                    f"({exc}). Run this step again to retry it."
                )
                continue
            explanation: ContradictionExplanation = result.value
            # A second run replaces what nobody has decided yet. What the
            # reviewer accepted or rejected stays, and is not asked over.
            self.db.execute(
                "DELETE FROM contradiction WHERE link_key = ? AND status = 'proposed'",
                (link["link_key"],),
            )
            self.db.execute(
                "INSERT OR REPLACE INTO contradiction"
                "(run_id, link_key, graded_link_id, explanation_type, explanation, "
                " suggestion_type, suggested_moderator, suggested_split, "
                " supporting, ai_call_id, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    link["link_key"],
                    link["id"],
                    explanation.explanation_type,
                    explanation.explanation,
                    explanation.suggestion_type,
                    explanation.suggested_moderator,
                    json.dumps(explanation.split_into),
                    json.dumps(
                        {k: len(v) for k, v in sides.items()}
                    ),
                    result.ai_call_id,
                    utc_now(),
                ),
            )
            n_explained += 1

        outcome.counts = {"n_contested": len(contested), "n_explained": n_explained}
        outcome.messages.append(
            f"{n_explained} contested link(s) explained. Accept or reject "
            "each suggestion; nothing is applied until you do."
        )
        return self._finish_run(outcome, baseline, actor)

    def contradictions(self) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.db.query(
                "SELECT * FROM contradiction ORDER BY link_key"
            )
        ]

    def decide_contradiction(
        self,
        contradiction_id: int,
        *,
        accepted: bool,
        reason: str = "",
        actor: str | None = None,
    ) -> None:
        actor = actor or self.audit.actor
        self.db.execute(
            "UPDATE contradiction SET status = ?, decided_by = ?, decided_at = ?, "
            "decision_reason = ? WHERE id = ?",
            (
                "accepted" if accepted else "rejected",
                actor,
                utc_now(),
                reason,
                contradiction_id,
            ),
        )
        self.audit.log(
            "synthesise",
            "contradiction_accepted" if accepted else "contradiction_rejected",
            entity="contradiction", entity_id=contradiction_id,
            detail={"reason": reason}, actor=actor,
        )

    # -- estimating --------------------------------------------------------

    def estimate(self, step: str) -> CostEstimate:
        """What one step would cost before it runs (integrity rule 5)."""
        if step == "codebook":
            protocol_text, _ = self._protocol()
            info = self.project.info()
            prompts = [
                (
                    codebook_system(protocol_text, info.get("objectives", "")),
                    codebook_user(self.labels()),
                )
            ]
            return self.client.estimate(
                prompts, schema=CodebookProposal, expected_completion_tokens=1400
            )
        if step == "doubtful":
            constructs = self.constructs(status="approved")
            system = mapping_system(constructs) if constructs else ""
            doubtful = self._with_examples(self.doubtful_labels())
            size = self.settings.mapping_batch
            return self.client.estimate(
                [(system, mapping_user(doubtful[i:i + size]))
                 for i in range(0, len(doubtful), size)],
                schema=MappingAnswer, expected_completion_tokens=140 * size)
        if step == "mapping":
            constructs = self.constructs(status="approved")
            system = mapping_system(constructs) if constructs else ""
            known = {(normalise_title(row["label"]), row["role"])
                     for row, _, _ in self._answers_in_the_log()}
            pending = self._with_examples([
                row for row in self._pending_labels()
                if (normalise_title(row["label"]), row["role"]) not in known])
            batches = [
                pending[i : i + self.settings.mapping_batch]
                for i in range(0, len(pending), self.settings.mapping_batch)
            ]
            return self.client.estimate(
                [(system, mapping_user(batch)) for batch in batches],
                schema=MappingAnswer,
                expected_completion_tokens=140 * self.settings.mapping_batch,
            )
        if step == "linkage":
            studies = self.study_descriptions()
            prompts = []
            for i, a in enumerate(studies):
                for b in studies[i + 1 :]:
                    score, _ = score_shared_dataset(a, b)
                    if score >= self.settings.linkage_threshold:
                        prompts.append((linkage_system(), linkage_user(a, b)))
            return self.client.estimate(
                prompts, schema=LinkageJudgement, expected_completion_tokens=120
            )
        if step == "contradiction":
            n = self.db.scalar(
                "SELECT COUNT(*) FROM graded_link WHERE grade = 'contested'"
            )
            prompts = [
                (contradiction_system(), contradiction_user("a", "b", [], []))
            ] * int(n or 0)
            return self.client.estimate(
                prompts,
                schema=ContradictionExplanation,
                expected_completion_tokens=300,
            )
        raise SynthesisError(f"No estimate for step {step!r}.")


def link_key(predictor: str, outcome: str) -> str:
    """A stable, readable identifier for a link.

    Readable on purpose: it appears in the framework's propositions and in
    the sensitivity tables, and "trust -> participation" tells a reader what
    L17 does not.
    """
    return f"{predictor.strip()} -> {outcome.strip()}"


def _strongest_basis(bases: Sequence[str]) -> str:
    for basis in ("statistical", "thematic", "asserted"):
        if basis in bases:
            return basis
    return "asserted"


def _worst_concern(concerns: Sequence[str]) -> str:
    for concern in ("high", "moderate", "unclear", "low"):
        if concern in concerns:
            return concern
    return "unclear"
