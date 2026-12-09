# In Situ Biomass

Give `miaproc` a table of measured trees and a catalog of allometric equations. It returns the same trees in the same order, with two extra columns: the estimate and the ID of the equation used. Trees that cannot be estimated stay in the table. A companion `run.json` lets the next person verify exactly which output they received.

| What would you like to do? | Start here |
| --- | --- |
| Calculate a result you can check by hand | [Try it with two trees](#try-it-with-two-trees) using Python and the command line. |
| Run the published image on Google Cloud | [Cloud Run walkthrough](examples/cloud-run/README.md) with the staged image, a synthetic dataset and local result retrieval. |
| Run in a local container | [Docker bind-mount example](06_infra/biomass_handoff.md#build-and-run-with-bind-mounts) for your tree and equation files. |
| Bring your own field data | Check the [tree columns](#tree-file-contract) and [equation catalog](#external-allometric-equations), then choose the equation family below. |

### What the estimates mean

| Equation family | Measurements | Result |
| --- | --- | --- |
| DINA (default) | Species, diameter at breast height in cm and adult life stage | Direct biomass in kg for the reference equations |
| INFYS (`--dataset infys`) | Species, diameter in cm and tree height in m | Stem volume in m³ for the reference volume equations |

## Try it with two trees

From the directory containing `pyproject.toml`, install the package in a Python 3.10+ environment.

```sh
python -m pip install .
```

In an empty working directory, run this Python snippet to create two small inputs. The example uses a made-up species and formula so you can check the calculation by hand. For field studies, supply a catalog appropriate to the species, region and response you are estimating.

```python
import pyarrow as pa
import pyarrow.parquet as pq

trees = pa.table({
    "species": ["Example tree", "Example tree"],
    "dbh_cm": [10.0, 7.0],
    "life_stage": ["Adult", "Juvenile"],
})
catalog = pa.table({
    "scientific_name_apg_raw": ["Example tree"],
    "source_record_id": ["demo-1"],
    "source_dataset": ["dina"],
    "response_units": ["kg"],
    "equation_numpy_wd_fixed": ["2 * diam"],
})
pq.write_table(trees, "trees.parquet")
pq.write_table(catalog, "equations.parquet")
```

Run these commands from that working directory. Choose a fresh output directory for each attempt.

```sh
miaproc biomass enrich-table --input-table trees.parquet --equations-path equations.parquet --output-table attempt-001/enriched.parquet --output-run-json attempt-001/run.json
miaproc biomass validate-run --run-json attempt-001/run.json
```

The adult row gets `biomass_estimate = 20.0` and `equation_used = "demo-1"`. The juvenile row keeps its original values and gets nulls in both appended columns. The run record reports one estimate and one skip. A successful `validate-run` confirms that the record matches the table visible to that reader.

## Use your own field names

For a tree file with a species column named `taxon` and an equation file with the ID in `equation_id`, add `--species-col taxon --equation-col source_record_id=equation_id` to the enrichment command. The same mapping works in Python with a pandas DataFrame.

```python
import pandas as pd
from miaproc.biomass import BiomassColumns, enrich_table, load_equations

trees = pd.read_parquet("trees.parquet")
catalog = load_equations("equations.parquet", field_map={"source_record_id": "equation_id"})
result = enrich_table(trees, columns=BiomassColumns(species="taxon"), equations=catalog)
```

## Run with Docker

```sh
docker build --platform=linux/amd64 -t miaproc:biomass .
docker run --rm --network none miaproc:biomass biomass enrich-table --help
```

Mount the two inputs read-only and give each attempt its own output paths and writable scratch. The deployment guide covers bind mounts, retries and reader validation. For the bucket-free run that was exercised in staging, follow the Cloud Run walkthrough. [Deployment guide](06_infra/biomass_handoff.md) · [Cloud Run walkthrough](examples/cloud-run/README.md)

## External allometric equations

Supply a local or mounted Parquet file with `--equations-path` on `biomass enrich-table`. For Python, pass `load_equations(path)` to the estimator's `equations` argument. Existing DataFrame callers can continue passing their own equations directly.

Map canonical field names to the actual catalog columns with `load_equations(path, field_map={"source_record_id": "id_ecuacion"})`. On `biomass enrich-table`, use `--equation-col source_record_id=id_ecuacion` and repeat the flag for additional fields. Tree-column overrides such as `--species-col` apply independently. Supply a distinct physical column for each field. Omitted mappings use the canonical names.

| Purpose | Canonical catalog fields |
| --- | --- |
| Identity and matching | `scientific_name_apg_raw`, `source_record_id`, `source_dataset`, `state`, `assignment_level`, `equation_code` |
| Evaluation and units | `equation_numpy`, `equation_numpy_wd_fixed`, `response_variable`, `response_units` |
| Bounds | `dbh_min_cm`, `dbh_max_cm`, `height_min_m`, `height_max_m` |
| Provenance | `source_reference` |

The file must supply the species field, record ID and at least one expression column. Use text for matching labels, record IDs, formulas, units and references. Range bounds are numeric, and assignment levels take whole numbers. Direct biomass uses the wood-density-fixed expression. Volume uses the general expression and requires tree height. Optional fields retain their existing defaults when omitted.

## Tree file contract

Give `enrich-table` individual `.parquet` or `.pq` files on a local disk or mounted volume. Use fresh, distinct paths for the output table and run JSON. The job preserves original Arrow fields, values, nulls and row order, including repeated identifiers. A primary key is optional.

| Tree field | Type and use |
| --- | --- |
| `species` | Required text column for species matching. |
| `dbh_cm` | Required numeric column, diameter in centimetres. A null diameter skips the row. |
| `life_stage` | Optional text column. DINA direct biomass requires an adult value, ignoring case and surrounding whitespace. |
| `tree_height_m` | Optional numeric column, height in metres. INFYS volume requires a populated height. |

Use the tree-column flags to select different names. Each override must identify its column. DINA evaluates `equation_numpy_wd_fixed` and returns kilograms. INFYS evaluates `equation_numpy` and returns cubic metres for the reference volume equations. Use `--dataset infys`, `--state` and `--response-variable` to select the volume family, location and response.

The two appended fields are a nullable float64 estimate and a nullable string equation ID. A skipped row has null in both fields. Empty tables retain the same output types. The run JSON records the path, byte count and SHA-256 digest of each input, the applied filters and field names, timestamps, row counts and match-status counts. A malformed input, missing required field, output-name collision or unusable selected formula fails the job before publication.

## Publishing and reading an attempt

Assign an exclusive directory or unique filenames to each invocation, including simultaneous tasks and retries. Place the Parquet beside the run JSON or in a subdirectory beneath it. Mount both inputs read-only. Point the process temporary directory (`TMPDIR` on Linux or `TEMP` on Windows) at local writable scratch. Reserve scratch space for one complete compressed Parquet and its run record. Size memory for the input bytes, decoded Arrow and pandas data, the enriched table, staged readback and the mount driver's caches and write buffers. Measure peak usage with representative input sizes on the deployment driver.

The job stages and validates the pair in private scratch, copies the table sequentially to a fresh name, closes it and then copies the run JSON. Readers use the closed record as the completion signal.

```sh
miaproc biomass validate-run --run-json /output/attempt-001/run.json
```

Exit zero means this reader saw a complete pair. The validator resolves the table relative to the record, checks its size, SHA-256 and schema digest, and compares row counts and estimate/ID nulls. Input identities are available for audit without access to the original mounts.

On missing, delayed or stale data, repeat validation from a fresh reader with bounded backoff appropriate to the mount's cache settings. A write or close error can leave a partial table, a partial record, or a complete pair whose close acknowledgement was lost. Keep the prior paths for inspection. Use fresh names for any new computation. Exclusive names are the orchestrator's responsibility across writers on object storage.

The writer also lists each destination's parent before starting either copy. This catches a Mountpoint for S3 cached negative name lookup when the prior key is visible in the fresh directory listing. Configure writer mounts for fresh directory listings and grant list access to the attempt prefix. The deployment canary must demonstrate that an already published key is refused on the actual writer mount, including across clients. Keep the attempt directory and its files at their original names while reading. The validator uses confined directory-relative opens on POSIX and checks the opened file handle's final path on Windows.

## Tests and license

From the public checkout, install the development dependencies and local build tools, then run the test suite. The tests generate their own inputs.

```sh
python -m pip install -e ".[dev]" "setuptools>=68" wheel
python -m pytest
```

The software is distributed under the [MIT License](LICENSE).
