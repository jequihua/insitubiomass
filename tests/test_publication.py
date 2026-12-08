"""Completion evidence on exclusive, sequential-write attempt paths."""
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from miaproc import cli
from miaproc.biomass import publication


@pytest.fixture
def inputs(tmp_path):
    tree = tmp_path / "trees.parquet"
    catalog = tmp_path / "equations.parquet"
    pq.write_table(pa.table({"species": ["Example tree", "Unknown"], "dbh_cm": [10., 9.],
                             "life_stage": ["Adult", "Adult"]}), tree)
    pq.write_table(pa.table({"scientific_name_apg_raw": ["Example tree"], "source_record_id": ["eq-1"],
                             "equation_numpy_wd_fixed": ["2 * diam"]}), catalog)
    return tree, catalog


def job(inputs, folder):
    return ["biomass", "enrich-table", "--input-table", str(inputs[0]), "--equations-path", str(inputs[1]),
            "--output-table", str(folder / "data/table.pq"), "--output-run-json", str(folder / "run.json")]


def validate(folder):
    return cli.main(["biomass", "validate-run", "--run-json", str(folder / "run.json")])


def reader(folder):
    return subprocess.run([sys.executable, "-m", "miaproc.cli", "biomass", "validate-run",
                           "--run-json", str(folder / "run.json")], cwd=folder.parent, timeout=60).returncode


def test_pair_validates_in_another_process_and_mount_location(inputs, tmp_path):
    attempt = tmp_path / "attempt"
    assert cli.main(job(inputs, attempt)) == 0
    view = tmp_path / "reader"
    shutil.copytree(attempt, view)
    assert reader(view) == 0
    outputs = json.loads((view / "run.json").read_bytes())["outputs"]
    table_path = view / outputs["table"]
    assert outputs["table"] == "data/table.pq"
    assert outputs["size_bytes"] == table_path.stat().st_size
    assert outputs["sha256"] == hashlib.sha256(table_path.read_bytes()).hexdigest()
    assert outputs["schema_sha256"] == hashlib.sha256(pq.read_schema(table_path).serialize()).hexdigest()


@pytest.mark.parametrize("section,key,value", [
    ("outputs", "table", "../outside.pq"), ("outputs", "table", "/absolute.pq"),
    ("outputs", "table", "C:\\outside.pq"), ("outputs", "table", "data/../data/table.pq"),
    ("outputs", "sha256", "0" * 64), ("outputs", "size_bytes", 0), ("outputs", "schema_sha256", "0" * 64),
    ("outputs", "run_json", "another.json"), ("row_counts", "output", 200), ("row_counts", "estimated", True),
    ("row_counts", "skipped", 0), ("match_status_counts", "fallback_any_state", 0),
])
def test_mismatched_record_rejected(inputs, tmp_path, section, key, value):
    folder = tmp_path / "attempt"
    assert cli.main(job(inputs, folder)) == 0
    record = folder / "run.json"
    run = json.loads(record.read_bytes())
    run[section][key] = value
    record.write_text(json.dumps(run))
    assert validate(folder) != 0


@pytest.mark.parametrize("changes", [
    {"species": "absent"}, {"species": "equation_used"}, {"dbh_cm": "biomass_estimate"},
    {"tree_height_m": "absent_height"}, {"life_stage": "species"},
    {"species": "dbh_cm", "dbh_cm": "species"},
], ids=["absent-species", "appended-id", "appended-estimate", "absent-height-override",
        "duplicate-predictor", "wrong-types"])
def test_reader_rejects_mismatched_predictors(inputs, tmp_path, changes):
    folder = tmp_path / "attempt"
    assert cli.main(job(inputs, folder)) == cli.SUCCESS_EXIT
    record = folder / "run.json"
    run = json.loads(record.read_bytes())
    run["config"]["columns"].update(changes)
    record.write_text(json.dumps(run))
    assert reader(folder) == cli.VALIDATION_EXIT


@pytest.mark.parametrize("fields,flags", [
    ({"taxon": ["Example tree"], "diameter": [10.], "height": [5.], "stage": ["Adult"]},
     ["--species-col", "taxon", "--dbh-col", "diameter", "--height-col", "height",
      "--life-stage-col", "stage"]),
    ({"species": ["Example tree"], "dbh_cm": [10.]}, []),
], ids=["all-renamed", "optional-defaults-absent"])
def test_reader_accepts_produced_predictor_mappings(inputs, tmp_path, fields, flags):
    tree = tmp_path / "predictors.pq"
    pq.write_table(pa.table(fields), tree)
    folder = tmp_path / "attempt"
    assert cli.main([*job((tree, inputs[1]), folder), *flags]) == cli.SUCCESS_EXIT
    assert reader(folder) == cli.SUCCESS_EXIT


