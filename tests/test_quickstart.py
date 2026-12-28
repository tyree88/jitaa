"""Exercise the same worker boundary a developer copies from the quickstart."""
import unittest
from unittest.mock import Mock, patch

import sys as _sys
from pathlib import Path as _Path
_src = str(_Path(__file__).resolve().parents[1] / "src")
if _src not in _sys.path:
    _sys.path.append(_src)
from authorization import Authority
from quickstart import protect


class QuickstartTests(unittest.TestCase):
    def test_guarded_read_and_uniform_failure(self):
        channel = object()
        provider = Mock(side_effect=[RuntimeError("private payload"), {}, {"region": {"private": 1}},
                                     {"region": "east", "private": 1}])
        verify = {channel: "a"}.get
        approve, read, cancel = protect(verify, provider)
        handle = approve("a", "key")
        with patch.object(Authority, "reading", autospec=True, side_effect=Authority.reading) as guard:
            for _ in range(3):
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    read(channel, handle, "alpha")
            self.assertEqual(read(channel, handle, "alpha"), {"region": "east"})
            cancel(handle)
            for caller, target in ((channel, "alpha"), (object(), "alpha"), (channel, "beta")):
                with self.assertRaisesRegex(PermissionError, "^Access denied$"):
                    read(caller, handle, target)
            self.assertEqual(guard.call_count, 7)
            self.assertEqual(provider.call_count, 4)
