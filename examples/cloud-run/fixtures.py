"""Frozen public synthetic Parquets and hand-derived expected results."""

import hashlib
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq


ROOT = Path(__file__).resolve().parent
CASES = json.loads((ROOT / "fixtures.json").read_text(encoding="utf-8"))
MAX_INPUT_BYTES = 8 * 1024


def input_paths(case):
    if case not in CASES:
        raise ValueError("unapproved fixture case")
    root = ROOT / "fixtures" / case
    return root / "observations.parquet", root / "equations.parquet"


def admitted(case, role, data):
    """Check exact bytes immediately before using either member of a pair."""
    spec = CASES.get(case, {}).get("files", {}).get(role)
    if spec is None or len(data) > MAX_INPUT_BYTES or len(data) != spec["size_bytes"]:
        raise ValueError("unapproved fixture identity or size")
    if hashlib.sha256(data).hexdigest() != spec["sha256"]:
        raise ValueError("unapproved fixture digest")


def case_args(case):
    spec = CASES[case]
    options = [] if case == "dina" else ["--dataset", case]
    for flag, column in spec["tree_flags"].items():
        options.extend([flag, column])
    for field, column in spec["equation_field_map"].items():
        options.extend(["--equation-col", f"{field}={column}"])
    return options


def table_from_fields(fields):
    """Build ordered Arrow fields and arrays, including their declared nulls."""
    return pa.table({
        name: pa.array(values, type=pa.type_for_alias(kind))
        for name, kind, values in fields
    })


def validate_pair(case, output_dir):
    """Independently compare every result field, row and mask to the frozen case."""
    spec = CASES[case]
    output_dir = Path(output_dir)
    actual = pq.ParquetFile(output_dir / "enriched.parquet").read()
    expected = table_from_fields(spec["tree"] + spec["appended"])
    if not actual.equals(expected, check_metadata=True):
        raise ValueError("enriched schema, row order, nulls or values differ from expectation")
    run = json.loads((output_dir / "run.json").read_bytes())
    for key in ("row_counts", "match_status_counts"):
        if run[key] != spec[key]:
            raise ValueError(f"unexpected {key}")
    if run["config"]["dataset"] != case or run["config"]["equation_field_map"] != spec["equation_field_map"]:
        raise ValueError("unexpected dataset or catalog mapping")
    for role, identity in spec["files"].items():
        if any(run["inputs"][role][key] != value for key, value in identity.items()):
            raise ValueError(f"unapproved {role} in run record")
