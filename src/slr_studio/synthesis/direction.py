"""Counting votes by direction of effect.

The graded inventory counts a study for a link when it reports a significant
result. That treats a small study with an unclear result as evidence of no
effect, which the Cochrane Handbook (chapter 12) advises against. This count
asks a different question: which way does each result point, significant or not?

* A significant result has the direction it was recorded with.
* A result recorded as not significant, or mixed, takes the sign of the
  coefficient or the difference the article reports. The sign is read from the
  recorded statistics by the fixed rules in :func:`effect_sign`. Where they
  give none, or several that differ, the result has no direction; it still
  counts among the results of its study.
* A sample has a direction for a link when at least 70% of its results agree
  (Hilton Boon & Thomson, 2021), and otherwise has none.
* A link is **consistent** when at least five samples tested it and at least
  75% of them, those without a direction included, point the same way. With
  five samples or more it is otherwise **contested**. Links with fewer samples
  are counted and not judged.

Nothing here touches the database or a model, so the same findings always give
the same counts.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from .stats import sign_test

__all__ = ["DirectionLink", "DirectionRules", "Result", "count_links", "coefficient",
           "effect_sign"]


@dataclass(frozen=True)
class DirectionRules:
    """The thresholds. All are conventions, so all are stated in the output."""

    within_sample: float = 0.70
    across_samples: float = 0.75
    min_samples: int = 5
    #: A median coefficient needs at least this many samples behind it.
    min_coefficients: int = 4

    def describe(self) -> str:
        return (
            f"A sample points one way when at least {self.within_sample:.0%} of its results "
            f"do. A link is consistent when at least {self.min_samples} samples tested it and "
            f"at least {self.across_samples:.0%} of them point the same way."
        )


@dataclass(frozen=True)
class Result:
    """One reported test of a link, already in the reviewer's orientation."""

    link: tuple[int, int]
    dataset_id: int
    #: 1, -1, or None when the article gives no usable sign.
    sign: int | None
    #: Reported as significant (or, in qualitative work, plainly stated).
    clear: bool
    beta: float | None = None


@dataclass
class DirectionLink:
    """How the samples behind one link point."""

    link: tuple[int, int]
    n: int
    n_positive: int
    n_negative: int
    n_unclear: int
    #: Samples whose every result was significant in the same direction.
    n_clear_positive: int
    n_clear_negative: int
    sign_p: float
    share: float
    verdict: str
    median_beta: float | None
    by_dataset: dict[int, int] = field(default_factory=dict)


_MINUS = str.maketrans({"−": "-", "–": "-", "‐": "-", "‑": "-"})
_NUMBER = r"[$€£¥]?\s*(-?\s*\d*\.?\d+)"
#: Statistics that carry a sign. t, F and χ² are left out: articles often print
#: t without its sign, and the other two have none.
_SIGNED = re.compile(
    r"(?:β|γ|\bbeta\b|\bgamma\b|\bb\b|\bcoeff?(?:icient)?s?\b\.?|\bestimate\b|\beffect\b"
    r"|\bdifference\b|Δ|\bd\b|\bg\b|\br\b|\bz\b)\s*(?:\([^)]*\))?\s*(?:=|:|of|was)?\s*" + _NUMBER,
    re.IGNORECASE,
)
#: "M_AI = 5.66 vs. M_human = 5.35": the first group minus the second, because
#: a link names the treated group first.
_MEANS = re.compile(
    r"\bM[\s_]*(?:[A-Za-z][\w-]*)?\s*=\s*" + _NUMBER
    + r"\s*(?:\([^)]*\))?\s*(?:,|;|vs\.?|versus|and)\s*"
    r"(?:[A-Za-z][\w-]*\s+)?(?:M[\s_]*(?:[A-Za-z][\w-]*)?\s*=\s*)?" + _NUMBER,
)
#: A third group after the first two: the link has no single difference.
_THIRD = re.compile(_MEANS.pattern + r"\s*(?:\([^)]*\))?\s*(?:,|and|vs\.?)\s*" + _NUMBER)
_STUDY = re.compile(r"\b(?:study|studies|experiment)\s*(\d)", re.IGNORECASE)
_BARE = re.compile(r"(-?\s*0?\.\d+)\s*\*{0,3}")
_BETA = re.compile(
    r"\s*(?:[^;]*?)(?:β|beta|path coefficient)\s*=?\s*(-?\s*\d*\.\d+)", re.IGNORECASE)


def _value(text: str) -> float:
    return float(text.replace(" ", ""))


def effect_sign(*statistics_reported: str) -> int | None:
    """The sign of the reported effect, or None when it cannot be told."""
    text = " ; ".join(s for s in statistics_reported if s).translate(_MINUS)
    values = [_value(m[1]) for m in _SIGNED.finditer(text)]
    if not values and statistics_reported:
        # The whole entry is one number: a coefficient given without its letter.
        bare = _BARE.fullmatch((statistics_reported[0] or "").translate(_MINUS).strip())
        values = [_value(bare[1])] if bare else []
    if not values:
        if _THIRD.search(text):
            return None
        values = [_value(m[1]) - _value(m[2]) for m in _MEANS.finditer(text)]
        # Several studies, but the means of only one: the others are unknown.
        if len(set(_STUDY.findall(text))) > max(1, len(values)):
            return None
    signs = {1 if v > 0 else -1 for v in values if v}
    return signs.pop() if len(signs) == 1 else None


def coefficient(strength: str) -> float | None:
    """The first standardised coefficient in *strength*, if there is one."""
    text = (strength or "").translate(_MINUS).strip()
    found = _BETA.match(text) or _BARE.fullmatch(text)
    if not found:
        return None
    value = _value(found[1])
    return value if abs(value) <= 1 else None


def _sample_direction(signs: Sequence[int | None], needed: float) -> int:
    if sum(s == 1 for s in signs) / len(signs) >= needed:
        return 1
    if sum(s == -1 for s in signs) / len(signs) >= needed:
        return -1
    return 0


def count_links(results: Iterable[Result], rules: DirectionRules | None = None
                ) -> dict[tuple[int, int], DirectionLink]:
    """One vote per sample per link, by direction."""
    rules = rules or DirectionRules()
    grouped: dict[tuple[int, int], dict[int, list[Result]]] = {}
    for result in results:
        grouped.setdefault(result.link, {}).setdefault(result.dataset_id, []).append(result)

    out: dict[tuple[int, int], DirectionLink] = {}
    for link, samples in grouped.items():
        by = {d: _sample_direction([r.sign for r in rs], rules.within_sample)
              for d, rs in samples.items()}
        clear = {d: rs[0].sign for d, rs in samples.items()
                 if all(r.clear for r in rs) and len({r.sign for r in rs}) == 1}
        n = len(by)
        positive = sum(v == 1 for v in by.values())
        negative = sum(v == -1 for v in by.values())
        share = max(positive, negative) / n
        verdict = ("too few" if n < rules.min_samples
                   else "consistent" if share >= rules.across_samples else "contested")
        betas = [statistics.mean(b) for rs in samples.values()
                 if (b := [r.beta for r in rs if r.beta is not None])]
        out[link] = DirectionLink(
            link=link, n=n, n_positive=positive, n_negative=negative,
            n_unclear=n - positive - negative,
            n_clear_positive=sum(v == 1 for v in clear.values()),
            n_clear_negative=sum(v == -1 for v in clear.values()),
            sign_p=sign_test(positive, negative).p_value, share=share, verdict=verdict,
            median_beta=(statistics.median(betas)
                         if len(betas) >= rules.min_coefficients else None),
            by_dataset=by,
        )
    return out
