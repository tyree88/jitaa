"""The tool's write path. It holds the writer credential; workers have no network.

PostgreSQL, not the host, decides whether a write or its cancellation came first. Committing and revoking a write
both insert its request ID into `writes`, in the same transaction as their effect. The primary key lets one of them
win, and makes the other wait until the first has finished. Needs PostgreSQL 17 for transaction_timeout."""

import secrets
import subprocess

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[2] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from jitaa.authorization import IDENTIFIER
from examples.postgres.fixture import docker
from examples.postgres.provider import Unavailable

SCHEMA = """
    ALTER TABLE records ADD status text NOT NULL DEFAULT 'old';
    CREATE TABLE writes (request_id text PRIMARY KEY, outcome text NOT NULL CHECK (outcome IN ('committed', 'revoked')),
                         decided_at timestamptz NOT NULL DEFAULT clock_timestamp());

    -- The one host that may write. Each new host takes the next number, and every earlier one is refused.
    CREATE TABLE host (only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row), number bigint NOT NULL);
    INSERT INTO host (number) VALUES (0);

    CREATE FUNCTION current_host() RETURNS bigint
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS
        $$ SELECT number FROM public.host $$;

    -- Waits for commits already past their host check, so once it returns no earlier host's write can land. Later
    -- commits queue behind the table lock. A takeover that arrives after another host's finds another number and changes
    -- nothing. One left by a host killed at startup, with no other host since, still replaces the live host: its writes
    -- are refused until a host opens the store again.
    CREATE FUNCTION take_over(expected bigint) RETURNS bigint
        LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        LOCK TABLE public.host IN EXCLUSIVE MODE;
        UPDATE public.host SET number = number + 1 WHERE number = expected RETURNING number;
    $$;

    -- The host check and ledger entry come last, so a write stuck on its row holds up neither a new host nor a revoke.
    CREATE FUNCTION commit_write(id text, target text, value text, writer_host bigint) RETURNS text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    BEGIN
        UPDATE public.records SET status = value WHERE resource = target;
        IF NOT FOUND THEN RAISE EXCEPTION 'unknown resource'; END IF;
        PERFORM 1 FROM public.host WHERE number = writer_host FOR SHARE;  -- Held until commit.
        IF NOT FOUND THEN RAISE EXCEPTION 'host replaced'; END IF;
        INSERT INTO public.writes VALUES (id, 'committed');  -- Fails, undoing the update, if already revoked.
        RETURN 'committed';
    END $$;

    CREATE FUNCTION revoke_write(id text) RETURNS text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    BEGIN
        INSERT INTO public.writes VALUES (id, 'revoked') ON CONFLICT DO NOTHING;
        RETURN (SELECT outcome FROM public.writes WHERE request_id = id);
    END $$;

    REVOKE EXECUTE ON FUNCTION current_host, take_over, commit_write, revoke_write FROM PUBLIC;
    CREATE ROLE writer LOGIN PASSWORD '{password}';
    GRANT EXECUTE ON FUNCTION current_host, take_over, commit_write, revoke_write TO writer;
    -- The server ends a stalled write by itself, even if the host is gone. Shorter than the host's COMMIT_WAIT.
    ALTER ROLE writer SET transaction_timeout = '1s';
"""


def install(lab):
    """Set up the database once, as its administrator. Return the password every host opens the store with."""
    password = secrets.token_hex(24)
    lab.admin(SCHEMA.replace("{password}", password))
    return password


class Writes:
    """The store MetadataTool.write expects: prepare, commit, abort and revoke. One per host.

    Opening it takes over from every earlier host, or raises Unavailable. Open it before the new host accepts any
    ending: until then a write of a dead host, which this one has no record of, may still land."""

    def __init__(self, client, password):
        self.client = client  # Any container on the database network with psql
        self.password = password
        self.number = self._call("take_over", self._call("current_host"))
        if not self.number:
            raise Unavailable("Another host took over")

    def _call(self, function, *values):
        # psql parses backslash commands before binding. Only accept canonical identifiers.
        if not all(IDENTIFIER.fullmatch(value) for value in values):
            raise ValueError("Invalid write")
        places = ", ".join(f"${place}" for place in range(1, len(values) + 1))
        bound = " ".join(f"'{value}'" for value in values)
        try:
            return docker("exec", "-i", "-e", "PGUSER=writer", "-e", "PGPASSWORD", "-e", "PGCONNECT_TIMEOUT=3",
                          self.client, "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", "postgres", timeout=5,
                          env={"PGPASSWORD": self.password},
                          stdin=f"SELECT public.{function}({places})\n\\bind {bound}\n\\g\n")
        except (subprocess.SubprocessError, OSError):
            raise Unavailable("Write unavailable") from None

    def prepare(self, resource, value, request_id):
        return request_id, resource, value  # Staged in host memory: nothing reaches the database before commit

    def abort(self, staged):
        pass

    def commit(self, staged):
        try:
            self._call("commit_write", *staged, self.number)
        except Unavailable:
            # A lost reply does not show whether it landed. The ledger does, and refuses it from here on if not.
            if self.revoke(staged[0]) != "committed":
                raise

    def revoke(self, request_id):
        """Refuse this write for good. Return "revoked", or "committed" if it landed first."""
        return self._call("revoke_write", request_id)
