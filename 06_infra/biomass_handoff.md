# Migrating the biomass job to files

Cloud engineers export the tree observations, supply the equation catalog, schedule each job attempt and ingest validated results. The container reads two mounted Parquet files. Give it a new output directory for each task and retry.

| Previous job input or operation | File workflow |
| --- | --- |
| BigQuery input project, dataset, table and optional row limit | Export the selected rows to one tree Parquet. Pass its mounted path with `--input-table`. Apply sampling or filters at export. |
| Packaged equations or a shared SQL-side assumption about the catalog | Mount one compatible allometric Parquet read-only and pass `--equations-path`. Match renamed fields with repeated `--equation-col FIELD=COLUMN`. |
| Output project, dataset and stage table | Set `--output-table` to a fresh enriched Parquet. It retains each source row, its identifier and its original columns. |
| Final table and explicit final merge | After validation, the downstream owner may ingest the Parquet and perform an independently authorized merge. |
| Optional merge key and stage uniqueness checks | Keep any downstream key in the original payload. Enrichment accepts repeated keys and has no primary-key requirement. Apply uniqueness and deduplication rules during downstream ingestion if required. |
| Control dataset, run row and job status | Give `--output-run-json` a fresh name in the attempt directory. Validate the closed record and its table before recording success in the scheduler or audit store. |
| Billing project, storage API and warehouse client credentials | Assign export and ingestion credentials to those separate engineering steps. The compute container needs filesystem access to its mounts and local scratch. |

## Run one attempt

The package and console name remain `miaproc`. Use the default installation. The former `run-bigquery` command, warehouse flags and BigQuery extra have been retired. The file command accepts Parquet for trees, equations and enriched output. Supply both inputs explicitly. DINA remains the default dataset. The default appended fields remain `biomass_estimate` and `equation_used`. See the [tree and catalog contract](../README.md) for units, eligibility and field overrides.

```sh
miaproc biomass enrich-table \
  --input-table /trees/observations.parquet \
  --equations-path /catalog/equations.parquet \
  --output-table /output/attempt-001/enriched.parquet \
  --output-run-json /output/attempt-001/run.json
miaproc biomass validate-run --run-json /output/attempt-001/run.json
```

| Exit code | Operator action |
| --- | --- |
| 0 | Enrichment closed both output files, or validation accepted the pair visible to this reader. Gate ingestion on a successful independent validation. |
| 2 | Correct command syntax, missing flags or an unsupported command or option. |
| 3 | Check input/output paths and file-job arguments, or inspect a rejected completion record. Retry validation if visibility may be delayed. |
| 4 | Inspect the processing or publication error. Preserve all prior paths. An ambiguous close can leave a valid result. |

Schedule retries with a new attempt name and retain earlier evidence. Validate an uncertain attempt before choosing which result to ingest. The engineer owns the scheduler's attempt allocation, read-only input mounts, writable output, reader backoff and downstream idempotency.

## Build and run with bind mounts

From the product root containing the Dockerfile and pyproject.toml, build a Linux image with Docker BuildKit and your approved Python package source.

```sh
docker build --platform=linux/amd64 -t miaproc:biomass .
docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' miaproc:biomass
docker run --rm --network none miaproc:biomass biomass enrich-table --help
```

For an offline build, supply a local Linux/amd64 Python image with pip, setuptools, wheel and the runtime dependencies from `pyproject.toml` already installed. In the following POSIX shell command, set `PYTHON_BASE` to that image's local tag or digest.

```sh
docker build --platform=linux/amd64 --pull=false --network=none --build-arg PYTHON_BASE="${PYTHON_BASE:?set a local dependency image}" \
  --build-arg OFFLINE_BUILD=1 -t miaproc:biomass .
```

In a POSIX shell, start with `trees/observations.parquet` and `catalog/equations.parquet` under the current directory. Each invocation gets a fresh output directory and private writable scratch. The reader can mount the output at a different path.

