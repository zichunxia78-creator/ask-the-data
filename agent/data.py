"""Load sales CSVs with explicit, documented typing.

Every column is read as text first so identifiers keep leading zeros
(e.g. store_no "010386"). Only known numeric columns are converted, and any
non-blank value that fails conversion is counted rather than silently dropped.
Blank cells become missing (NaN); nothing is imputed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
PREPARED_CSV = DATA_DIR / "iowa_2025_20_stores_prepared.csv"
RAW_CSV = DATA_DIR / "iowa_2025_20_stores.csv"
DICTIONARY_CSV = DATA_DIR / "data_dictionary.csv"

NUMERIC_COLUMNS = (
    "pack",
    "bottle_volume_ml",
    "state_bottle_cost",
    "state_bottle_retail",
    "sales_bottles",
    "sales_dollars",
    "sales_liters",
    "sales_gallons",
)
DATE_COLUMN = "ordered_on"

# Declared coverage of the source extract (docs/data_profile.json:
# source_date_min/max). Coverage is the requested calendar year, not the
# first/last observed order date: 2025-01-01 has no orders, but it is still
# inside coverage, so "2025" must count as covered rather than partial.
COVERAGE = (pd.Timestamp("2025-01-01"), pd.Timestamp("2025-12-31"))

# Teaching-view description, used for scope statements in later stages.
VIEWS = {
    "prepared": {
        "path": PREPARED_CSV,
        "description": "20 included stores, calendar 2025, exact duplicate rows "
        "removed (teaching assumption, not an agency correction).",
    },
    "raw": {
        "path": RAW_CSV,
        "description": "20 included stores, calendar 2025, original subset "
        "including 4,802 exact repeated rows.",
    },
}


@dataclass
class LoadReport:
    """What happened while typing the CSV. Reported, never hidden."""

    path: str
    rows: int
    columns: int
    blank_by_column: Dict[str, int] = field(default_factory=dict)
    unparseable_numeric: Dict[str, int] = field(default_factory=dict)
    unparseable_dates: int = 0


@dataclass
class Dataset:
    df: pd.DataFrame
    view: str
    report: LoadReport
    description: str = ""
    coverage: Optional[tuple] = None  # (start, end) inclusive; None = use observed dates

    @property
    def date_min(self) -> Optional[pd.Timestamp]:
        if DATE_COLUMN not in self.df:
            return None
        return self.df[DATE_COLUMN].min()

    @property
    def date_max(self) -> Optional[pd.Timestamp]:
        if DATE_COLUMN not in self.df:
            return None
        return self.df[DATE_COLUMN].max()


def load_csv(path: Path | str) -> tuple[pd.DataFrame, LoadReport]:
    """Read any CSV in this project with text-first typing.

    Works on the real files and on the synthetic fixtures, which contain only
    some of the columns.
    """
    path = Path(path)
    # keep_default_na=False + na_values=[""]: only truly blank cells are
    # missing; strings like "NA" or "None" stay as text.
    df = pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[""])
    report = LoadReport(path=str(path), rows=len(df), columns=df.shape[1])
    report.blank_by_column = {c: int(df[c].isna().sum()) for c in df.columns}

    for col in NUMERIC_COLUMNS:
        if col not in df:
            continue
        converted = pd.to_numeric(df[col], errors="coerce")
        bad = int((converted.isna() & df[col].notna()).sum())
        if bad:
            report.unparseable_numeric[col] = bad
        df[col] = converted.astype("float64")

    if DATE_COLUMN in df:
        parsed = pd.to_datetime(df[DATE_COLUMN], format="%Y-%m-%d", errors="coerce")
        report.unparseable_dates = int((parsed.isna() & df[DATE_COLUMN].notna()).sum())
        df[DATE_COLUMN] = parsed

    return df, report


def load_view(view: str = "prepared") -> Dataset:
    """Load one of the supplied views. Default is the prepared teaching view."""
    if view not in VIEWS:
        raise ValueError(f"Unknown view {view!r}; expected one of {sorted(VIEWS)}")
    df, report = load_csv(VIEWS[view]["path"])
    return Dataset(df=df, view=view, report=report,
                   description=VIEWS[view]["description"], coverage=COVERAGE)


def load_fixture(path: Path | str) -> Dataset:
    """Load a synthetic evaluation fixture. Never mixed with the real data."""
    df, report = load_csv(path)
    return Dataset(df=df, view=f"fixture:{Path(path).name}", report=report,
                   description="Synthetic evaluation fixture; not real business records.")


def load_dictionary() -> pd.DataFrame:
    return pd.read_csv(DICTIONARY_CSV, dtype=str, keep_default_na=False)
