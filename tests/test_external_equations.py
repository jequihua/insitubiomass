"""Exercise catalog replacement, invalid inputs and distribution contents."""
from pathlib import Path
import subprocess
import sys
import tarfile

import pandas as pd
import pytest

from miaproc import cli
from miaproc.biomass import enrich_table, estimate_tree, load_equations


@pytest.fixture
def catalog():
    return pd.DataFrame({
        "scientific_name_apg_raw": ["Example tree"], "source_record_id": ["eq-1"],
        "equation_numpy_wd_fixed": ["2 * diam"], "response_units": ["kg"],
    })


def job(tmp_path):
    pd.DataFrame({"species": ["Example tree"], "dbh_cm": [10.], "life_stage": ["Adult"]}).to_parquet(
        tmp_path / "trees.parquet", index=False)
    return ["biomass", "enrich-table", "--input-table", str(tmp_path / "trees.parquet"),
            "--equations-path", str(tmp_path / "catalog.parquet"),
            "--output-table", str(tmp_path / "result.parquet"),
            "--output-run-json", str(tmp_path / "run.json")]


def test_catalog_controls_result(tmp_path, catalog):
    for i, multiplier in enumerate((2, 3)):
        attempt = tmp_path / str(i)
        attempt.mkdir()
        catalog["source_record_id"] = f"eq-{i}"
        catalog["equation_numpy_wd_fixed"] = f"{multiplier} * diam"
        catalog.to_parquet(attempt / "catalog.parquet", index=False)
        assert cli.main(job(attempt)) == 0
        result = pd.read_parquet(attempt / "result.parquet")
        assert result.biomass_estimate.tolist() == [multiplier * 10.]
        assert result.equation_used.tolist() == [f"eq-{i}"]


@pytest.mark.parametrize("mapping,reason", [
    ({"unknown": "name"}, "Unknown equation field"),
    ({"source_record_id": "missing"}, "Missing mapped"),
    ({"scientific_name_apg_raw": "source_record_id"}, "distinct column"),
    ({"source_record_id": "alternate"}, "Ambiguous equation columns"),
])
def test_bad_mapping(tmp_path, catalog, mapping, reason):
    catalog["alternate"] = "unused"
    path = tmp_path / "eq.parquet"
    catalog.to_parquet(path, index=False)
    with pytest.raises(ValueError, match=reason):
        load_equations(path, field_map=mapping)


@pytest.mark.parametrize("fault", ["absent", "corrupt", "missing-id", "missing-species",
                                   "missing-expression", "invalid-expression", "text-constant",
                                   "duplicate-flag"])
def test_failed_job_has_no_outputs(tmp_path, catalog, fault):
    argv = job(tmp_path)
    path = tmp_path / "catalog.parquet"
    if fault == "corrupt":
        path.write_bytes(b"invalid fixture")
    elif fault != "absent":
        missing = {"missing-id": "source_record_id", "missing-species": "scientific_name_apg_raw",
                   "missing-expression": "equation_numpy_wd_fixed"}
        if fault in missing:
            catalog = catalog.drop(columns=missing[fault])
        if fault in ("invalid-expression", "text-constant"):
            catalog["equation_numpy_wd_fixed"] = "unknown" if fault == "invalid-expression" else "'42'"
        if fault == "duplicate-flag":
            argv += ["--equation-col", "state=x", "--equation-col", "state=y"]
        catalog.to_parquet(path, index=False)
    assert cli.main(argv) != 0
    assert not (tmp_path / "run.json").exists()
    assert not (tmp_path / "result.parquet").exists()


def test_required_cli_catalog(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["biomass", "enrich-table"])
    assert exc.value.code == 2
    assert "--equations-path" in capsys.readouterr().err


def test_required_library_catalog():
    with pytest.raises(TypeError):
        load_equations()


def test_dataframe_estimate_without_record_id(catalog):
    estimate = estimate_tree(dict(species="Example tree", dbh_cm=10, life_stage="Adult"),
                             equations=catalog.drop(columns="source_record_id"))
    assert estimate["estimate_response_variable"] == 20
    assert estimate["source_record_id"] is None


@pytest.mark.parametrize("formula", [None, " ", "unknown", "np.sqrt", "np.log()"])
def test_selected_volume_formula_checked_before_height_skip(tmp_path, catalog, formula):
    argv = job(tmp_path)
    catalog = catalog.drop(columns="equation_numpy_wd_fixed")
    catalog["source_dataset"] = "infys"
    catalog["equation_numpy"] = formula
    catalog.to_parquet(tmp_path / "catalog.parquet", index=False)
    assert cli.main([*argv, "--dataset", "infys"]) != 0
    assert not (tmp_path / "result.parquet").exists()
    assert not (tmp_path / "run.json").exists()


