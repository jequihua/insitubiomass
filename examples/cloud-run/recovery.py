"""Recover a submitted success attempt by its fixed override without submitting work."""

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import time

from controller import JOB_PATH, STDOUT_LOG, collect
from job import ATTEMPTS, JOB, PROJECT, REGION
from preflight import command, read_cloud

EXECUTIONS = "https://run.googleapis.com/v2/" + JOB_PATH + "/executions"
LOG_ENTRIES = "https://logging.googleapis.com/v2/entries:list"
BACKOFF = (0, 1, 2, 4, 8, 16)


def matching_names(response, case, attempt):
    names = []
    for execution in response.get("executions", []):
        for worker in execution.get("template", {}).get("containers", []):
            if worker.get("name") != "worker":
                continue
            env = {x["name"]: x.get("value") for x in worker.get("env", [])}
            if env.get("M002_CASE") == case and env.get("M002_ATTEMPT") == attempt:
                name = execution["name"]
                if not re.fullmatch(re.escape(JOB_PATH + "/executions/" + JOB) + "-[a-z0-9]+", name):
                    raise ValueError("execution name outside the canary")
                names.append(name.rsplit("/", 1)[1])
    return names


def result_entries(read, name, created):
    query = " AND ".join((
        'resource.type="cloud_run_job"', f'resource.labels.project_id="{PROJECT}"',
        f'resource.labels.location="{REGION}"', f'resource.labels.job_name="{JOB}"',
        f'labels."run.googleapis.com/execution_name"="{name}"',
        'labels."run.googleapis.com/task_index"="0"', 'labels."run.googleapis.com/task_attempt"="0"',
        f'logName="{STDOUT_LOG}"', 'jsonPayload.schema="m002.result.v1"', f'timestamp>="{created}"',
    ))
    body = {"resourceNames": ["projects/" + PROJECT], "filter": query, "orderBy": "timestamp desc", "pageSize": 10}
    entries = []
    for _ in range(4):
        page = read(LOG_ENTRIES, body)
        entries.extend(page.get("entries", []))
        if not page.get("nextPageToken"):
            return entries
        body["pageToken"] = page["nextPageToken"]
    return None


def recover(attempt, output, read, *, sleep=time.sleep):
    """Return a receipt for the known attempt, preserving uncertainty at the polling bound."""
    if attempt not in ("dina-01", "infys-02"):
        raise ValueError("unapproved success attempt")
    case = ATTEMPTS[attempt]
    name = None
    observed_names = set()
    reason = "submission not visible"
    for poll, delay in enumerate(BACKOFF, start=1):
        if delay:
            sleep(delay)
        if name is None:
            page = read(EXECUTIONS + "?pageSize=10")
            # This dedicated Job has at most three executions. A partial list cannot prove uniqueness.
            names = matching_names(page, case, attempt)
            # A later listing can omit a match but cannot disambiguate two executions already seen.
            observed_names.update(names)
            if page.get("nextPageToken") or len(names) != 1 or len(observed_names) > 1:
                reason = "execution listing incomplete or attempt identity ambiguous"
                continue
            name, = names
        execution = read(EXECUTIONS + "/" + name, allow_missing=True)
        if not execution or not execution.get("completionTime"):
            reason = "execution not terminal or unavailable"
            continue
        states = [c.get("state") for c in execution.get("conditions", []) if c.get("type") == "Completed"]
        if states == ["CONDITION_FAILED"]:
            return {"outcome": "failed", "attempt": attempt, "execution": name, "polls": poll}
        if states != ["CONDITION_SUCCEEDED"]:
            reason = "terminal success unconfirmed"
            continue
        entries = result_entries(read, name, execution["createTime"])
        if not entries:
            reason = "result missing or log pagination incomplete"
            continue
        hashes = collect(case, attempt, name, execution, entries, output)
        return {"outcome": "success", "attempt": attempt, "execution": name, "polls": poll,
                "result_entries": len(entries), "hashes": hashes}
    return {"outcome": "unknown", "attempt": attempt, "execution": name, "polls": len(BACKOFF), "reason": reason}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", choices=("dina-01", "infys-02"))
    parser.add_argument("output", type=Path, help="fresh local destination for the validated pair")
    args = parser.parse_args()
    gcloud = shutil.which("gcloud.cmd") or shutil.which("gcloud")
    if not gcloud:
        parser.exit(1, "gcloud was not found\n")
    try:
        token = command(gcloud, "auth", "print-access-token")
        result = recover(args.attempt, args.output, read_cloud(token))
    except FileExistsError:
        parser.exit(1, "existing destination refused\n")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        result = {"outcome": "unknown", "attempt": args.attempt, "reason": type(error).__name__}
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["outcome"] == "success" else 1)
