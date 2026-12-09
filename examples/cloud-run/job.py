"""Render the dedicated Cloud Run v2 Job create body without deploying it."""

import json
from pathlib import Path

from fixtures import CASES, case_args
from rehearse import image_pin


PROJECT = "manglaria-staging"
REGION = "us-central1"
JOB = "insitubiomass-m002-canary"
CREATE_URL = f"https://run.googleapis.com/v2/projects/{PROJECT}/locations/{REGION}/jobs?jobId={JOB}"
ACCOUNT = f"insitubiomass-m002@{PROJECT}.iam.gserviceaccount.com"
ATTEMPTS = {"dina-01": "dina", "infys-failure-01": "infys", "infys-02": "infys"}


def definition():
    # Fixed deployment arguments contain the reviewed source and allowlist only.
    # Each execution supplies the admitted file bytes as data in its environment.
    contract = {
        "job": JOB, "attempts": ATTEMPTS,
        "cases": {case: {"files": spec["files"], "args": case_args(case)} for case, spec in CASES.items()},
    }
    worker = Path(__file__).with_name("worker.py").read_text(encoding="utf-8")
    task = {
        "executionEnvironment": "EXECUTION_ENVIRONMENT_GEN2",
        "serviceAccount": ACCOUNT,
        "maxRetries": 0,
        "timeout": "300s",
        "volumes": [{"name": "scratch", "emptyDir": {"medium": "MEMORY", "sizeLimit": "1Gi"}}],
        "containers": [{
            "name": "worker", "image": image_pin(), "command": ["python"],
            "args": ["-c", worker, json.dumps(contract, separators=(",", ":"))],
            "env": [{"name": "TMPDIR", "value": "/scratch"}],
            "resources": {"limits": {"cpu": "2", "memory": "4Gi"}},
            "volumeMounts": [{"name": "scratch", "mountPath": "/scratch"}],
        }],
    }
    return {
        "template": {"taskCount": 1, "parallelism": 1, "template": task},
    }


if __name__ == "__main__":
    print(json.dumps(definition(), indent=2))
