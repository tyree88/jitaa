"""Tests for immutable local-CI snapshot preservation, verification, and controller STOP/manifest gates."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import snapshot


def _make_temp_git_repo(root: Path) -> tuple[Path, str]:
    repo = root / "repo"
    repo.mkdir(mode=0o700)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    src_root = Path(__file__).resolve().parent.parent.parent
    for rel in snapshot.REQUIRED_FILES:
        dst = repo / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((src_root / rel).read_bytes())
    subprocess.run(["git", "-C", str(repo), "add", *snapshot.REQUIRED_FILES], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "--no-gpg-sign", "-q", "-m", "initial snapshot"], check=True)
    sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    return repo, sha


def _unlock_tree(root: Path):
    if not root.exists():
        return
    for dirpath, _, filenames in os.walk(root, topdown=True, followlinks=False):
        os.chmod(dirpath, 0o700)
        for fn in filenames:
            fp = Path(dirpath) / fn
            if not os.path.islink(fp):
                os.chmod(fp, 0o600)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ea-snap-test-")
        self.base = Path(self._tmp.name).resolve()
        self.addCleanup(self._cleanup_tmp)
        self.repo, self.sha = _make_temp_git_repo(self.base)

    def _cleanup_tmp(self):
        for child in self.base.iterdir():
            if child.is_dir() and not child.is_symlink():
                _unlock_tree(child)
        self._tmp.cleanup()

    def test_freeze_and_verify_round_trip_with_repo_crosscheck(self):
        dest = self.base / "trusted-snap"
        manifest = snapshot.freeze_snapshot(repo_dir=self.repo, commit_sha=self.sha, dest_dir=dest)
        self.assertEqual(manifest["commit_sha"], self.sha)
        self.assertEqual(manifest["repo"], "tyree88/jitaa")
        self.assertEqual(manifest["repo_id"], 1499025359)
        verified = snapshot.verify_snapshot(dest, expected_commit=self.sha, repo_dir=self.repo)
        self.assertEqual(verified, manifest)

        # Refuses overwriting existing destination or freezing inside git repo
        with self.assertRaisesRegex(snapshot.SnapshotError, "already exists"):
            snapshot.freeze_snapshot(repo_dir=self.repo, commit_sha=self.sha, dest_dir=dest)
        with self.assertRaisesRegex(snapshot.SnapshotError, "outside any git repository"):
            snapshot.freeze_snapshot(repo_dir=self.repo, commit_sha=self.sha, dest_dir=self.repo / "nested-snap")

    def test_verify_rejects_drift_extra_file_loose_perms_symlink_and_wrong_commit(self):
        dest = self.base / "trusted-neg"
        snapshot.freeze_snapshot(repo_dir=self.repo, commit_sha=self.sha, dest_dir=dest)

        # 1. Wrong expected commit rejected
        with self.assertRaisesRegex(snapshot.SnapshotError, "expected commit"):
            snapshot.verify_snapshot(dest, expected_commit="0" * 40)

        # 2. 1-byte tamper of offline.yml (re-locked to 0400/0500) caught by SHA-256
        wf = dest / ".github/workflows/offline.yml"
        os.chmod(wf.parent, 0o700)
        os.chmod(wf, 0o600)
        orig_wf = wf.read_bytes()
        wf.write_bytes(orig_wf + b"\n# drift\n")
        os.chmod(wf, 0o400)
        os.chmod(wf.parent, 0o500)
        with self.assertRaisesRegex(snapshot.SnapshotError, "SHA-256 mismatch"):
            snapshot.verify_snapshot(dest)
        # Restore wf
        os.chmod(wf.parent, 0o700)
        os.chmod(wf, 0o600)
        wf.write_bytes(orig_wf)
        os.chmod(wf, 0o400)
        os.chmod(wf.parent, 0o500)

        # 3. Loose file permissions rejected
        os.chmod(wf.parent, 0o700)
        os.chmod(wf, 0o600)
        os.chmod(wf.parent, 0o500)
        with self.assertRaisesRegex(snapshot.SnapshotError, "0400"):
            snapshot.verify_snapshot(dest)
        os.chmod(wf.parent, 0o700)
        os.chmod(wf, 0o400)
        os.chmod(wf.parent, 0o500)

        # 4. Extra rogue file rejected
        os.chmod(dest, 0o700)
        rogue = dest / "rogue.txt"
        rogue.write_text("extra\n", encoding="utf-8")
        os.chmod(rogue, 0o400)
        os.chmod(dest, 0o500)
        with self.assertRaisesRegex(snapshot.SnapshotError, "Unexpected extra file"):
            snapshot.verify_snapshot(dest)
        os.chmod(dest, 0o700)
        rogue.unlink()

        # 5. Symlink inside snapshot rejected
        (dest / "evil-link").symlink_to("/etc/hosts")
        os.chmod(dest, 0o500)
        with self.assertRaisesRegex(snapshot.SnapshotError, "Symlink"):
            snapshot.verify_snapshot(dest)
        os.chmod(dest, 0o700)
        (dest / "evil-link").unlink()

        # 6. Unreadable (0000) unexpected directory rejected fail-closed (no os.walk silent skip)
        rogue_dir = dest / "rogue-0000"
        rogue_dir.mkdir(mode=0o700)
        os.chmod(rogue_dir, 0o000)
        os.chmod(dest, 0o500)
        try:
            with self.assertRaisesRegex(snapshot.SnapshotError, "Unexpected directory|Unable to traverse"):
                snapshot.verify_snapshot(dest)
        finally:
            os.chmod(dest, 0o700)
            os.chmod(rogue_dir, 0o700)
            rogue_dir.rmdir()

        # 7. Hardlinked file (st_nlink > 1) rejected
        hl = self.base / "hardlink-extra"
        os.link(wf, hl)
        os.chmod(dest, 0o500)
        try:
            with self.assertRaisesRegex(snapshot.SnapshotError, "single-link"):
                snapshot.verify_snapshot(dest)
        finally:
            hl.unlink()

        # 8. Ancestor symlink rejected
        sym_parent = self.base / "sym-parent"
        sym_parent.symlink_to(dest)
        with self.assertRaisesRegex(snapshot.SnapshotError, "Symlink"):
            snapshot.verify_snapshot(sym_parent)

        self.assertEqual(snapshot.verify_snapshot(dest)["commit_sha"], self.sha)

    def test_controller_runs_snapshot_verify_on_startup_and_halts_on_drift(self):
        dest = self.base / "frozen-run"
        snapshot.freeze_snapshot(repo_dir=self.repo, commit_sha=self.sha, dest_dir=dest)
        state = self.base / "ci-state"
        state.mkdir(mode=0o700)
        # Tamper offline.yml in the frozen snapshot
        wf = dest / ".github/workflows/offline.yml"
        os.chmod(wf.parent, 0o700)
        os.chmod(wf, 0o600)
        wf.write_bytes(wf.read_bytes() + b"\n# tampered\n")
        os.chmod(wf, 0o400)
        os.chmod(wf.parent, 0o500)

        # Auto-verifies even WITHOUT --verify-snapshot when MANIFEST.json is present
        code = "\n".join([
            "import sys",
            "from pathlib import Path",
            "import controller",
            "controller.STATE = Path(sys.argv[1])",
            "controller.trusted_repo = lambda: print('SHOULD_NOT_RUN')",
            "sys.argv = ['controller']",
            "controller.main()",
        ])
        proc = subprocess.run(
            [sys.executable, "-c", code, str(state)],
            cwd=str(dest / "tools/local_ci"),
            env={**os.environ, "HOME": str(state)},
            capture_output=True, text=True, timeout=15,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("SHA-256 mismatch", proc.stderr)
        self.assertNotIn("SHOULD_NOT_RUN", proc.stdout)

        # Passing --verify-snapshot in a mutable checkout without MANIFEST.json fails closed
        no_manifest_code = "\n".join([
            "import sys",
            "from pathlib import Path",
            "import controller",
            "controller.STATE = Path(sys.argv[1])",
            "sys.argv = ['controller', '--verify-snapshot']",
            "controller.main()",
        ])
        proc_missing = subprocess.run(
            [sys.executable, "-c", no_manifest_code, str(state)],
            cwd=str(self.repo / "tools/local_ci"),
            env={**os.environ, "HOME": str(state)},
            capture_output=True, text=True, timeout=15,
        )
        self.assertNotEqual(proc_missing.returncode, 0)
        self.assertIn("MANIFEST.json is missing", proc_missing.stderr)

        # Symlinked STATE directory fails closed
        sym_state = self.base / "sym-state"
        sym_state.symlink_to(state)
        sym_code = "\n".join([
            "import sys",
            "from pathlib import Path",
            "import controller",
            "controller.STATE = Path(sys.argv[1])",
            "sys.argv = ['controller']",
            "controller.main()",
        ])
        proc_sym = subprocess.run(
            [sys.executable, "-c", sym_code, str(sym_state)],
            cwd=str(self.repo / "tools/local_ci"),
            env={**os.environ, "HOME": str(state)},
            capture_output=True, text=True, timeout=15,
        )
        self.assertNotEqual(proc_sym.returncode, 0)
        self.assertIn("must not be a symlink", proc_sym.stderr)

    def test_controller_kill_switch_halts_cleanly_before_work_and_between_jobs(self):
        dest = self.base / "frozen-stop"
        snapshot.freeze_snapshot(repo_dir=self.repo, commit_sha=self.sha, dest_dir=dest)
        state = self.base / "stop-state"
        state.mkdir(mode=0o700)

        # 1. Dangling symlink STOP halts cleanly (exit 0) before trusted_repo / candidates
        (state / "STOP").symlink_to("/nonexistent/halt-target")
        code = "\n".join([
            "import sys",
            "from pathlib import Path",
            "import controller",
            "controller.STATE = Path(sys.argv[1])",
            "controller.trusted_repo = lambda: (_ for _ in ()).throw(AssertionError('should not hit API'))",
            "sys.argv = ['controller', '--watch', '--verify-snapshot']",
            "controller.main()",
        ])
        proc = subprocess.run(
            [sys.executable, "-c", code, str(state)],
            cwd=str(dest / "tools/local_ci"),
            env={**os.environ, "HOME": str(state)},
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Controller halted cleanly by kill switch: STOP", proc.stdout)
        (state / "STOP").unlink()

        # 2. STOP created during job 1 drains cleanly before job 2 (exit 0, job 2 never starts)
        drain_code = "\n".join([
            "import sys",
            "from pathlib import Path",
            "import controller",
            "state = Path(sys.argv[1])",
            "controller.STATE = state",
            "controller.trusted_repo = lambda: None",
            "jobs = [",
            "    ({'id': 701, 'run_attempt': 1, 'head_sha': 'a' * 40}, {'id': 801, 'name': 'acceptance'}),",
            "    ({'id': 702, 'run_attempt': 1, 'head_sha': 'b' * 40}, {'id': 802, 'name': 'acceptance'}),",
            "]",
            "controller.candidates = lambda rid: list(jobs)",
            "started = []",
            "def lc(vm, run, job, log):",
            "    started.append(run['id'])",
            "    (state / 'STOP').write_text('drain\\n', encoding='utf-8')",
            "    return ('success', 55)",
            "controller.lifecycle = lc",
            "controller.cleanup = lambda vm, log: None",
            "sys.argv = ['controller', '--watch', '--verify-snapshot']",
            "controller.main()",
            "print('STARTED', started)",
        ])
        proc2 = subprocess.run(
            [sys.executable, "-c", drain_code, str(state)],
            cwd=str(dest / "tools/local_ci"),
            env={**os.environ, "HOME": str(state)},
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(proc2.returncode, 0, msg=proc2.stderr)
        self.assertIn("STARTED [701]", proc2.stdout)
        self.assertIn("Controller halted cleanly by kill switch: STOP", proc2.stdout)
        rec = json.loads((state / "701-1-801.json").read_text())
        self.assertEqual(rec["state"], "success")
        self.assertFalse((state / "702-1-802.json").exists())


if __name__ == "__main__":
    unittest.main()
