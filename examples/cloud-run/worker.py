"""Fixed single-task program embedded verbatim in the Job command."""

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


MAX_INPUT = 8 * 1024
MAX_RESULT = 40 * 1024


class Rejected(Exception):
    """Only raise with a fixed, payload-free category suitable for diagnostics."""


def input_bytes(role, spec):
    key = "M002_" + role.upper()
    encoded = os.environ.get(key, "")
    if len(encoded) != 4 * ((spec["size_bytes"] + 2) // 3) or spec["size_bytes"] > MAX_INPUT:
        raise Rejected("input-size")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise Rejected("input-encoding") from None
    expected_hash = spec["sha256"]
    if (len(data) != spec["size_bytes"] or hashlib.sha256(data).hexdigest() != expected_hash
            or os.environ.get(key + "_SHA256") != expected_hash):
        raise Rejected("input-identity")
    return data


def run_worker(contract):
    job = os.environ.get("CLOUD_RUN_JOB", "")
    execution = os.environ.get("CLOUD_RUN_EXECUTION", "")
    attempt = os.environ.get("M002_ATTEMPT", "")
    case = os.environ.get("M002_CASE", "")
    if (job != contract["job"] or not re.fullmatch(re.escape(job) + r"-[a-z0-9]+", execution)
            or os.environ.get("CLOUD_RUN_TASK_INDEX") != "0"
            or os.environ.get("CLOUD_RUN_TASK_ATTEMPT") != "0"
            or contract["attempts"].get(attempt) != case or case not in contract["cases"]):
        raise Rejected("task-identity")
    spec = contract["cases"][case]
    trees = input_bytes("tree", spec["files"]["tree"])
    equations = input_bytes("equations", spec["files"]["equations"])
    if attempt == "infys-failure-01":
        raise Rejected("intentional-infys-fault")

    # Preserve the rehearsed CLI paths with all file bytes under the memory limit.
    for folder in ("trees", "catalog", "output"):
        scratch_dir = Path("/scratch", folder)
        scratch_dir.mkdir()
        Path("/", folder).symlink_to(scratch_dir, target_is_directory=True)
    tree = Path("/trees/observations.parquet")
    catalog = Path("/catalog/equations.parquet")
    tree.write_bytes(trees)
    catalog.write_bytes(equations)
    table = Path("/output/enriched.parquet")
    record = Path("/output/run.json")
    for command in (
        ["enrich-table", "--input-table", tree, "--equations-path", catalog,
         "--output-table", table, "--output-run-json", record, *spec["args"]],
        ["validate-run", "--run-json", record],
    ):
        result = subprocess.run(["miaproc", "biomass", *command],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        if result.returncode:
            raise Rejected(command[0])

    files = {}
    for path in (table, record):
        with path.open("rb") as stream:
            data = stream.read(MAX_RESULT + 1)
        if len(data) > MAX_RESULT:
            raise Rejected("result-size")
        files[path.name] = {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                            "data": base64.b64encode(data).decode("ascii")}
    result = {"schema": "m002.result.v1", "job": job, "execution": execution, "task": 0,
              "task_attempt": 0, "attempt": attempt, "case": case, "files": files}
    line = json.dumps(result, separators=(",", ":"))
    if len(line.encode("utf-8")) + 1 > MAX_RESULT:
        raise Rejected("result-size")
    print(line, flush=True)


if __name__ == "__main__":
    try:
        run_worker(json.loads(sys.argv[1]))
    except Rejected as exc:
        print(json.dumps({"schema": "m002.error.v1", "category": str(exc)}), file=sys.stderr)
        sys.exit(1)
    except Exception:
        print('{"schema":"m002.error.v1","category":"worker-error"}', file=sys.stderr)
        sys.exit(1)
