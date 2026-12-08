"""Single-file Parquet inputs and the row-preserving biomass projection."""
from __future__ import annotations

from collections import Counter
import hashlib
import math
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from .api import estimate_tree
from .columns import BiomassColumns, select_tree_predictors


def read_parquet_input(path: Path):
    data = path.read_bytes()
    identity = {"path": str(path), "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    with pa.BufferReader(data) as stream:
        return pq.ParquetFile(stream).read(), identity


def enrich_parquet(trees, equations, columns: BiomassColumns, *, estimate_name, id_name,
                   state, response_variable, dataset):
    predictors = select_tree_predictors(trees, **columns.as_run_columns())
    for name in (estimate_name, id_name):
        if not name.strip() or name in trees.column_names:
            raise ValueError(f"Invalid or colliding output column {name!r}")

    estimates = []
    identifiers = []
    statuses = Counter()
    for obs in predictors.to_pylist():
        result = estimate_tree(obs, equations=equations, columns=columns, state=state,
                               response_variable=response_variable, dataset=dataset)
        statuses[result["match_status"]] += 1
        estimate = result["estimate_response_variable"]
        estimates.append(estimate)
        identifiers.append(None if math.isnan(estimate) else str(result["source_record_id"]))

    values = pa.array(estimates, type=pa.float64(), from_pandas=True)
    ids = pa.array(identifiers, type=pa.string())
    return trees.append_column(estimate_name, values).append_column(id_name, ids), statuses
