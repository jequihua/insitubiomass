"""Cloud Run example helpers used by the workstation's result collector."""

import json
import subprocess
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def command(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=60).stdout.strip()


def read_cloud(token):
    def read(url, body=None, *, allow_missing=False):
        request = Request(url, data=None if body is None else json.dumps(body).encode(),
                          headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=30) as response:
                return json.load(response)
        except HTTPError as error:
            if allow_missing and error.code == 404:
                return None
            raise ValueError(f"{request.get_method()} {url}: HTTP {error.code}") from None
    return read
