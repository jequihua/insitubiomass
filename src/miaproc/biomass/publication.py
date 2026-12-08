"""Publish exclusive attempt files sequentially and validate a closed pair."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
from contextlib import ExitStack
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .columns import select_tree_predictors


def _check_table_reference(reference: str) -> None:
    if not isinstance(reference, str) or any(c in reference for c in ("\\", ":")):
        raise ValueError("Invalid relative table reference")
    if any(part in ("", ".", "..") for part in reference.split("/")):
        raise ValueError("Table reference must stay inside the attempt directory")
    if Path(reference).suffix.lower() not in (".parquet", ".pq"):
        raise ValueError("Expected a Parquet file within the attempt directory")


def _windows_handle_path(stream) -> str:
    """Get the kernel's normalized DOS path for an already open file."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    get_path = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    get_path.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    get_path.restype = wintypes.DWORD
    handle = msvcrt.get_osfhandle(stream.fileno())
    size = get_path(handle, None, 0, 0)
    if not size:
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_unicode_buffer(size)
    length = get_path(handle, buffer, size, 0)
    if not 0 < length < size:
        raise OSError("Could not verify the open file path")
    return buffer.value


def _read_confined(root: Path, root_fd: int | None, reference: str) -> bytes:
    with ExitStack() as files:
        if os.name == "nt":
            path = root / reference
            stream = files.enter_context(path.open("rb"))
            expected = str(path)
            if not expected.startswith("\\\\?\\"):
                expected = ("\\\\?\\UNC\\" + expected[2:] if expected.startswith("\\\\")
                            else "\\\\?\\" + expected)
            if _windows_handle_path(stream) != expected:
                raise ValueError("Opened file differs from its confined attempt path")
        else:
            parts = reference.split("/")
            parent = root_fd
            for name in parts[:-1]:
                parent = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                files.callback(os.close, parent)
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            stream = files.enter_context(os.fdopen(fd, "rb"))
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected a regular attempt file")
        return stream.read()


def _schema_digest(schema: pa.Schema) -> str:
    return hashlib.sha256(schema.serialize()).hexdigest()


def validate_run(record: Path) -> None:
    """Verify one reader's view of a completion record and its named Parquet bytes."""
    root = record.parent.resolve(strict=True)
    with ExitStack() as files:
        root_fd = None
        if os.name != "nt":
            root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            files.callback(os.close, root_fd)
        run = json.loads(_read_confined(root, root_fd, record.name))
        outputs = run["outputs"]
        _check_table_reference(outputs["table"])
        if outputs["run_json"] != record.name or outputs["table_format"] != "parquet":
            raise ValueError("Mismatched attempt artifact")
        data = _read_confined(root, root_fd, outputs["table"])
    if (run["command"] != "biomass enrich-table" or run["stage"] != "biomass_enrich_table"
            or type(run["exit_code"]) is not int or run["exit_code"] != 0):
        raise ValueError("Expected a successful biomass enrichment record")
    for role in ("tree", "equations"):
        identity = run["inputs"][role]
        if (not isinstance(identity["path"], str) or not identity["path"]
                or type(identity["size_bytes"]) is not int or identity["size_bytes"] <= 0
                or not re.fullmatch(r"[0-9a-f]{64}", identity["sha256"])):
            raise ValueError(f"Incomplete {role} input identity")
    if (run["inputs"]["mode"] != "file" or run["inputs"]["input_table"] != run["inputs"]["tree"]["path"]
            or run["config"]["equations_source"] != run["inputs"]["equations"]["path"]):
        raise ValueError("Inconsistent input paths")
    if not {"started_at", "ended_at"} <= run["timestamps"].keys() or not {
        "dataset", "state", "response_variable", "columns", "equation_field_map"
    } <= run["config"].keys():
        raise ValueError("Incomplete run timestamps or configuration")
    if (type(outputs["size_bytes"]) is not int or outputs["size_bytes"] != len(data)
            or outputs["sha256"] != hashlib.sha256(data).hexdigest()):
        raise ValueError("Table size or digest differs from the run record")
    with pa.BufferReader(data) as stream:
        table = pq.ParquetFile(stream).read()
    if outputs["schema_sha256"] != _schema_digest(table.schema):
        raise ValueError("Table size, digest or schema differs from the run record")
    names = run["output_columns_appended"]
    if len(names) != 2 or names != table.column_names[-2:] or names[0] == names[1]:
        raise ValueError("Unexpected appended columns")
    preserved = table.select(range(table.num_columns - len(names)))
    select_tree_predictors(preserved, **run["config"]["columns"])
    estimate, equation = (table[name] for name in names)
    if estimate.type != pa.float64() or equation.type != pa.string() or not estimate.is_null().equals(equation.is_null()):
        raise ValueError("Invalid estimate or equation ID fields")
    if pc.any(pc.invert(pc.is_finite(estimate))).as_py():
        raise ValueError("Nonfinite estimate in published table")
    rows = len(table)
    skipped = estimate.null_count
    expected = {"input": rows, "output": rows, "estimated": rows - skipped, "skipped": skipped}
    counts = run["row_counts"]
    statuses = run["match_status_counts"]
    estimated_statuses = {"exact_state", "fallback_any_state"}
    skip_statuses = {"dbh_missing", "no_equation_found", "life_stage_not_adult", "height_missing"}
    if (counts != expected or any(type(n) is not int for n in counts.values())
            or statuses.keys() - (estimated_statuses | skip_statuses)
            or any(type(n) is not int or n < 0 for n in statuses.values()) or sum(statuses.values()) != rows
            or sum(statuses.get(key, 0) for key in estimated_statuses) != rows - skipped):
        raise ValueError("Run counts differ from the table")


def _copy_new(source: Path, destination: Path) -> None:
    with source.open("rb") as reader, destination.open("xb") as writer:
        shutil.copyfileobj(reader, writer, length=1024 * 1024)


def publish_run(table: pa.Table, run: dict, table_path: Path, record: Path) -> None:
    root = record.parent.resolve()
    reference = table_path.resolve().relative_to(root).as_posix()
    _check_table_reference(reference)
    with TemporaryDirectory(prefix="miaproc-") as directory:
        scratch = Path(directory)
        staged_table = scratch / reference
        staged_table.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(table, staged_table, use_compliant_nested_type=False)
        digest = hashlib.sha256(staged_table.read_bytes()).hexdigest()
        run["outputs"] = {"table": reference, "run_json": record.name, "table_format": "parquet",
                          "size_bytes": staged_table.stat().st_size, "sha256": digest,
                          "schema_sha256": _schema_digest(table.schema)}
        staged_record = scratch / record.name
        staged_record.write_text(json.dumps(run, indent=2, sort_keys=True, allow_nan=False), encoding="utf-8")
        validate_run(staged_record)
        # A Mountpoint name lookup can retain a cached miss. A fresh readdir
        # traverses the remote listing independently. Check both names before copying.
        for destination in (table_path, record):
            destination.parent.mkdir(parents=True, exist_ok=True)
            with os.scandir(destination.parent) as entries:
                if any(entry.name == destination.name for entry in entries):
                    raise FileExistsError(f"Destination already listed: {destination}")
        _copy_new(staged_table, table_path)
        _copy_new(staged_record, record)
