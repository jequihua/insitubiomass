"""Command-line entry point for individual-tree biomass estimation."""
from __future__ import annotations

import argparse
import logging
import platform
import re
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any, Optional

logger = logging.getLogger("miaproc.cli")


SUCCESS_EXIT = 0
VALIDATION_EXIT = 3
RUNTIME_EXIT = 4


def _local_path(value: str) -> Path:
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", value) and not PureWindowsPath(value).drive:
        raise argparse.ArgumentTypeError("Supply a local or mounted filesystem path")
    return Path(value)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="miaproc", description="Individual-tree biomass estimation")
    sub = parser.add_subparsers(dest="command", required=True)
    biomass = sub.add_parser(
        "biomass",
        help="Enrich tree tables and validate run records.",
        description="Enrich individual-tree Parquet files and validate completed runs.",
    )
    biomass_sub = biomass.add_subparsers(
        dest="biomass_command", metavar="<biomass_command>"
    )
    biomass_sub.required = True

    biomass_enrich = biomass_sub.add_parser(
        "enrich-table",
        help=(
            "Enrich a tree table with biomass estimate + "
            "equation-used identifier (exactly 2 appended columns)."
        ),
        description=(
            "Read an individual-tree table from Parquet, enrich it "
            "with individual-tree allometric estimates, and "
            "write the same table back with exactly two appended "
            "columns: a numeric biomass estimate and the "
            "equation-used identifier (the matched equation's "
            "source_record_id). Original rows + columns are preserved "
            "verbatim; ineligible rows (missing dbh_cm, non-adult "
            "life_stage for direct biomass, species not matched) are "
            "kept with NaN/None in the two appended columns. Default "
            "dataset is 'dina' (mangrove direct-biomass equations from "
            "the external equation catalog)."
        ),
    )
    biomass_enrich.add_argument(
        "--input-table",
        required=True,
        type=_local_path,
        help="Path to the input tree table (.parquet or .pq).",
    )
    biomass_enrich.add_argument(
        "--output-table",
        required=True,
        type=_local_path,
        help=(
            "Path to write the enriched table. Format inferred from "
            "extension (.parquet or .pq)."
        ),
    )
    biomass_enrich.add_argument(
        "--output-run-json",
        required=True,
        type=_local_path,
        help="Path to write the run-metadata JSON.",
    )
    biomass_enrich.add_argument(
        "--dataset",
        default="dina",
        help=(
            "source_dataset filter for the external equation catalog. "
            "Default 'dina' (mangrove direct-biomass equations); use "
            "'infys' for the Mexican volume workbook; pass an empty "
            "string to disable the dataset filter."
        ),
    )
    biomass_enrich.add_argument(
        "--equations-path",
        type=_local_path,
        required=True,
        help="Path to the external allometric equation Parquet.",
    )
    biomass_enrich.add_argument(
        "--equation-col", action="append", default=[], metavar="FIELD=COLUMN",
        help="Read a canonical equation field from this catalog column. Repeat per field.",
    )
    biomass_enrich.add_argument(
        "--state",
        default=None,
        help=(
            "Optional state filter (Mexican state for 'infys' rows; "
            "'dina' rows have no state and match via the any-state "
            "fallback)."
        ),
    )
    biomass_enrich.add_argument(
        "--response-variable",
        default=None,
        help=(
            "Optional response_variable filter (e.g. 'B' for biomass "
            "kg, 'V' for volume m3). Defaults to no filter."
        ),
    )
    # BiomassColumns overrides — keep aligned with the BiomassColumns
    # constructor so the CLI mirrors the library defaults.
    biomass_enrich.add_argument(
        "--species-col",
        default="species",
        help="Input column name for species (default: 'species').",
    )
    biomass_enrich.add_argument(
        "--dbh-col",
        default="dbh_cm",
        help="Input column name for DBH in cm (default: 'dbh_cm').",
    )
    biomass_enrich.add_argument(
        "--height-col",
        default="tree_height_m",
        help=(
            "Input column name for total height in metres (default: "
            "'tree_height_m'). Optional for direct-biomass 'dina' rows."
        ),
    )
    biomass_enrich.add_argument(
        "--life-stage-col",
        default="life_stage",
        help=(
            "Input column name for life-stage classification (default: "
            "'life_stage'). Direct-biomass requires the value to "
            "normalize to 'Adult'."
        ),
    )
    # Output column names — stable defaults, but overridable.
    biomass_enrich.add_argument(
        "--biomass-estimate-col",
        default="biomass_estimate",
        help=(
            "Name of the appended numeric estimate column "
            "(default: 'biomass_estimate')."
        ),
    )
    biomass_enrich.add_argument(
        "--equation-used-col",
        default="equation_used",
        help=(
            "Name of the appended equation-used identifier column, "
            "sourced from the matched equation's source_record_id "
            "(default: 'equation_used')."
        ),
    )

    validate = biomass_sub.add_parser("validate-run", help="Validate a closed run JSON and its Parquet table.")
    validate.add_argument("--run-json", required=True, type=_local_path)

    return parser


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _package_versions() -> dict[str, Optional[str]]:
    """Best-effort version capture for the run metadata JSON."""
    from importlib.metadata import version

    versions = {"python": platform.python_version()}
    for name in ("miaproc", "pandas", "numpy", "pyarrow"):
        try:
            versions[name] = version(name)
        except Exception:
            versions[name] = None
    return versions


