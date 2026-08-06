#
# SPDX-FileCopyrightText: Dumpyara Project
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""
Step 5.

This step publishes the dump to a GitHub organization.
"""

from json import dumps, loads
from os import environ
from pathlib import Path
from sebaubuntu_libs.liblogging import LOGI, LOGW
from subprocess import CalledProcessError, DEVNULL, PIPE, run
from typing import List, Optional, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from dumpyara.utils.files import get_recursive_files_list
from dumpyara.utils.props import MAX_TOPICS, DeviceInfo

GITHUB_API = "https://api.github.com"

DEFAULT_ORG = "Firmware-Dumper"

# GitHub rejects any single file above 100 MiB, so larger files are excluded.
MAX_FILE_SIZE = 97 * 1024 * 1024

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


def already_dumped(org: str, repo: str, branch: str, token: str) -> bool:
    """Return whether this exact build has already been published.

    A branch carrying all_files.txt is a completed dump; a branch without it is
    the result of an interrupted push and may be overwritten.
    """
    if not branch_exists(org, repo, branch, token):
        return False

    url = f"{GITHUB_API}/repos/{org}/{repo}/contents/all_files.txt?ref={quote(branch)}"

    return _api_request(url, token) is not None


def write_gitignore(output_path: Path):
    """Exclude files GitHub would reject, plus blobs that must not be shared.

    Sizes are read with lstat so that the dangling symlinks Android ramdisks are
    full of, such as ``charger -> /sbin/healthd``, are measured as the links
    they are instead of being followed to a target that does not exist here.
    """
    excluded = sorted(
        str(file.relative_to(output_path))
        for file in get_recursive_files_list(output_path)
        if file.lstat().st_size > MAX_FILE_SIZE
    )

    lines = list(EXCLUDED_PATTERNS) + excluded

    (output_path / ".gitignore").write_text("\n".join(lines) + "\n", encoding="UTF-8")

    if excluded:
        LOGW(f"Excluding {len(excluded)} file(s) above {MAX_FILE_SIZE // (1024 * 1024)} MiB")


def _has_staged_changes(path: Path) -> bool:
    return bool(_git(["diff", "--cached", "--name-only"], path))


def _commit_and_push(path: Path, message: str, branch: str, push: bool) -> bool:
    """Commit whatever is staged and push it. Returns whether a commit was made."""
    if not _has_staged_changes(path):
        return False

    _git(["commit", "-m", message], path)

    if push:
        LOGI(f"Pushing: {message}")
        try:
            _git(["push", "origin", branch], path)
        except CalledProcessError as error:
            raise PushError(f"Failed to push {branch}: {error.stderr.strip()}") from error

    return True


def push_dump(
    output_path: Path,
    info: DeviceInfo,
    org: str = DEFAULT_ORG,
    token: Optional[str] = None,
    dry_run: bool = False,
) -> str:
    """Publish the dump and return the URL of the resulting branch."""
    repo = info.repo_name
    branch = info.branch_name

    token = token or get_github_token(output_path)
    if not token and not dry_run:
        raise PushError(
            "No GitHub token found. Export GITHUB_TOKEN, write .githubtoken, "
            "or configure a git credential helper for github.com."
        )

    if token and already_dumped(org, repo, branch, token):
        raise PushError(f"{org}/{repo} already carries branch {branch}")

    LOGI(f"Publishing to {org}/{repo} on branch {branch}")

    write_gitignore(output_path)

    if not (output_path / ".git").is_dir():
        _git(["init", "-q"], output_path)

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

    if not committed:
        raise PushError("Nothing to commit")

    return f"https://github.com/{org}/{repo}/tree/{branch}"