def test_reader_retries_delayed_or_stale_view(inputs, tmp_path):
    folder, view = tmp_path / "producer", tmp_path / "reader"
    assert cli.main(job(inputs, folder)) == 0
    (view / "data").mkdir(parents=True)
    assert reader(view) != 0
    record = (folder / "run.json").read_bytes()
    (view / "run.json").write_bytes(record[:-1])
    assert reader(view) != 0
    (view / "run.json").write_bytes(record)
    assert reader(view) != 0
    table = (folder / "data/table.pq").read_bytes()
    visible = view / "data/table.pq"
    visible.write_bytes(table[:32])
    assert reader(view) != 0
    visible.write_bytes(inputs[0].read_bytes())
    assert reader(view) != 0
    visible.write_bytes(table)
    assert reader(view) == 0


def test_scratch_exhaustion_precedes_publication(inputs, tmp_path, monkeypatch):
    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "scratch is full")

    monkeypatch.setattr(publication.pq, "write_table", full)
    folder = tmp_path / "attempt"
    assert cli.main(job(inputs, folder)) != 0
    assert not folder.exists()
    assert all(path.is_file() for path in inputs)


@pytest.mark.parametrize("artifact,stage,complete", [
    ("data/table.pq", "write", False), ("data/table.pq", "close", False),
    ("run.json", "write", False), ("run.json", "close", True),
])
def test_uncertain_publication_preserves_artifacts_and_retry(inputs, tmp_path, monkeypatch, artifact, stage, complete):
    original = [path.read_bytes() for path in inputs]
    prior = tmp_path / "prior"
    assert cli.main(job(inputs, prior)) == 0
    prior_record = (prior / "run.json").read_bytes()
    prior_table = (prior / "data/table.pq").read_bytes()
    folder = tmp_path / "attempt"
    destination = folder / artifact
    original_open = Path.open

    @contextmanager
    def damaged_stream(path):
        with original_open(path, "xb") as stream:
            if stage == "write":
                def partial(data):
                    stream.write(data[:8])
                    raise OSError("incomplete write")

                from types import SimpleNamespace
                yield SimpleNamespace(write=partial)
            else:
                yield stream
        raise OSError("close acknowledgement lost")

    def inject(path, mode="r", *args, **kwargs):
        if path == destination and mode == "xb":
            return damaged_stream(path)
        return original_open(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", inject)
        assert cli.main(job(inputs, folder)) != 0
    assert destination.exists()
    if artifact == "data/table.pq":
        assert not (folder / "run.json").exists()
    assert (reader(folder) == 0) is complete
    abandoned = destination.read_bytes()
    assert cli.main(job(inputs, folder)) != 0
    retry = tmp_path / "retry"
    assert cli.main(job(inputs, retry)) == 0
    assert validate(retry) == 0
    assert destination.read_bytes() == abandoned
    assert [path.read_bytes() for path in inputs] == original
    assert (prior / "run.json").read_bytes() == prior_record
    assert (prior / "data/table.pq").read_bytes() == prior_table


@pytest.mark.parametrize("flag,source", [
    ("--output-table", 0), ("--output-table", 1), ("--output-run-json", 0), ("--output-run-json", 1),
])
def test_input_aliases_refused(inputs, tmp_path, flag, source):
    alias = tmp_path / "alias.pq"
    alias.hardlink_to(inputs[source])
    original = inputs[source].read_bytes()
    folder = tmp_path / "attempt"
    assert cli.main([*job(inputs, folder), flag, str(alias)]) != 0
    assert inputs[source].read_bytes() == original
    assert not folder.exists()


@pytest.mark.parametrize("name", ["data/table.pq", "run.json"])
def test_directory_listing_prevents_write_after_cached_miss(inputs, tmp_path, monkeypatch, name):
    folder = tmp_path / "attempt"
    prior = folder / name
    prior.parent.mkdir(parents=True)
    prior.write_bytes(b"prior published bytes")
    exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda path: False if path == prior else exists(path))
    # Reaching a create here would entrust existing data to the cached writer.
    monkeypatch.setattr(publication, "_copy_new", lambda *args: pytest.fail("copy after cached miss"))
    assert cli.main(job(inputs, folder)) != 0
    assert prior.read_bytes() == b"prior published bytes"
    other = folder / ("run.json" if name == "data/table.pq" else "data/table.pq")
    assert not other.exists()


def test_reader_checks_opened_file_before_reading(inputs, tmp_path, monkeypatch):
    folder = tmp_path / "attempt"
    assert cli.main(job(inputs, folder)) == 0
    if os.name == "nt":
        # Substitute a distinct handle with identical contents at the open boundary.
        table = folder / "data/table.pq"
        other = tmp_path / "other.pq"
        shutil.copyfile(table, other)
        original_open = Path.open
        monkeypatch.setattr(Path, "open", lambda path, *args, **kwargs:
                            original_open(other if path == table else path, *args, **kwargs))
    else:
        # Directory hops are opened relative to the pinned directory, without following links.
        (folder / "data").rename(tmp_path / "other")
        (folder / "data").symlink_to(tmp_path / "other", target_is_directory=True)
    assert validate(folder) != 0
