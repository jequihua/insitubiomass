from __future__ import annotations
from dataclasses import dataclass

import pyarrow as pa


def validate_field_type(field: pa.Field, *, numeric: bool) -> None:
    """Validate a consumed Parquet field while allowing missing or dictionary-encoded values."""
    dtype = field.type.value_type if pa.types.is_dictionary(field.type) else field.type
    if pa.types.is_null(dtype):
        return
    if numeric:
        valid = pa.types.is_floating(dtype) or pa.types.is_integer(dtype) or pa.types.is_decimal(dtype)
    else:
        valid = pa.types.is_string(dtype) or pa.types.is_large_string(dtype) or str(dtype) == "string_view"
    if not valid:
        raise ValueError(f"Expected a {'numeric' if numeric else 'text'} field for {field.name!r}, got {dtype}")


@dataclass(frozen=True)
class BiomassColumns:
    """Column mapping for incoming forest-structure / tree observation tables.

    Defaults follow the field-contract reference at
    ``docs/forest_data_schema.csv``: ``species``, ``dbh_cm``,
    ``tree_height_m``, ``life_stage``. These are the field names downstream
    BigQuery / colleague-facing pipelines will pass in.

    The defaults are deliberately overridable: callers with table schemas
    that use different field names can construct ``BiomassColumns(species=...,
    dbh_cm=..., height_m=..., life_stage=...)`` without rewriting the package
    matching contract. The mapping onto the equation-parquet predictor names
    (``species`` -> ``scientific_name_apg_raw``, ``dbh_cm`` -> ``diam``,
    optional ``tree_height_m`` -> ``alt``) is fixed by the parquet contract,
    not by these defaults.
    """

    species: str = "species"
    dbh_cm: str = "dbh_cm"
    height_m: str = "tree_height_m"
    life_stage: str = "life_stage"

    def as_run_columns(self) -> dict[str, str]:
        """Return the predictor mapping in the file job's run-record format."""
        return {"species": self.species, "dbh_cm": self.dbh_cm,
                "tree_height_m": self.height_m, "life_stage": self.life_stage}


def select_tree_predictors(trees: pa.Table, *, species: str, dbh_cm: str,
                           tree_height_m: str, life_stage: str) -> pa.Table:
    """Validate the recorded roles against the input table and select present predictors."""
    names = trees.column_names
    if len(set(names)) != len(names):
        raise ValueError("Tree table contains duplicate column names")
    fields = (species, dbh_cm, tree_height_m, life_stage)
    if any(not isinstance(name, str) or not name.strip() for name in fields) or len(set(fields)) != len(fields):
        raise ValueError("Tree field mappings require distinct, nonblank column names")
    defaults = BiomassColumns()
    required = {species, dbh_cm}
    for name, default in ((tree_height_m, defaults.height_m), (life_stage, defaults.life_stage)):
        if name != default:
            required.add(name)
    missing = required.difference(names)
    if missing:
        raise ValueError(f"Missing tree columns: {sorted(missing)}")
    predictors = trees.select([name for name in fields if name in names])
    for field in predictors.schema:
        validate_field_type(field, numeric=field.name in (dbh_cm, tree_height_m))
    return predictors
