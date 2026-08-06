#
# SPDX-FileCopyrightText: Dumpyara Project
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""
Step 5.

This step publishes the dump to a GitHub organization.
"""

from base64 import b64decode
from json import dumps, loads
from os import environ, walk
from pathlib import Path
from shutil import which
from stat import S_IRUSR, S_IWUSR, S_IXUSR
from sebaubuntu_libs.liblogging import LOGI, LOGW
from subprocess import CalledProcessError, DEVNULL, PIPE, run
from time import sleep
from typing import List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from dumpyara.utils.files import get_recursive_files_list
from dumpyara.utils.props import MAX_TOPICS, DeviceInfo

GITHUB_API = "https://api.github.com"

DEFAULT_ORG = "Firmware-Dumper"

# GitHub rejects any single blob above 100 MiB on a normal push, so anything
# larger is stored in Git LFS instead.
MAX_FILE_SIZE = 97 * 1024 * 1024

GIT_LFS_EXECUTABLE = "git-lfs"

# Proprietary blobs that must not be republished.
EXCLUDED_PATTERNS = ("*sensetime*", "*.lic")

# The dump is committed in stages so that a large dump is pushed incrementally
# rather than as a single oversized push. Order matters: each stage adds the
# given paths on top of what previous stages already committed.
COMMIT_STAGES = (
    ("extras", ()),
    ("vendor", ("vendor/",)),
    ("system app", ("system/system/app/", "system/app/")),
    ("system priv-app", ("system/system/priv-app/", "system/priv-app/")),
    ("system", ("system/",)),
    ("product app", ("product/app/",)),
    ("product priv-app", ("product/priv-app/",)),
    ("product", ("product/",)),
)

_API_TIMEOUT = 30

# Git defaults to a 1 MiB post buffer, which sends a pack with chunked transfer
# encoding. GitHub answers a dump-sized chunked upload with a 408, so the buffer
# is raised to send the pack in one request, and the low speed settings let a
# slow but progressing upload continue instead of being cut off.
PUSH_CONFIG = {
    "http.postBuffer": str(512 * 1024 * 1024),
    "http.lowSpeedLimit": "1000",
    "http.lowSpeedTime": "600",
}

PUSH_ATTEMPTS = 3
PUSH_RETRY_DELAY = 5


class PushError(Exception):
    """Raised when the dump cannot be published."""


def _git(arguments: Sequence[str], path: Path, check: bool = True) -> str:
    """Run a git command inside the dump and return its stdout."""
    result = run(
        ["git", "-C", str(path), *arguments],
        check=check,
        stdout=PIPE,
        stderr=PIPE,
        text=True,
    )

    return result.stdout.strip()


def get_github_token(path: Path) -> Optional[str]:
    """Resolve a GitHub token without requiring one to be configured here.

    The git credential helper is consulted last so that an explicitly exported
    token always wins over the ambient one.
    """
    for variable in ("GITHUB_TOKEN", "GH_TOKEN"):
        token = environ.get(variable)
        if token:
            LOGI(f"Using the token from ${variable}")
            return token

    token_file = path / ".githubtoken"
    if token_file.is_file():
        LOGI("Using the token from .githubtoken")
        return token_file.read_text(encoding="UTF-8").strip() or None

    try:
        result = run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            stdout=PIPE,
            stderr=DEVNULL,
            text=True,
            check=True,
        )
    except (CalledProcessError, OSError):
        return None

    for line in result.stdout.splitlines():
        key, _, value = line.partition("=")
        if key == "password" and value:
            LOGI("Using the token from the git credential helper")
            return value

    return None


def _api_request(
    url: str,
    token: str,
    method: str = "GET",
    payload: Optional[dict] = None,
    accept: str = "application/vnd.github+json",
) -> Optional[dict]:
    """Perform a GitHub API request, returning None on a 4xx response."""
    data = dumps(payload).encode("UTF-8") if payload is not None else None

    request = Request(url, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", accept)
    request.add_header("X-GitHub-Api-Version", "2022-11-28")

    if data is not None:
        request.add_header("Content-Type", "application/json")

    try:
        with urlopen(request, timeout=_API_TIMEOUT) as response:
            body = response.read()
    except HTTPError as error:
        LOGW(f"{method} {urlparse(url).path} returned {error.code}")
        return None
    except (URLError, OSError) as error:
        raise PushError(f"GitHub API request failed: {error}") from error

    return loads(body) if body else {}


def branch_exists(org: str, repo: str, branch: str, token: str) -> bool:
    """Return whether ``branch`` already exists in the remote repository."""
    url = f"{GITHUB_API}/repos/{org}/{repo}/branches/{branch}"

    return _api_request(url, token) is not None


def create_repository(org: str, repo: str, info: DeviceInfo, token: str) -> bool:
    """Create the device repository, or update it if it already exists."""
    payload = {
        "name": repo,
        "description": info.github_description,
        "private": False,
        "has_issues": False,
        "has_projects": False,
        "has_wiki": False,
    }

    if _api_request(f"{GITHUB_API}/orgs/{org}/repos", token, "POST", payload) is not None:
        LOGI(f"Created {org}/{repo}")
        return True

    # A repository already exists for this device, which is the expected case
    # for every dump after the first. Refresh its description instead.
    LOGI(f"{org}/{repo} already exists, updating its description")

    updated = _api_request(
        f"{GITHUB_API}/repos/{org}/{repo}",
        token,
        "PATCH",
        {"description": info.github_description},
    )

    return updated is not None


def set_topics(org: str, repo: str, topics: List[str], token: str):
    """Merge ``topics`` into the repository's existing ones.

    A repository accumulates every build dumped for the device, so topics from
    earlier pushes, such as the Android release or a custom ROM name, must
    survive later ones.
    """
    if not topics:
        return

    url = f"{GITHUB_API}/repos/{org}/{repo}/topics"

    existing = _api_request(url, token) or {}
    merged = list(dict.fromkeys([*existing.get("names", []), *topics]))[:MAX_TOPICS]

    if merged == existing.get("names"):
        return

    if _api_request(url, token, "PUT", {"names": merged}) is None:
        LOGW("Failed to set the repository topics")
        return

    LOGI(f"Topics: {', '.join(merged)}")


def _release_key(release: str) -> Tuple[int, int, int, int]:
    """Return a comparable key for an Android release such as ``6.0``."""
    parts = [int(part) if part.isdigit() else 0 for part in release.split(".")]
    parts = (parts + [0, 0, 0, 0])[:4]

    return (parts[0], parts[1], parts[2], parts[3])


def _build_key(release: str, security_patch: str, incremental: str):
    """Order builds of one device, newest last."""
    return (_release_key(release), security_patch, incremental)


def _remote_build_key(org: str, repo: str, branch: str, token: str):
    """Return the build key recorded in a branch's README.md, if it has one."""
    url = f"{GITHUB_API}/repos/{org}/{repo}/contents/README.md?ref={quote(branch)}"

    response = _api_request(url, token)
    if not response or "content" not in response:
        return None

    text = b64decode(response["content"]).decode("UTF-8", errors="ignore")

    fields = {}
    for line in text.splitlines():
        if not line.startswith("- "):
            continue

        key, separator, value = line[2:].partition(":")
        if separator:
            fields[key.strip()] = value.strip()

    if "release" not in fields:
        return None

    return _build_key(
        fields.get("release", ""),
        fields.get("security_patch", ""),
        fields.get("incremental", ""),
    )


