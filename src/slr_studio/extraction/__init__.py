"""Data extraction.

One row per report describing the study, one row per relationship it states,
each with the authors' own labels and the page the words came from. A separate
blind pass re-derives every direction from its quotation, and an optional
second coder codes a reproducible sample so inter-coder agreement can be
reported.
"""

from .engine import (
    ExtractionEngine,
    ExtractionError,
    ExtractionOutcome,
    ExtractionSettings,
)
from .schemas import (
    DirectionCheck,
    ExtractionAnswer,
    Relationship,
    ReportExtraction,
    Theory,
    instrument_for,
)
from .second_coder import SecondCoder, CoderComparison

from .again import read_own_fields, start_again, what_would_go
from .hand_check import ANSWERS, HandCheck, describe_finding
from .corrections import apply_corrections, plan_corrections, read_correction_file
from .importer import import_extraction, plan_import, read_extraction_file

__all__ = [
    "read_own_fields",
    "start_again",
    "what_would_go",
    "apply_corrections",
    "plan_corrections",
    "read_correction_file",
    "ANSWERS",
    "HandCheck",
    "describe_finding",
    "import_extraction",
    "plan_import",
    "read_extraction_file",
    "ExtractionEngine",
    "ExtractionSettings",
    "ExtractionOutcome",
    "ExtractionError",
    "ExtractionAnswer",
    "ReportExtraction",
    "Relationship",
    "DirectionCheck",
    "Theory",
    "instrument_for",
    "SecondCoder",
    "CoderComparison",
]
