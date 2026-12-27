"""Freeze and independently verify immutable local-CI workflow/controller snapshots.

Prevents accidental execution from mutable working trees or drifted workflow
copies by archiving an exact 40-char git commit into a read-only (`0500`/`0400`)
directory with a SHA-256 `MANIFEST.json`.

Security boundary note: on a single OS user, `0500`/`0400` permissions prevent
accidental modification and mixed checkouts, NOT tampering by an adversarial
process running as the same OS user.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile

REPO = "tyree88/ephemeral-agents"
REPO_ID = 1499025359
HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
MANIFEST_NAME = "MANIFEST.json"
REQUIRED_FILES = (
    ".github/workflows/offline.yml",
    ".github/workflows/dev-integration.yml",
    ".github/check-suite.sh",
    "tools/local_ci/controller.py",
    "tools/local_ci/guest-job.sh",
    "tools/local_ci/lima.yaml",
    "tools/local_ci/prejob.sh",
    "tools/local_ci/provision.sh",
    "tools/local_ci/snapshot.py",
)
EXPECTED_DIRS = {
    ".",
    ".github",
    ".github/workflows",
    "tools",
    "tools/local_ci",
}


class SnapshotError(RuntimeError):
    """Fail-closed snapshot freeze or verification error."""


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _check_no_ancestor_symlinks(path):
    p = Path(path)
    if not p.is_absolute() or ".." in p.parts:
        raise SnapshotError("Path must be a canonical absolute path without '..'")
    for ancestor in (p, *p.parents):
        if ancestor.is_symlink():
            raise SnapshotError(f"Symlink path component refused: {ancestor}")
    return p


def _check_not_inside_git_repo(path):
    p = Path(path)
    for ancestor in (p, *p.parents):
        dotgit = ancestor / ".git"
        if dotgit.exists() or dotgit.is_symlink():
            raise SnapshotError("Frozen snapshot destination must be outside any git repository")


def _git_archive_files(repo_dir, commit_sha):
    if not isinstance(commit_sha, str) or not HEX40.fullmatch(commit_sha):
        raise SnapshotError("Commit SHA must be a 40-char lowercase hex digest")
    repo = Path(repo_dir)
    try:
        resolved = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "--verify", f"{commit_sha}^{{commit}}"],
            stderr=subprocess.DEVNULL, timeout=30,
        ).decode("ascii").strip()
    except (subprocess.SubprocessError, OSError, UnicodeDecodeError):
        raise SnapshotError("Commit SHA not found in repository") from None
    if resolved != commit_sha:
        raise SnapshotError("Resolved commit SHA did not match exact requested commit")
    try:
        tar_bytes = subprocess.check_output(
            ["git", "-C", str(repo), "archive", "--format=tar", commit_sha, "--", *REQUIRED_FILES],
            stderr=subprocess.DEVNULL, timeout=30,
        )
    except (subprocess.SubprocessError, OSError):
        raise SnapshotError("Failed to archive required local CI files from git commit") from None

    extracted = {}
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tf:
        for member in tf.getmembers():
            if member.isdir():
                continue
            if not member.isreg():
                raise SnapshotError(f"Refused non-regular archive entry: {member.name}")
            name = member.name.removeprefix("./")
            if name not in REQUIRED_FILES or name in extracted:
                raise SnapshotError(f"Unexpected or duplicate archive entry: {member.name}")
            stream = tf.extractfile(member)
            if stream is None:
                raise SnapshotError(f"Unable to read archive entry: {member.name}")
            with stream:
                extracted[name] = stream.read()
    missing = sorted(set(REQUIRED_FILES) - set(extracted))
    if missing:
        raise SnapshotError(f"Commit {commit_sha} missing required snapshot files: {missing}")
    return extracted


def _read_regular_0400_bytes(path):
    flags = (
        os.O_RDONLY | os.O_NOFOLLOW
        | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError:
        raise SnapshotError(f"Unable to open snapshot file safely: {path}") from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o400):
            raise SnapshotError(f"Snapshot file must be a single-link 0400 regular file owned by this user: {path}")
        fh = os.fdopen(fd, "rb")
        fd = None
        try:
            with fh:
                return fh.read()
        except OSError:
            raise SnapshotError(f"Unable to read snapshot file: {path}") from None
    finally:
        if fd is not None:
            os.close(fd)


def freeze_snapshot(*, repo_dir, commit_sha, dest_dir):
    """Archive exact REQUIRED_FILES at commit_sha into an immutable 0500/0400 snapshot."""
    dest = _check_no_ancestor_symlinks(dest_dir)
    _check_not_inside_git_repo(dest)
    if dest.exists() or dest.is_symlink():
        raise SnapshotError("Snapshot destination already exists")
    files = _git_archive_files(repo_dir, commit_sha)
    manifest = {
        "commit_sha": commit_sha,
        "repo": REPO,
        "repo_id": REPO_ID,
        "files": {name: _sha256_bytes(files[name]) for name in sorted(REQUIRED_FILES)},
    }
    old_umask = os.umask(0o077)
    try:
        dest.mkdir(parents=True, mode=0o700)
        try:
            for rel, content in files.items():
                out_path = dest / rel
                out_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                out_path.write_bytes(content)
                os.chmod(out_path, 0o400)
            manifest_path = dest / MANIFEST_NAME
            manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            os.chmod(manifest_path, 0o400)
            # Lock directories bottom-up so child files remain chmoddable first.
            dirs = sorted(
                (dest / d for d in EXPECTED_DIRS),
                key=lambda p: len(p.parts), reverse=True,
            )
            for d in dirs:
                os.chmod(d, 0o500)
        except BaseException:
            # Leave no half-frozen directory behind on error.
            for root, dnames, fnames in os.walk(dest, topdown=True, followlinks=False):
                os.chmod(root, 0o700)
                for fn in fnames:
                    fp = Path(root) / fn
                    if not os.path.islink(fp):
                        os.chmod(fp, 0o600)
            for root, dnames, fnames in os.walk(dest, topdown=False, followlinks=False):
                for fn in fnames:
                    (Path(root) / fn).unlink()
                Path(root).rmdir()
            raise
    finally:
        os.umask(old_umask)
    return manifest


def verify_snapshot(snapshot_dir, *, expected_commit=None, repo_dir=None):
    """Independently verify snapshot structure, permissions, zero symlinks, and SHA-256 digests."""
    root = _check_no_ancestor_symlinks(snapshot_dir)
    if expected_commit is not None and (not isinstance(expected_commit, str) or not HEX40.fullmatch(expected_commit)):
        raise SnapshotError("expected_commit must be a 40-char lowercase hex digest")

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        root_fd = os.open(root, flags)
    except OSError:
        raise SnapshotError("Unable to open snapshot root directory safely") from None
    try:
        rinfo = os.fstat(root_fd)
        if (not stat.S_ISDIR(rinfo.st_mode)
                or rinfo.st_uid != os.getuid()
                or stat.S_IMODE(rinfo.st_mode) != 0o500):
            raise SnapshotError("Snapshot root must be a 0500 directory owned by this user")
    finally:
        os.close(root_fd)

    raw_manifest = _read_regular_0400_bytes(root / MANIFEST_NAME)
    try:
        manifest = json.loads(raw_manifest.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SnapshotError("Corrupted MANIFEST.json in snapshot") from None

    if (not isinstance(manifest, dict)
            or set(manifest.keys()) != {"commit_sha", "repo", "repo_id", "files"}
            or manifest["repo"] != REPO
            or type(manifest["repo_id"]) is not int
            or manifest["repo_id"] != REPO_ID
            or not isinstance(manifest["commit_sha"], str)
            or not HEX40.fullmatch(manifest["commit_sha"])
            or not isinstance(manifest["files"], dict)
            or set(manifest["files"].keys()) != set(REQUIRED_FILES)
            or not all(isinstance(v, str) and HEX64.fullmatch(v) for v in manifest["files"].values())):
        raise SnapshotError("Invalid MANIFEST.json schema or file set")

    if expected_commit is not None and manifest["commit_sha"] != expected_commit:
        raise SnapshotError("Snapshot commit_sha does not match expected commit")

    def _raise_walk_error(err):
        raise SnapshotError(f"Unable to traverse snapshot directory safely: {err.filename}") from None

    seen_dirs = set()
    seen_files = set()
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, onerror=_raise_walk_error, followlinks=False):
        cur = Path(dirpath)
        rel_dir = "." if cur == root else cur.relative_to(root).as_posix()
        dstat = os.lstat(cur)
        if (stat.S_ISLNK(dstat.st_mode) or not stat.S_ISDIR(dstat.st_mode)
                or dstat.st_uid != os.getuid() or stat.S_IMODE(dstat.st_mode) != 0o500):
            raise SnapshotError(f"Unsafe snapshot directory or permissions: {rel_dir}")
        if rel_dir not in EXPECTED_DIRS:
            raise SnapshotError(f"Unexpected directory in snapshot: {rel_dir}")
        seen_dirs.add(rel_dir)

        for dname in dirnames:
            child = cur / dname
            rel_child = child.relative_to(root).as_posix()
            if os.path.islink(child):
                raise SnapshotError(f"Symlink refused inside snapshot: {rel_child}")
            if rel_child not in EXPECTED_DIRS:
                raise SnapshotError(f"Unexpected directory in snapshot: {rel_child}")
        for fname in filenames:
            fpath = cur / fname
            rel_file = fpath.relative_to(root).as_posix()
            if os.path.islink(fpath):
                raise SnapshotError(f"Symlink refused inside snapshot: {rel_file}")
            if rel_file == MANIFEST_NAME:
                seen_files.add(rel_file)
                continue
            if rel_file not in REQUIRED_FILES:
                raise SnapshotError(f"Unexpected extra file in snapshot: {rel_file}")
            data = _read_regular_0400_bytes(fpath)
            if _sha256_bytes(data) != manifest["files"][rel_file]:
                raise SnapshotError(f"SHA-256 mismatch for snapshot file: {rel_file}")
            seen_files.add(rel_file)

    if seen_dirs != EXPECTED_DIRS:
        raise SnapshotError(f"Snapshot directory set mismatch: missing {sorted(EXPECTED_DIRS - seen_dirs)}")
    expected_all = set(REQUIRED_FILES) | {MANIFEST_NAME}
    if seen_files != expected_all:
        raise SnapshotError(f"Snapshot file set mismatch: missing {sorted(expected_all - seen_files)}")

    if repo_dir is not None:
        archived = _git_archive_files(repo_dir, manifest["commit_sha"])
        for rel in REQUIRED_FILES:
            if _sha256_bytes(archived[rel]) != manifest["files"][rel]:
                raise SnapshotError(f"Snapshot digest differs from git commit for {rel}")

    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_freeze = sub.add_parser("freeze", help="Freeze exact git commit into immutable 0500/0400 snapshot")
    p_freeze.add_argument("--repo", type=Path, required=True)
    p_freeze.add_argument("--commit", required=True)
    p_freeze.add_argument("--dest", type=Path, required=True)

    p_verify = sub.add_parser("verify", help="Verify an existing frozen snapshot")
    p_verify.add_argument("snapshot_dir", type=Path)
    p_verify.add_argument("--expected-commit", default=None)
    p_verify.add_argument("--repo", type=Path, default=None)

    args = parser.parse_args(argv)
    if args.cmd == "freeze":
        out = freeze_snapshot(repo_dir=args.repo, commit_sha=args.commit, dest_dir=args.dest)
    else:
        out = verify_snapshot(args.snapshot_dir, expected_commit=args.expected_commit, repo_dir=args.repo)
    print(json.dumps(out, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (SnapshotError, OSError, ValueError) as exc:
        print(f"Snapshot check failed: {exc}", file=sys.stderr)
        sys.exit(1)