def _equation_field_map(overrides: list[str]) -> dict[str, str]:
    mapping = {}
    for override in overrides:
        field, sep, column = override.partition("=")
        if not sep or not field or not column or field in mapping:
            raise ValueError(f"Expected a unique --equation-col FIELD=COLUMN, got {override!r}")
        mapping[field] = column
    return mapping


def _validate_biomass_enrich_args(args: argparse.Namespace) -> None:
    for path in (args.input_table, args.equations_path, args.output_table):
        if path.suffix.lower() not in (".parquet", ".pq"):
            raise ValueError(f"Expected a .parquet or .pq file: {path}")
    for path in (args.input_table, args.equations_path):
        if not path.is_file():
            raise ValueError(f"Expected an individual input file: {path}")
    table, record = args.output_table.resolve(), args.output_run_json.resolve()
    if table == record or table in record.parents or record in table.parents:
        raise ValueError("The output table and run JSON need separate file paths")
    for path in (args.output_table, args.output_run_json):
        if path.exists() or path.is_symlink():
            raise ValueError(f"Output path already exists: {path}")
    if args.biomass_estimate_col == args.equation_used_col:
        raise ValueError(
            "--biomass-estimate-col and --equation-used-col must differ "
            f"(got {args.biomass_estimate_col!r} for both)."
        )


def _run_biomass_enrich_table_command(args: argparse.Namespace) -> int:
    """Run the biomass table-enrichment command."""
    started_at = _utc_now_iso()
    try:
        _validate_biomass_enrich_args(args)
    except ValueError as exc:
        logger.error("Argument validation failed: %s", exc)
        return VALIDATION_EXIT

    try:
        from miaproc.biomass import BiomassColumns
        from miaproc.biomass.equations import prepare_equations
        from miaproc.biomass.parquet import enrich_parquet, read_parquet_input
        from miaproc.biomass.publication import publish_run

        trees, tree_identity = read_parquet_input(args.input_table)
        field_map = _equation_field_map(args.equation_col)
        catalog, equation_identity = read_parquet_input(args.equations_path)
        equations = prepare_equations(catalog, field_map=field_map)

        cols = BiomassColumns(species=args.species_col, dbh_cm=args.dbh_col,
                              height_m=args.height_col, life_stage=args.life_stage_col)
        dataset = args.dataset or None
        out, match_status_counts = enrich_parquet(
            trees, equations, cols, estimate_name=args.biomass_estimate_col, id_name=args.equation_used_col,
            state=args.state, response_variable=args.response_variable, dataset=dataset,
        )
        skipped_count = out[args.biomass_estimate_col].null_count
        estimated_count = len(out) - skipped_count
    except SystemExit:
        raise
    except Exception as exc:
        logger.error("Runtime processing failure: %s", exc)
        traceback.print_exc()
        return RUNTIME_EXIT

    try:
        ended_at = _utc_now_iso()
        run_metadata: dict[str, Any] = {
            "command": "biomass enrich-table",
            "stage": "biomass_enrich_table",
            "timestamps": {"started_at": started_at, "ended_at": ended_at},
            "row_counts": {
                "input": len(trees),
                "output": int(len(out)),
                "estimated": estimated_count,
                "skipped": skipped_count,
            },
            "match_status_counts": {
                str(k): int(v) for k, v in match_status_counts.items()
            },
            "config": {
                "dataset": dataset,
                "state": args.state,
                "response_variable": args.response_variable,
                "equations_source": str(args.equations_path),
                "equation_field_map": field_map,
                "columns": cols.as_run_columns(),
            },
            "output_columns_appended": [
                args.biomass_estimate_col,
                args.equation_used_col,
            ],
            "inputs": {
                "mode": "file",
                "input_table": str(args.input_table),
                "tree": tree_identity,
                "equations": equation_identity,
            },
            "versions": _package_versions(),
            "exit_code": SUCCESS_EXIT,
        }
        publish_run(out, run_metadata, args.output_table, args.output_run_json)
    except Exception as exc:
        logger.error("Failed to write biomass artifacts: %s", exc)
        traceback.print_exc()
        return RUNTIME_EXIT

    logger.info(
        "Biomass enrich-table done. rows=%d estimated=%d skipped=%d "
        "table=%s exit=%d",
        len(out),
        estimated_count,
        skipped_count,
        args.output_table,
        SUCCESS_EXIT,
    )
    return SUCCESS_EXIT


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def _configure_logging() -> None:
    if logger.handlers:
        return
    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(
        logging.Formatter("[%(asctime)s] %(levelname)s %(name)s: %(message)s")
    )
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def main(argv: Optional[list[str]] = None) -> int:
    _configure_logging()
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.biomass_command == "enrich-table":
        return _run_biomass_enrich_table_command(args)
    from miaproc.biomass.publication import validate_run

    try:
        validate_run(args.run_json)
    except Exception as exc:
        logger.error("Run validation failed: %s", exc)
        return VALIDATION_EXIT
    return SUCCESS_EXIT


if __name__ == "__main__":
    sys.exit(main())
