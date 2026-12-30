"""Rehearse the switch between two installed builds of the Rust host, with a stop of the process between them (#142).

This process keeps the provider, the store and the clock, and counts at them. Each host is a process of its own on the
pair of wheels that pip installed for it, with real client processes. The case is the one of cutover_rehearsal.py. Here
its start installs a build and starts a host process, and its close stops that process. rust/package.sh runs this:

    EA_PREVIOUS=DIRECTORY_OF_WHEELS EA_CANDIDATE=ANOTHER python -B -m unittest discover -s tests -p installed_switch.py -v

See dev-docs/rust-m10-cutover.md for the procedure."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from multiprocessing import current_process
from multiprocessing.managers import BaseManager
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import _ephemeral_authorization
import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
import _rust_authority
import authorization
from cutover_rehearsal import Side, Switch
from scenario import Scenario


class Outside(BaseManager):
    """The provider, the store and the clock, as the host processes reach them."""


class Console(BaseManager):
    """The operator's calls on one host process."""


def serve(manager, name, served):
    manager.register(name, lambda: served)
    server = manager().get_server()
    Thread(target=server.serve_forever, daemon=True).start()
    return server.address


def host():
    """One host process. It runs until its input closes."""
    given = json.loads(sys.stdin.readline())
    current_process().authkey = bytes.fromhex(given["key"])
    Outside.register("lab")
    outside = Outside(given["lab"])
    outside.connect()
    lab = outside.lab()
    lab.workers = Scenario.workers
    side = Side("rust", lab, set(map(tuple, given["permissions"])))
    address = serve(Console, "console", SimpleNamespace(
        approve=side.authority.approve, retire=side.authority.retire, unsettled=side.authority.unsettled,
        log=lambda: list(side.authority.events), close=side.host.close,
        invoke=lambda worker, message, method: side.clients[worker].invoke(side.tool, message, method)))
    parts = authorization, _rust_authority, _ephemeral_authorization
    print(json.dumps({"console": address, "builds": [part.BUILD for part in parts],
                      "installed": all(part.__file__.startswith(sys.prefix) for part in parts)}), flush=True)
    sys.stdin.read()


class Process:
    """A running host process, with the parts of a `Side` that the rehearsal uses."""

    def __init__(self, engine, python, lab, permissions):
        root = Path(__file__).resolve().parent.parent  # The host code of `Side`. It holds no engine in rust/package.sh.
        self.engine = engine
        self.process = subprocess.Popen([python, "-B", __file__], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        text=True, env={**os.environ, "PYTHONPATH": f"{root / 'src'}:{root}"})
        self.host = SimpleNamespace(close=self.stop)
        json.dump({"key": current_process().authkey.hex(), "lab": lab, "permissions": sorted(permissions)},
                  self.process.stdin)
        print(file=self.process.stdin, flush=True)
        self.told = json.loads(self.process.stdout.readline() or "null")
        if self.told is None:
            raise RuntimeError(f"The host process did not start: {self.process.wait(30)}")
        Console.register("console")
        console = Console(self.told["console"])
        console.connect()
        self.authority, self.tool = console.console(), None
        self.clients = {alias: SimpleNamespace(invoke=lambda tool, message, method="invoke", alias=alias:
                                               self.authority.invoke(alias, message, method))
                        for alias in Scenario.workers}

    def keep(self):
        """Copy the log out of the process, which loses it when it stops."""
        self.authority.events = self.authority.log()

    def stop(self):
        """Close the client registry, keep the log and stop the process."""
        if self.process.poll() is None:
            self.authority.close()
            self.keep()
            self.process.stdin.close()
            self.process.wait(30)
        self.process.stdout.close()


class InstalledSwitch(Switch):
    old_environment = None  # Whether the build that takes over is installed over the one that stopped.

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        super().setUp()

    def start(self, build):
        """Install the wheels of this build, then start its host. No other host process may still run."""
        self.assertEqual([side.process.poll() for side in self.sides], [0] * len(self.sides))
        wheels = [next(Path(os.environ["EA_" + build.upper()]).glob(name + "-*.whl"))
                  for name in ("ephemeral_agents", "ephemeral_authorization_python")]
        environment = self.folder / ("environment" if self.old_environment else build)
        if not environment.exists():
            subprocess.run([sys.executable, "-m", "venv", environment], check=True)
        python = environment / "bin/python"
        subprocess.run([python, "-m", "pip", "install", "-q", "--no-index", "--force-reinstall", *wheels], check=True)
        if not self.sides:
            self.outside = serve(Outside, "lab", self.lab)
        side = Process(build, python, self.outside, self.permissions)
        self.addCleanup(side.host.close)
        self.sides.append(side)
        stamp = re.search(r'^BUILD = "(.+)"$', zipfile.ZipFile(wheels[0]).read("authorization.py").decode(), re.M)[1]
        self.assertEqual((side.told["builds"], side.told["installed"]), ([stamp] * 3, True))
        self.assertEqual(len({side.told["builds"][0] for side in self.sides}), len(self.sides))  # Two builds.
        return side

    def cutover(self):
        old = self.live
        try:
            return super().cutover()
        except authorization.Unconfirmed:  # The procedure stops here. The old host still runs and admits nothing.
            self.assertIsNone(old.process.poll())
            with self.assertRaisesRegex(PermissionError, "^Approval denied$"):
                self.approve(old, self.a, "during-the-switch")
            raise

    def correlated(self, old, new):
        new.keep()
        return super().correlated(old, new)

    def record(self, observed):
        super().record({"builds": [side.told["builds"][0] for side in self.sides], **observed})


class PreviousToCandidate(InstalledSwitch, unittest.TestCase):
    old, new = "previous", "candidate"


class CandidateToPrevious(InstalledSwitch, unittest.TestCase):
    old, new, old_environment = "candidate", "previous", True


if __name__ == "__main__":
    host()
