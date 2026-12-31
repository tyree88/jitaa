"""The tool gets the reader container ID. Operator credentials stay in the fixture."""

import subprocess

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[2] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from jitaa.authorization import IDENTIFIER
from examples.postgres.fixture import LOOKUP_ALIAS, sql


class Unavailable(Exception):
    pass


class Postgres:
    def __init__(self, reader):
        self.reader = reader
        self.requests = []

    def __call__(self, resource, request_id):
        # psql parses backslash commands before binding. Only accept canonical identifiers.
        if not IDENTIFIER.fullmatch(resource):
            raise ValueError("Invalid resource")
        self.requests.append(request_id)
        try:
            region = sql(self.reader, f"""SELECT region FROM public.regions AS {LOOKUP_ALIAS} WHERE resource = $1
                \\bind '{resource}'
                \\g
            """)
        except subprocess.SubprocessError:
            raise Unavailable("Lookup unavailable") from None
        if not region:
            raise Unavailable("Lookup unavailable")
        return {"region": region}
