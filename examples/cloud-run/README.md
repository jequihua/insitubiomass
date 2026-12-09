# Run two trees through Cloud Run

This example sends two **synthetic DINA trees** and one equation to a Cloud Run Job. The worker runs the published biomass image, writes its results in memory and returns one structured log entry. The workstation validates the returned bytes and saves `enriched.parquet` and `run.json`. The adult tree should yield **20 kg**. The juvenile should have a null estimate and equation ID.

On 9 December 2026 this image completed the DINA example and a corrected INFYS example (0.125 m³). An intentional INFYS failure returned no pair. The temporary staging Job and its runtime account were deleted afterward. The publication record contains the image reference that was still present after cleanup. [Image identity](publication.json) · [Expected rows and hashes](fixtures.json)

## Before you start

Use **Bash** on a workstation with Python 3.10+, PyArrow, Docker with Linux/amd64 support, `gcloud`, `curl` and `jq`. Start in the public repository root. Installing the package also installs PyArrow. Keep the same shell for the steps below.

Arrange a new staging run with the project operator. The example uses fixed names in `job.py`. The operator must supply the dedicated keyless runtime account named below, reserve the Job name for this run, check the budget and authorize one execution. The worker needs only its memory volume. The operator needs permission to attach the account, create/read/delete the Job, run it with overrides, read operations/executions and read its logs. Both the Cloud Run service agent and the workstation need pull access to the released image. Configure Docker authentication for `us-central1-docker.pkg.dev`.

Only the four bundled synthetic Parquets are admitted. Their bytes travel in execution overrides and successful output bytes enter Cloud Logging. For field data, see [Using mounted files](#using-mounted-files).

```bash
set -euo pipefail
python -m pip install .
cd examples/cloud-run
source ./operator.sh
IMAGE=$(python -c 'from rehearse import image_pin; print(image_pin())')
WORK=$(mktemp -d)
export WORK
printf 'Run files: %s\nImage: %s\n' "$WORK" "$IMAGE"
gcloud auth list --filter=status:ACTIVE --format='value(account)'
gcloud iam service-accounts describe "$ACCOUNT" --project="$PROJECT" --format='value(email,disabled)'
docker pull --platform=linux/amd64 "$IMAGE"
python job.py > "$WORK/job.json"
```

Check the displayed operator and runtime account with the project owner. Inspect `$WORK/job.json` before deployment. It specifies the pinned image, fixed worker, one task, zero retries, a five-minute timeout, two CPUs, 4 GiB memory and 1 GiB scratch. For an offline rehearsal with the pulled image and both datasets, run `python rehearse.py "$WORK/rehearsal"`.

## Create a Job for this run

The [Bash helpers](operator.sh) send authenticated requests and poll one Cloud Run operation at a time. A timeout leaves the operation available for inspection by its recorded name. Keep the shell's execution tracing disabled.

```bash
api --data-binary @"$WORK/job.json" \
  "$API/$PARENT/jobs?jobId=$JOB" | jq -er .name > "$WORK/create.op"
wait_op "$(cat "$WORK/create.op")" > "$WORK/created.json"
jq -e --arg image "$IMAGE" --arg account "$ACCOUNT" \
  '.uid and .etag and .template.template.serviceAccount == $account and
   .template.template.containers[0].image == $image' "$WORK/created.json"
```

Creation uses the create-only endpoint. An occupied name ends the attempt. If acknowledgement is lost, give the project operator the Job name and creation time to reconcile ownership before proceeding. [Create a Job](https://docs.cloud.google.com/run/docs/reference/rest/v2/projects.locations.jobs/create) · [Inspect an operation](https://docs.cloud.google.com/run/docs/reference/rest/v2/projects.locations.operations/get)

## Submit DINA once

The controller checks each input's size and SHA-256 against the packaged fixture. The Job's creation etag binds this submission to the version you inspected. The local marker records that a request may already have reached the service.

```bash
python - <<'PY' > "$WORK/overrides.json"
import json, os
from pathlib import Path
from controller import prepare
from fixtures import input_paths

work = Path(os.environ["WORK"])
body = prepare("dina", "dina-01", *input_paths("dina"), work / "result")
body["etag"] = json.loads((work / "created.json").read_bytes())["etag"]
print(json.dumps(body))
PY
mkdir "$WORK/submission-started"
api --data-binary @"$WORK/overrides.json" "$API/$RESOURCE:run" |
  jq -er .name > "$WORK/run.op"
wait_op "$(cat "$WORK/run.op")" |
  jq -e '{name, completionTime, succeededCount, failedCount}' > "$WORK/execution.json"
cat "$WORK/execution.json"
```

Keep the operation and execution names. If submission or waiting is interrupted, **inspect and recover the original attempt**. Leave the marker in place. Sending the same request again creates another execution. [Run with overrides](https://docs.cloud.google.com/run/docs/reference/rest/v2/projects.locations.jobs/run)

## Recover and read the files

Recovery reads the original execution and its task logs. Run this after the execution is terminal, including when a submission acknowledgement was lost. If your original shell is still open, continue with the recovery command. To **resume in a new Bash shell**, start at the public repository root and restore the existing run directory. This setup makes no cloud calls.

```bash
set -euo pipefail
cd examples/cloud-run
source ./operator.sh
read -r -p 'Existing Run files directory printed at setup: ' WORK
export WORK
test -s "$WORK/created.json"
test -d "$WORK/submission-started"
```

```bash
python recovery.py dina-01 "$WORK/result" | tee "$WORK/recovery.json"
```

On `success`, the collector has checked task identity, both file hashes, the closed pair in a fresh container and the expected Arrow rows. Inspect the result locally.

```bash
python -c 'import os, pyarrow.parquet as pq; from pathlib import Path; print(pq.read_table(Path(os.environ["WORK"]) / "result/enriched.parquet").to_pylist())'
```

| Row | biomass_estimate | equation_used |
| --- | ---: | --- |
| Adult, diameter 10 cm | 20.0 kg | `dina-synthetic-1` |
| Juvenile, diameter 7 cm | null | null |

A `failed` outcome calls for inspecting the original execution. An `unknown` outcome means the collector could not establish a unique successful result within six polls. Preserve the operation, Job and attempt directory and reconcile with the operator. A later **read-only** recovery can use a fresh destination if the earlier destination exists. Keep both local files together.

## Clean up the Job you created

After saving the validated result, compare the Job's UID with the create response and its sole execution with the recovered name. The deletion uses the current etag and stops on a resource conflict. If the checks fail, leave the Job with the project operator.

```bash
cleanup_job "$WORK"
```

Keep the local pair and published image. The platform operator owns the supplied runtime account and its lifecycle. [Delete a Job](https://docs.cloud.google.com/run/docs/reference/rest/v2/projects.locations.jobs/delete)

## Using mounted files

For real input exports, the [mounted Job template](../../06_infra/cloudrun/biomass-job.example.yaml) takes paths to a tree Parquet, an equation Parquet and a fresh output prefix. The [deployment guide](../../06_infra/biomass_handoff.md#cloud-mounts-and-ownership) describes bucket listing, reader/writer permissions, collision handling and validation. The hosted results above used in-memory scratch. A deployment with GCS mounts still needs a mount test and sizing with representative inputs.