```sh
attempt=$(mktemp -d "$PWD/attempt-XXXXXXXX")
scratch=$(mktemp -d "$PWD/scratch-XXXXXXXX")
docker run --rm --network none --read-only \
  --mount "type=bind,source=$PWD/trees,target=/trees,readonly" \
  --mount "type=bind,source=$PWD/catalog,target=/catalog,readonly" \
  --mount "type=bind,source=$attempt,target=/output" \
  --mount "type=bind,source=$scratch,target=/scratch" -e TMPDIR=/scratch \
  miaproc:biomass biomass enrich-table --input-table /trees/observations.parquet \
  --equations-path /catalog/equations.parquet --output-table /output/enriched.parquet \
  --output-run-json /output/run.json
docker run --rm --network none --read-only \
  --mount "type=bind,source=$attempt,target=/reader,readonly" \
  miaproc:biomass biomass validate-run --run-json /reader/run.json
```

## Cloud mounts and ownership

Replace the image, service account, bucket and attempt placeholders in the [Cloud Run Job example](cloudrun/biomass-job.example.yaml). Supply an immutable image reference. Set both output arguments to the same new attempt prefix before each execution. The example runs one task with automatic retries disabled. The platform team owns the mount driver, options, image pull access and attached identities. Keep credentials outside the image.

The template mounts three whole buckets. Grant `storage.objects.list` at bucket scope on each bucket an identity mounts. Listing is authorized against the bucket resource. An object-name prefix condition applies to individual object operations and cannot confer this bucket listing permission. Use dedicated buckets when the set of object names visible to a principal must be limited. [Cloud Storage IAM conditions](https://docs.cloud.google.com/storage/docs/access-control/iam#conditions)

| Identity and mount | Bucket-level role for this template | Operations used |
| --- | --- | --- |
| Job service account on the tree and catalog buckets | Storage Object Viewer (`roles/storage.objectViewer`) on each bucket | List objects and get the supplied input bytes through read-only mounts. |
| Job service account on the output bucket | Storage Object User (`roles/storage.objectUser`) on this bucket | List the output directory, inspect existing entries and create the fresh table and completion record. |
| Downstream validator on the output bucket | Storage Object Viewer (`roles/storage.objectViewer`) on this bucket | List and get the published pair through a read-only mount. |

These are Google's predefined roles for read-only and writable Cloud Run mounts. If the platform team substitutes custom roles or conditions, retain the bucket listing grant separately, then exercise the mount driver's required object permissions with each actual identity in the canary. [Cloud Run Job volume roles](https://docs.cloud.google.com/run/docs/configuring/jobs/cloud-storage-volume-mounts#required_roles) · [Cloud Storage FUSE mount permissions](https://docs.cloud.google.com/storage/docs/cloud-storage-fuse/mount-bucket)

Cloud Run's native GCS volumes use Cloud Storage FUSE. Configure fresh directory listings for the writer. Independent readers may see delayed metadata. On an S3-compatible deployment the platform team must separately provide and qualify a supported filesystem mount, its credentials and caching settings. Pass its mounted paths through the same file flags. The example GCS CSI driver handles Google Cloud Storage. [Cloud Run Job volume mounts](https://docs.cloud.google.com/run/docs/configuring/jobs/cloud-storage-volume-mounts)

The example's 4 GiB memory limit and 1 GiB in-memory scratch limit are starting values. Budget for decoded predictors, the catalog, Arrow payload, validation readback, scratch bytes and the mount driver's buffers together. Measure peak usage on the canary, then repeat with representative input sizes. [Cloud Run in-memory volumes](https://docs.cloud.google.com/run/docs/configuring/jobs/in-memory-volume-mounts)

## Engineer-run live mount canary

1. Prepare two synthetic rows for `Rhizophora mangle` at 10 cm DBH with life stages `Adult` and `Juvenile`. Supply the reference unified equation catalog from the separate read-only input. Record both input byte counts and SHA-256 digests, the image digest, driver version, mount options, identity and allocation limits.
2. Run the job at a previously unused attempt prefix. The expected row counts are two input, two output, one estimated and one skipped. In the first row expect 35.365401250885185 kg within relative tolerance 1e-10 and equation ID `dina_002`. Both appended fields in the second row must be null.
3. Use a fresh container or job with a separately opened read-only output mount to run `biomass validate-run`. Require exit 0 before ingestion. Compare the record's input digests to the originals, and read the output Parquet to confirm its schema, row order and values. Record time to visibility, cache settings, peak memory and scratch use.
4. On a disposable canary prefix, try reusing the completed output names from a second writer. Require a nonzero exit and unchanged table and record digests. Repeat the computation under fresh names and independently validate the new pair. Preserve both attempts. A writer that can replace an existing object, or a reader that cannot validate within the deployment's visibility window, fails the canary.
