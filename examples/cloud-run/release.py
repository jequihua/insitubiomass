"""Verify the three independent publication observations before using the release."""

import re


PACKAGE = "us-central1-docker.pkg.dev/manglaria-staging/cloud-run-source-deploy/insitubiomass"
SOURCE = "1bad3a4f6c095c79ce9b2741b119f44a0e0809e4"


def verified_image(tag: str, pushed_digest: str, registry_pin: str, pulled_refs: list[str]) -> str:
    if tag != f"{PACKAGE}:{SOURCE}":
        raise ValueError("unexpected source tag or package")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", pushed_digest):
        raise ValueError("invalid push manifest digest")
    pin = f"{PACKAGE}@{pushed_digest}"
    if registry_pin != pin or pin not in pulled_refs:
        raise ValueError("registry or local image differs from pushed manifest")
    return pin
