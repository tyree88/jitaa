"""Rehearse the installed packages. rust/package.sh runs this outside the checkout with `python -I`."""
import subprocess
import sys
import unittest
from time import monotonic

import _ephemeral_authorization
import _rust_authority
import authorization

STALE = "--stale"


class Host:
    """One generation of a trusted host on the installed Rust engine, with a provider that counts its calls."""

    def __init__(self):
        self.authority = authorization.Authority({("owner", "agent", "item")}, monotonic, engine="rust")
        self.calls = 0

    def approve(self, key):
        return self.authority.approve_read("owner", worker="agent", resource="item", duration=60, request_key=key)

    def read(self, handle, during=lambda: None):
        try:
            with self.authority.reading(lambda: "agent", handle, "item"):
                self.calls += 1
                during()
                return "east"
        except PermissionError:
            return "denied"

    def compiled(self, handle):
        return self.authority._host.state(handle)


class InstalledTests(unittest.TestCase):
    def test_both_packages_come_from_this_environment(self):
        for package in (authorization, _rust_authority, _ephemeral_authorization):
            self.assertTrue(package.__file__.startswith(sys.prefix), package.__file__)

    def test_read_cancel_restart_and_approve_again(self):
        host = Host()
        self.assertIs(type(host.authority._host), _ephemeral_authorization.Host)
        handle = host.approve("first")
        self.assertEqual((host.read(handle), host.calls), ("east", 1))

        def cancel():
            host.authority.close("owner", handle, "cancelled")

        self.assertEqual((host.read(handle, cancel), host.calls), ("denied", 2))  # The provider ran. Nothing left.
        self.assertEqual((host.read(handle), host.calls), ("denied", 2))
        self.assertEqual(host.compiled(handle), "cancelled")

        live = host.approve("second")
        self.assertEqual((host.read(live), host.calls, host.compiled(live)), ("east", 3, "active"))
        # A new process is a new host. It knows neither handle, and approves the same request afresh.
        for stale in (handle, live):
            restarted = subprocess.run([sys.executable, "-I", __file__, STALE], input=stale, text=True,
                                       capture_output=True, timeout=60)
            self.assertEqual((restarted.stdout, restarted.returncode), ("denied 0 unknown_assignment east 1 denied 1", 0))


def restart(stale):
    host = Host()
    print(host.read(stale), host.calls, host.authority.events[-1]["reason"], end=" ")
    print(host.read(host.approve("second")), host.calls, host.read(stale), host.calls, end="")


if __name__ == "__main__":
    restart(sys.stdin.read()) if sys.argv[1:] == [STALE] else unittest.main()