def update_default_branch(org: str, repo: str, branch: str, info: DeviceInfo, token: str):
    """Point the repository at its newest build.

    A repository accumulates every build dumped for the device, and GitHub keeps
    whichever branch was pushed first as the default. Whoever opens the
    repository should land on the newest firmware, not the oldest.
    """
    repository = _api_request(f"{GITHUB_API}/repos/{org}/{repo}", token) or {}
    default = repository.get("default_branch")

    if not default or default == branch:
        return

    current = _remote_build_key(org, repo, default, token)
    ours = _build_key(info.release, info.security_patch, info.incremental)

    if current is not None and ours < current:
        LOGI(f"Keeping {default} as the default branch, it is newer")
        return

    if (
        _api_request(f"{GITHUB_API}/repos/{org}/{repo}", token, "PATCH", {"default_branch": branch})
        is None
    ):
        LOGW(f"Failed to make {branch} the default branch")
        return

    LOGI(f"Default branch is now {branch}")


def already_dumped(org: str, repo: str, branch: str, token: str) -> bool:
    """Return whether this exact build has already been published.

    A branch carrying all_files.txt is a completed dump; a branch without it is
    the result of an interrupted push and may be overwritten.
    """
    if not branch_exists(org, repo, branch, token):
        return False

    url = f"{GITHUB_API}/repos/{org}/{repo}/contents/all_files.txt?ref={quote(branch)}"

    return _api_request(url, token) is not None


