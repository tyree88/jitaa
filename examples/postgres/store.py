"""The tool's write path. It holds the writer credential; workers have no network."""

import re
import secrets
import subprocess

from examples.postgres.fixture import docker
from examples.postgres.provider import Unavailable


class Writes:
    """The store MetadataTool.write expects, over one PostgreSQL column.

    shortcut: commit trusts the host's last check, so a cancellation during it cannot stop the write (PFL-127);
    check the assignment inside this transaction to close that."""

    def __init__(self, lab):
        self.client = lab.reader  # Any container on the database network with psql
        self.password = secrets.token_hex(24)
        lab.admin(f"""
            ALTER TABLE records ADD status text NOT NULL DEFAULT 'old';
            CREATE ROLE writer LOGIN PASSWORD '{self.password}';
            GRANT SELECT (resource), UPDATE (status) ON records TO writer;
        """)

    def prepare(self, resource, value, request_id):
        # psql parses backslash commands before binding. Only accept canonical identifiers.
        if not all(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", text) for text in (resource, value)):
            raise ValueError("Invalid write")
        return resource, value  # Staged in host memory, so nothing reaches the database before commit

    def abort(self, staged):
        pass

    def commit(self, staged):
        resource, value = staged
        try:
            changed = docker(
                "exec", "-i", "-e", "PGUSER=writer", "-e", "PGPASSWORD", self.client,
                "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", "postgres", env={"PGPASSWORD": self.password},
                stdin=f"UPDATE public.records SET status = $1 WHERE resource = $2 RETURNING resource\n"
                      f"\\bind '{value}' '{resource}'\n\\g\n")
        except subprocess.SubprocessError:
            raise Unavailable("Write unavailable") from None
        if changed != resource:
            raise Unavailable("Write unavailable")
