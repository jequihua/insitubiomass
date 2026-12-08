from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from collections.abc import Mapping
from typing import Optional

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .columns import validate_field_type

CATALOG_FIELDS = (
    "scientific_name_apg_raw", "state", "assignment_level", "source_dataset",
    "response_variable", "response_units", "source_record_id", "equation_code",
    "equation_numpy", "equation_numpy_wd_fixed", "dbh_min_cm", "dbh_max_cm",
    "height_min_m", "height_max_m", "source_reference",
)
EXTERNAL_CATALOG = "miaproc.external_catalog"


@dataclass(frozen=True)
class EquationMatch:
    row: pd.Series
    match_status: str  # e.g. "exact_state", "fallback_any_state"
    assignment_level_used: int


def load_equations(path: str | Path, *, field_map: Mapping[str, str] | None = None) -> pd.DataFrame:
    """Load a local Parquet file, mapping canonical fields to supplied column names."""
    path = Path(path)
    if path.suffix.lower() not in (".parquet", ".pq") or not path.is_file():
        raise ValueError(f"Expected an individual .parquet or .pq catalog file: {path}")
    with path.open("rb") as stream:
        return prepare_equations(pq.ParquetFile(stream).read(), field_map=field_map)


def prepare_equations(table: pa.Table, *, field_map: Mapping[str, str] | None) -> pd.DataFrame:
    """Validate an external catalog and apply its canonical field names."""
    mapping = {} if field_map is None else dict(field_map)
    for field, column in mapping.items():
        if field not in CATALOG_FIELDS:
            raise ValueError(f"Unknown equation field: {field!r}")
        if not isinstance(column, str) or not column.strip():
            raise ValueError(f"Expected a column name for {field!r}")
    sources = [mapping.get(field, field) for field in CATALOG_FIELDS]
    if len(set(sources)) != len(sources):
        raise ValueError("Ambiguous equation mapping: each field needs a distinct column")

    missing = set(mapping.values()).difference(table.column_names)
    if missing:
        raise ValueError(f"Missing mapped equation columns: {sorted(missing)}")
    renamed = {column: field for field, column in mapping.items()}
    table = table.rename_columns([renamed.get(name, name) for name in table.column_names])
    if len(set(table.column_names)) != table.num_columns:
        raise ValueError("Ambiguous equation columns after field mapping")
    numeric = {"assignment_level", "dbh_min_cm", "dbh_max_cm", "height_min_m", "height_max_m"}
    for field in table.schema:
        if field.name in CATALOG_FIELDS:
            validate_field_type(field, numeric=field.name in numeric)
    equations = table.to_pandas(ignore_metadata=True)
    if "assignment_level" in equations:
        levels = equations["assignment_level"].dropna()
        if not levels.mod(1).eq(0).all():
            raise ValueError("Catalog assignment_level must contain whole numbers")
    required = ("scientific_name_apg_raw", "source_record_id")
    missing = set(required).difference(equations.columns)
    if missing:
        raise ValueError(f"Missing required equation fields: {sorted(missing)}")
    for field in required:
        values = equations[field].astype("string").str.strip()
        if values.fillna("").eq("").any():
            raise ValueError(f"Catalog contains a missing or blank {field}")
    if not {"equation_numpy", "equation_numpy_wd_fixed"}.intersection(equations.columns):
        raise ValueError("Catalog needs equation_numpy or equation_numpy_wd_fixed")
    fixed = equations.get("equation_numpy_wd_fixed", pd.Series(index=equations.index, dtype="string"))
    if "source_dataset" in equations:
        dina = equations["source_dataset"].eq("dina")
        if fixed[dina].astype("string").fillna("").str.strip().eq("").any():
            raise ValueError("DINA catalog rows require equation_numpy_wd_fixed")
    # Validate expression syntax when a row is selected. Other catalog records
    # can belong to datasets with formulas outside this estimator's grammar.
    equations.attrs[EXTERNAL_CATALOG] = True
    return equations


def _normalize_state(s: str | None) -> str:
    if s is None or (isinstance(s, float) and pd.isna(s)):
        return ""
    return str(s).strip().lower()


def _normalize_species(s: str) -> str:
    # minimal v1: exact-ish match (case/space normalized).
    # Later you can swap in a richer normalizer without changing the API.
    return " ".join(str(s).strip().lower().split())


# Both spellings occur in tree surveys. Keys and values use the same
# case and whitespace normalization as the catalog's species names.
_SPECIES_ALIASES_NORMALIZED: dict[str, str] = {
    "rizophora mangle": "rhizophora mangle",
    "rizophora manlge": "rhizophora mangle",
}


def _resolve_species_alias(species_norm: str) -> str:
    """Resolve known species aliases after normalization."""
    return _SPECIES_ALIASES_NORMALIZED.get(species_norm, species_norm)