def find_oversized_files(output_path: Path) -> List[str]:
    """Return the dump files GitHub would reject on a normal push.

    Sizes are read with lstat so that the dangling symlinks Android ramdisks are
    full of, such as ``charger -> /sbin/healthd``, are measured as the links
    they are instead of being followed to a target that does not exist here.
    """
    return sorted(
        str(path)
        for path in (
            file.relative_to(output_path) for file in get_recursive_files_list(output_path)
        )
        if path.parts[0] != ".git" and (output_path / path).lstat().st_size > MAX_FILE_SIZE
    )


def enable_lfs(output_path: Path, oversized: List[str]) -> bool:
    """Store the oversized files in Git LFS so the dump stays complete.

    Only the specific files that exceed the limit are tracked, rather than a
    pattern such as ``*.apk``, so that the many small files sharing their
    extension continue to be stored normally.
    """
    if not oversized or not which(GIT_LFS_EXECUTABLE):
        return False

    _git(["lfs", "install", "--local"], output_path)

    # Patterns are quoted so that a path containing spaces stays a single one.
    attributes = "\n".join(f'"{path}" filter=lfs diff=lfs merge=lfs -text' for path in oversized)
    (output_path / ".gitattributes").write_text(attributes + "\n", encoding="UTF-8")

    LOGI(f"Tracking {len(oversized)} file(s) above {MAX_FILE_SIZE // (1024 * 1024)} MiB in LFS")

    return True


def write_gitignore(output_path: Path, excluded: Sequence[str] = ()):
    """Exclude blobs that must not be shared, and anything that cannot be stored."""
    lines = list(EXCLUDED_PATTERNS) + list(excluded)

    (output_path / ".gitignore").write_text("\n".join(lines) + "\n", encoding="UTF-8")

    if excluded:
        LOGW(f"Excluding {len(excluded)} file(s) above {MAX_FILE_SIZE // (1024 * 1024)} MiB")


def ensure_readable(output_path: Path) -> int:
    """Give the owner read access to everything in the dump.

    An extracted Android filesystem keeps the modes it had on the device, and
    files such as ``system/etc/fs_config_dirs`` ship unreadable, which makes git
    refuse to index them and abort the whole commit. Git only records the
    executable bit, so widening owner permissions does not change what is
    published.
    """
    widened = 0

    for directory, subdirectories, files in walk(output_path):
        root = Path(directory)

        # The repository's own object store is git's to manage.
        if root == output_path and ".git" in subdirectories:
            subdirectories.remove(".git")

        # Directories are widened before descending so that walk can enter them.
        for name in subdirectories:
            widened += _widen(root / name, S_IRUSR | S_IWUSR | S_IXUSR)

        for name in files:
            widened += _widen(root / name, S_IRUSR | S_IWUSR)

    if widened:
        LOGI(f"Made {widened} unreadable path(s) readable so they can be committed")

    return widened


def _widen(path: Path, wanted: int) -> int:
    """Add the wanted permission bits to a path, leaving the rest untouched."""
    try:
        if path.is_symlink():
            return 0

        mode = path.stat().st_mode
        if mode & wanted == wanted:
            return 0

        path.chmod(mode | wanted)
    except OSError:
        return 0

    return 1


def _has_staged_changes(path: Path) -> bool:
    return bool(_git(["diff", "--cached", "--name-only"], path))