def test_dataframe_warn_retains_out_of_range_nan(catalog):
    catalog["dbh_min_cm"] = 10
    catalog["equation_numpy_wd_fixed"] = "np.sqrt(diam - 10)"
    trees = pd.DataFrame({"species": ["Example tree"] * 2, "dbh_cm": [9, 14],
                          "life_stage": ["Adult"] * 2})
    with pytest.warns(RuntimeWarning, match="sqrt"):
        skipped = estimate_tree(trees.iloc[0], equations=catalog)
    assert skipped["range_status"] == "out_of_range"
    assert pd.isna(skipped["estimate_response_variable"])
    with pytest.warns(RuntimeWarning, match="sqrt"):
        result = enrich_table(trees, equations=catalog)
    assert pd.isna(result.biomass_estimate.iloc[0])
    assert result.equation_used.tolist() == [None, "eq-1"]
    assert result.biomass_estimate.iloc[1] == 2


@pytest.mark.parametrize("formula", ["1e309", "-1e309", "1e309 - 1e309"])
def test_nonfinite_external_result_stops_file_job(tmp_path, catalog, formula, capsys):
    argv = job(tmp_path)
    catalog["dbh_min_cm"] = 11
    catalog["equation_numpy_wd_fixed"] = formula
    catalog.to_parquet(tmp_path / "catalog.parquet", index=False)
    assert cli.main(argv) == cli.RUNTIME_EXIT
    assert "Nonfinite result from equation 'eq-1'" in capsys.readouterr().err
    assert not (tmp_path / "result.parquet").exists()
    assert not (tmp_path / "run.json").exists()


@pytest.mark.parametrize("policy,diam", [("warn", 9), ("ignore", 9), ("clip", 9), ("error", 10)])
def test_nonfinite_external_result_after_range_policy(tmp_path, catalog, policy, diam):
    catalog["dbh_min_cm"] = 10
    catalog["equation_numpy_wd_fixed"] = "1e309"
    path = tmp_path / "catalog.parquet"
    catalog.to_parquet(path, index=False)
    with pytest.raises(ValueError, match="Nonfinite result from equation 'eq-1'"):
        estimate_tree({"species": "Example tree", "dbh_cm": diam, "life_stage": "Adult"},
                      equations=load_equations(path), range_policy=policy)


def test_finite_external_extrapolation_and_eligibility_skips(tmp_path, catalog):
    argv = job(tmp_path)
    catalog["dbh_min_cm"] = 11
    catalog.to_parquet(tmp_path / "catalog.parquet", index=False)
    pd.DataFrame({"species": ["Example tree"] * 3 + ["Unknown"],
                  "dbh_cm": [10., 10., None, 10.],
                  "life_stage": ["Adult", "Juvenile", "Adult", "Adult"]}).to_parquet(
        tmp_path / "trees.parquet", index=False)
    assert cli.main(argv) == cli.SUCCESS_EXIT
    result = pd.read_parquet(tmp_path / "result.parquet")
    assert result.loc[0, "biomass_estimate"] == 20
    assert result.loc[0, "equation_used"] == "eq-1"
    assert len(result) == 4
    assert result.loc[1:, ["biomass_estimate", "equation_used"]].isna().all().all()


@pytest.mark.parametrize("field,value", [
    ("source_record_id", None), ("source_record_id", " "),
    ("scientific_name_apg_raw", None), ("scientific_name_apg_raw", " "),
    ("equation_numpy_wd_fixed", None), ("equation_numpy_wd_fixed", " "),
])
def test_external_required_values(tmp_path, catalog, field, value):
    argv = job(tmp_path)
    catalog["source_dataset"] = "dina"
    catalog["equation_numpy"] = "wd * diam"
    catalog[field] = value
    path = tmp_path / "catalog.parquet"
    catalog.to_parquet(path, index=False)
    with pytest.raises(ValueError, match=field):
        load_equations(path)
    assert cli.main(argv) != 0
    assert not (tmp_path / "result.parquet").exists()
    assert not (tmp_path / "run.json").exists()


def test_no_catalog_in_distributions(build_source, unpacked_wheel, tmp_path):
    subprocess.run([sys.executable, "-c",
                    "from setuptools.build_meta import build_sdist; import sys; build_sdist(sys.argv[1])",
                    str(tmp_path)], cwd=build_source, check=True, timeout=90)
    sdist, = tmp_path.glob("*.tar.gz")
    with tarfile.open(sdist) as archive:
        assert not any(name.lower().endswith((".pq", ".parquet")) for name in archive.getnames())
    assert not any(path.suffix.lower() in (".pq", ".parquet") for path in unpacked_wheel.rglob("*"))