def match_equation(
    *,
    equations: pd.DataFrame,
    state: str | None = None,
    species: str,
    assignment_level: Optional[int] = None,
    response_variable: Optional[str] = None,
    dataset: str | None = None,
    estado: str | None = None,  # legacy alias kept for back-compat
) -> EquationMatch | None:
    """Match species + (optional) state to a single equation row.

    Policy:
      1) optionally filter by ``dataset`` (``"infys"`` for volume,
         ``"dina"`` for direct biomass).
      2) optionally filter by ``response_variable``.
      3) try ``state == provided`` (volume rows have a state; biomass
         rows have ``state is None`` and therefore won't match step 1
         on a state-filter; they'll match step 2 below).
      4) fallback to any state if step 3 finds nothing.
      5) choose ``assignment_level``: default min available (volume only;
         biomass rows have null assignment_level and select stable-first).
      6) if multiple remain, choose stable first by ``equation_code``.

    ``estado`` is a deprecated alias for ``state`` retained so existing
    callers from the legacy ``allometries_mx.parquet`` era keep working
    until they move to the new field-contract vocabulary.
    """
    if equations.empty:
        return None

    # Resolve legacy ``estado`` alias.
    if state is None and estado is not None:
        state = estado

    eq = equations.copy()

    # Optional dataset filter (``"dina"`` for direct biomass).
    if dataset is not None and "source_dataset" in eq.columns:
        eq = eq[eq["source_dataset"] == dataset]
        if eq.empty:
            return None

    # Optional response variable filter (e.g. ``"B"`` for biomass kg).
    if response_variable is not None and "response_variable" in eq.columns:
        eq = eq[eq["response_variable"] == response_variable]
        if eq.empty:
            return None

    # Normalize columns for matching, without mutating caller df.
    eq["_state_norm"] = eq.get("state", pd.Series([None] * len(eq), index=eq.index)).map(
        _normalize_state
    )
    eq["_species_norm"] = eq["scientific_name_apg_raw"].map(_normalize_species)

    # Normalize survey names before checking the known aliases.
    species_norm = _resolve_species_alias(_normalize_species(species))

    # Step 1: exact state.
    if state is not None:
        state_norm = _normalize_state(state)
        eq_state = eq[
            (eq["_state_norm"] == state_norm) & (eq["_species_norm"] == species_norm)
        ]
        if not eq_state.empty:
            return _select_one(
                eq_state,
                match_status="exact_state",
                assignment_level=assignment_level,
            )

    # Step 2: fallback to any state (this is the path direct-biomass
    # ``dina`` rows take, since their ``state`` is null).
    eq_any = eq[eq["_species_norm"] == species_norm]
    if not eq_any.empty:
        return _select_one(
            eq_any,
            match_status="fallback_any_state",
            assignment_level=assignment_level,
        )

    return None


def _select_one(
    df: pd.DataFrame,
    *,
    match_status: str,
    assignment_level: Optional[int],
) -> EquationMatch | None:
    # Decide assignment level. Biomass (dina) rows have null
    # ``assignment_level``; in that case fall through to stable-first.
    if (
        "assignment_level" not in df.columns
        or df["assignment_level"].isna().all()
    ):
        sort_col = "equation_code" if "equation_code" in df.columns else None
        chosen = (
            df.sort_values(by=[sort_col], kind="mergesort").iloc[0]
            if sort_col is not None
            else df.iloc[0]
        )
        return EquationMatch(
            row=chosen, match_status=match_status, assignment_level_used=-1
        )

    if assignment_level is None:
        # Some rows in the filtered slice may have null ``assignment_level``;
        # use ``min()`` skipping NA.
        min_level = df["assignment_level"].min(skipna=True)
        if pd.isna(min_level):
            chosen = (
                df.sort_values(by=["equation_code"], kind="mergesort").iloc[0]
                if "equation_code" in df.columns
                else df.iloc[0]
            )
            return EquationMatch(
                row=chosen,
                match_status=match_status,
                assignment_level_used=-1,
            )
        level = int(min_level)
    else:
        level = int(assignment_level)

    df_level = df[df["assignment_level"] == level]
    if df_level.empty:
        # if user asks a level not available, fall back to min available
        level = int(df["assignment_level"].min(skipna=True))
        df_level = df[df["assignment_level"] == level]

    sort_col = "equation_code" if "equation_code" in df_level.columns else None
    chosen = (
        df_level.sort_values(by=[sort_col], kind="mergesort").iloc[0]
        if sort_col is not None
        else df_level.iloc[0]
    )
    return EquationMatch(
        row=chosen, match_status=match_status, assignment_level_used=level
    )
