"""Prepare data-only Job overrides and collect the two files from a completed task."""

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from fixtures import MAX_INPUT_BYTES, admitted, validate_pair
from job import ATTEMPTS, JOB, PROJECT, REGION
from rehearse import container, image_pin, mount
from worker import MAX_RESULT


JOB_PATH = f"projects/{PROJECT}/locations/{REGION}/jobs/{JOB}"
STDOUT_LOG = f"projects/{PROJECT}/logs/run.googleapis.com%2Fstdout"
FILENAMES = ("enriched.parquet", "run.json")


def prepare(case, attempt, tree, catalog, output):
    """Build the REST run body without submitting it or exposing payloads in logs."""
    if ATTEMPTS.get(attempt) != case or case not in ("dina", "infys"):
        raise ValueError("unapproved case or attempt")
    if os.path.lexists(output):
        raise FileExistsError("attempt output already exists")
    env = {"M002_CASE": case, "M002_ATTEMPT": attempt}
    for role, filename in (("tree", tree), ("equations", catalog)):
        with Path(filename).open("rb") as stream:
            data = stream.read(MAX_INPUT_BYTES + 1)
        admitted(case, role, data)
        key = "M002_" + role.upper()
        env[key] = base64.b64encode(data).decode("ascii")
        env[key + "_SHA256"] = hashlib.sha256(data).hexdigest()
    return {"overrides": {"containerOverrides": [
        {"name": "worker", "env": [{"name": key, "value": value} for key, value in env.items()]}
    ]}}


def _successful(execution_name, execution):
    if not re.fullmatch(re.escape(JOB) + r"-[a-z0-9-]+", execution_name):
        raise ValueError("invalid canary execution name")
    states = [item.get("state") for item in execution.get("conditions", [])
              if item.get("type") == "Completed"]
    if (execution.get("name") != f"{JOB_PATH}/executions/{execution_name}"
            or execution.get("job") not in (JOB, JOB_PATH)
            or states != ["CONDITION_SUCCEEDED"] or not execution.get("completionTime")
            or execution.get("reconciling") or execution.get("taskCount") != 1
            or execution.get("succeededCount") != 1
            or any(execution.get(key, 0) != 0 for key in
                   ("failedCount", "cancelledCount", "runningCount", "retriedCount"))):
        raise ValueError("execution identity or terminal success check failed")


def _result_files(entries, case, attempt, execution_name):
    identity = {"schema": "m002.result.v1", "job": JOB, "execution": execution_name,
                "task": 0, "task_attempt": 0, "attempt": attempt, "case": case}
    resource_labels = {"location": REGION, "project_id": PROJECT, "job_name": JOB}
    log_labels = {"run.googleapis.com/execution_name": execution_name,
                  "run.googleapis.com/task_index": "0", "run.googleapis.com/task_attempt": "0"}
    accepted = None
    for entry in entries:
        resource = entry.get("resource", {})
        if (entry.get("logName") != STDOUT_LOG or resource.get("type") != "cloud_run_job"
                or any(resource.get("labels", {}).get(k) != v for k, v in resource_labels.items())
                or any(entry.get("labels", {}).get(k) != v for k, v in log_labels.items())):
            raise ValueError("wrong log origin or task identity")
        payload = entry.get("jsonPayload")
        if (not isinstance(payload, dict) or set(payload) != identity.keys() | {"files"}
                or any(payload[k] != v or type(payload[k]) is not type(v) for k, v in identity.items())):
            raise ValueError("wrong result identity or schema")
        if len(json.dumps(payload, separators=(",", ":")).encode("utf-8")) + 1 > MAX_RESULT:
            raise ValueError("result exceeds encoded limit")
        files = payload["files"]
        if not isinstance(files, dict) or set(files) != set(FILENAMES):
            raise ValueError("result must contain exactly the fixed output pair")
        decoded = {}
        for name in FILENAMES:
            item = files[name]
            if (not isinstance(item, dict) or set(item) != {"size_bytes", "sha256", "data"}
                    or not isinstance(item["data"], str) or type(item["size_bytes"]) is not int):
                raise ValueError("invalid result file description")
            try:
                data = base64.b64decode(item["data"], validate=True)
            except (ValueError, binascii.Error):
                raise ValueError("invalid result base64") from None
            if (base64.b64encode(data).decode("ascii") != item["data"] or not data
                    or len(data) != item["size_bytes"]
                    or hashlib.sha256(data).hexdigest() != item["sha256"]):
                raise ValueError("invalid file encoding, length or hash")
            decoded[name] = data
        if accepted is not None and decoded != accepted:
            raise ValueError("conflicting duplicate result")
        accepted = decoded
    if accepted is None:
        raise ValueError("missing result")
    return accepted


def collect(case, attempt, execution_name, execution, entries, output):
    """Collect scoped stdout results from a terminal v2 Execution in a fresh directory."""
    if ATTEMPTS.get(attempt) != case or attempt not in ("dina-01", "infys-02"):
        raise ValueError("unapproved success attempt")
    _successful(execution_name, execution)
    files = _result_files(entries, case, attempt, execution_name)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(output):
        raise FileExistsError("attempt output already exists")
    with TemporaryDirectory(prefix=".m002-", dir=output.parent) as temp:
        stage = Path(temp)
        for name in FILENAMES:
            with (stage / name).open("xb") as stream:
                stream.write(files[name])
        container(image_pin(), mount(stage, "/reader"),
                  ["biomass", "validate-run", "--run-json", "/reader/run.json"])
        validate_pair(case, stage)
        output.mkdir(exist_ok=False)
        # Hard links expose only complete files and refuse any existing destination.
        # A reader sees the completion record only after the closed table is in place.
        for name in FILENAMES:
            os.link(stage / name, output / name)
    return {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
