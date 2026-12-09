"""Run the two public cases offline on the published image in a fresh directory."""

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import subprocess

from fixtures import admitted, case_args, input_paths, validate_pair
from release import verified_image


def image_pin():
    receipt = json.loads(Path(__file__).with_name("publication.json").read_bytes())
    return verified_image(receipt["tag"], receipt["pushed_digest"], receipt["registry_pin"],
                          receipt["pulled_refs"])


def mount(source, target, *, readonly=True):
    fields = ["type=bind", f"source={source.resolve()}", f"target={target}"]
    if readonly:
        fields.append("readonly")
    encoded = io.StringIO(newline="")
    csv.writer(encoded).writerow(fields)
    return ["--mount", encoded.getvalue().removesuffix("\r\n")]


def container(pin, options, args, *, check=True):
    return subprocess.run(
        ["docker", "run", "--rm", "--pull=never", "--platform=linux/amd64", "--network=none",
         "--read-only", "--cpus=2", "--memory=4g", "--memory-swap=4g",
         "--tmpfs=/scratch:rw,size=1g", "-e", "TMPDIR=/scratch", *options, pin, *args],
        capture_output=True, text=True, timeout=300, check=check,
    )


def output_hashes(directory):
    return {name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
            for name in ("enriched.parquet", "run.json")}


def rehearse(case, output):
    pin = image_pin()
    tree, equations = input_paths(case)
    for role, path in (("tree", tree), ("equations", equations)):
        admitted(case, role, path.read_bytes())
    output.mkdir(parents=True, exist_ok=False)
    writer = [*mount(tree, "/trees/observations.parquet"),
              *mount(equations, "/catalog/equations.parquet"), *mount(output, "/output", readonly=False)]
    args = ["biomass", "enrich-table", "--input-table", "/trees/observations.parquet",
            "--equations-path", "/catalog/equations.parquet", "--output-table", "/output/enriched.parquet",
            "--output-run-json", "/output/run.json", *case_args(case)]
    container(pin, writer, args)
    container(pin, mount(output, "/reader"), ["biomass", "validate-run", "--run-json", "/reader/run.json"])
    validate_pair(case, output)
    before = output_hashes(output)
    second = container(pin, writer, args, check=False)
    after = output_hashes(output)
    diagnostic = second.stdout + second.stderr
    if (second.returncode != 3 or "Output path already exists" not in diagnostic
            or before != after):
        raise RuntimeError(f"{case}: second writer failed to preserve the attempt")
    return {"case": case, "image": pin, "writer_exit": 0, "validator_exit": 0,
            "second_writer_exit": second.returncode, "before": before, "after": after,
            "second_writer_message": diagnostic.strip().splitlines()[-1]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new directory for both retained pairs")
    root = parser.parse_args().directory
    root.mkdir(parents=True, exist_ok=False)
    for case_name in ("dina", "infys"):
        print(json.dumps(rehearse(case_name, root / case_name)), flush=True)