def push_branch(path: Path, branch: str):
    """Push the branch, retrying because large uploads time out readily.

    A dump is far larger than a normal push, and GitHub answers an upload that
    takes too long with a 408. Each attempt resumes from what the remote
    already has, so a retry transfers only what is still missing.
    """
    for attempt in range(1, PUSH_ATTEMPTS + 1):
        try:
            _git(["push", "origin", branch], path)
            return
        except CalledProcessError as error:
            reason = (error.stderr or "").strip().splitlines()[-1:] or ["unknown error"]

            if attempt == PUSH_ATTEMPTS:
                raise PushError(f"Failed to push {branch}: {reason[0]}") from error

            LOGW(f"Push attempt {attempt}/{PUSH_ATTEMPTS} failed: {reason[0]}")
            sleep(PUSH_RETRY_DELAY * attempt)


def _commit_and_push(path: Path, message: str, branch: str, push: bool) -> bool:
    """Commit whatever is staged and push it. Returns whether a commit was made."""
    if not _has_staged_changes(path):
        return False

    _git(["commit", "-m", message], path)

    if push:
        LOGI(f"Pushing: {message}")
        push_branch(path, branch)

    return True


def push_dump(
    output_path: Path,
    info: DeviceInfo,
    org: str = DEFAULT_ORG,
    token: Optional[str] = None,
    dry_run: bool = False,
    repo: Optional[str] = None,
) -> str:
    """Publish the dump and return the URL of the resulting branch.

    ``repo`` overrides the derived repository name, which is needed when
    firmware does not declare a brand and successive builds of one device would
    otherwise be filed apart.
    """
    repo = repo or info.repo_name
    branch = info.branch_name

    token = token or get_github_token(output_path)
    if not token and not dry_run:
        raise PushError(
            "No GitHub token found. Export GITHUB_TOKEN, write .githubtoken, "
            "or configure a git credential helper for github.com."
        )

    # A dump that already carries commits is an interrupted push being resumed,
    # not a duplicate: all_files.txt lands in the first commit, so the remote
    # branch looks complete long before the dump actually is.
    resuming = (output_path / ".git").is_dir() and _git(
        ["rev-parse", "--verify", "--quiet", "HEAD"], output_path, check=False
    )

    if resuming:
        LOGI(f"Resuming an interrupted push of {branch}")
    elif token and already_dumped(org, repo, branch, token):
        raise PushError(f"{org}/{repo} already carries branch {branch}")

    LOGI(f"Publishing to {org}/{repo} on branch {branch}")

    ensure_readable(output_path)

    if not (output_path / ".git").is_dir():
        _git(["init", "-q"], output_path)

    # Files above GitHub's blob limit go to LFS, and are only dropped from the
    # dump when LFS is unavailable.
    oversized = find_oversized_files(output_path)
    write_gitignore(output_path, () if enable_lfs(output_path, oversized) else oversized)

    for key, value in PUSH_CONFIG.items():
        _git(["config", key, value], output_path)

    # The committer identity is intentionally left to the user's git config.
    _git(["checkout", "-q", "-B", branch], output_path)

    remote = f"https://github.com/{org}/{repo}.git"
    if _git(["remote"], output_path):
        _git(["remote", "set-url", "origin", remote], output_path)
    else:
        _git(["remote", "add", "origin", remote], output_path)

    if token and not dry_run:
        create_repository(org, repo, info, token)
        set_topics(org, repo, info.topics, token)

    # Commits made before the interruption still need to reach the remote.
    if resuming and not dry_run:
        LOGI("Pushing the commits left over from the interrupted run")
        push_branch(output_path, branch)

    # Stage everything once, then peel off the large directories so the first
    # commit carries only the small files.
    _git(["add", "--all"], output_path)

    large_paths = [paths for _, paths in COMMIT_STAGES if paths]
    for paths in large_paths:
        for candidate in paths:
            if (output_path / candidate).is_dir():
                _git(["reset", "-q", "--", candidate], output_path, check=False)

    committed = 0
    for label, paths in COMMIT_STAGES:
        for candidate in paths:
            if (output_path / candidate).is_dir():
                _git(["add", "--", candidate], output_path)

        message = f"Add {label} for {info.description}"

        if _commit_and_push(output_path, message, branch, push=not dry_run):
            committed += 1

    if not committed and not resuming:
        raise PushError("Nothing to commit")

    if token and not dry_run:
        update_default_branch(org, repo, branch, info, token)

    return f"https://github.com/{org}/{repo}/tree/{branch}"
