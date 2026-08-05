#
# SPDX-FileCopyrightText: Dumpyara Project
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Firmware download handling."""

from pathlib import Path
from re import compile as re_compile
from sebaubuntu_libs.liblogging import LOGE, LOGI, LOGW
from shutil import which
from subprocess import CalledProcessError, DEVNULL, run
from typing import List, Optional
from urllib.error import URLError
from urllib.parse import unquote, urlparse
from urllib.request import Request, urlopen

URL_SCHEMES = ("http", "https", "ftp")

# Xiaomi serves the same path from several CDNs, not all of which are reachable
# from every region. The first responding mirror is used.
XIAOMI_HOST = "d.miui.com"
XIAOMI_MIRRORS = (
    "https://cdnorg.d.miui.com",
    "https://bkt-sgp-miui-ota-update-alisgp.oss-ap-southeast-1.aliyuncs.com",
    "https://bn.d.miui.com",
)
XIAOMI_PREFERRED_HOSTS = ("cdnorg", "bkt-sgp-miui-ota-update-alisgp")

_INVALID_FILENAME_CHARS = re_compile(r"[^A-Za-z0-9._-]+")

_MIRROR_TIMEOUT = 15


def is_url(value: str) -> bool:
    """Return whether ``value`` looks like a downloadable URL."""
    return urlparse(value).scheme in URL_SCHEMES


def sanitize_filename(name: str) -> str:
    """Reduce a filename to a safe, shell-friendly form."""
    name = _INVALID_FILENAME_CHARS.sub("_", unquote(name).strip())
    name = re_compile(r"_{2,}").sub("_", name).strip("._")

    return name or "firmware"


def _url_is_reachable(url: str) -> bool:
    request = Request(url, method="HEAD")

    try:
        with urlopen(request, timeout=_MIRROR_TIMEOUT) as response:
            return response.status < 400
    except (URLError, OSError, ValueError):
        return False


def _resolve_xiaomi_mirror(url: str) -> str:
    """Pick a reachable Xiaomi CDN for ``url``."""
    if any(host in url for host in XIAOMI_PREFERRED_HOSTS):
        return url

    parsed = urlparse(url)
    path = parsed.path.lstrip("/")
    original = f"{parsed.scheme}://{parsed.netloc}"

    for mirror in XIAOMI_MIRRORS + (original,):
        candidate = f"{mirror}/{path}"

        if _url_is_reachable(candidate):
            LOGI(f"Using mirror {mirror}")
            return candidate

        LOGW(f"{mirror} is not available, trying another mirror")

    return url


def resolve_url(url: str) -> str:
    """Rewrite a URL to the best direct download link available."""
    if XIAOMI_HOST in url:
        return _resolve_xiaomi_mirror(url)

    if "pixeldrain.com/u/" in url:
        LOGI("Rewriting pixeldrain share link to a direct link")
        return f"https://pd.cybar.xyz/{url.rsplit('/', 1)[-1]}"

    if "pixeldrain.com/d/" in url:
        LOGI("Rewriting pixeldrain link to a direct link")
        return f"https://pixeldrain.com/api/filesystem/{url.rsplit('/', 1)[-1]}"

    return url


def _aria2c_command(url: str, destination: Path) -> List[str]:
    return [
        "aria2c",
        "-q",
        "-s16",
        "-x16",
        "--check-certificate=false",
        "-d",
        str(destination.parent),
        "-o",
        destination.name,
        url,
    ]


def _wget_command(url: str, destination: Path) -> List[str]:
    return ["wget", "-q", "--no-check-certificate", "-O", str(destination), url]


def _run_downloader(command: List[str]) -> bool:
    try:
        run(command, check=True, stdout=DEVNULL, stderr=DEVNULL)
    except (CalledProcessError, OSError) as error:
        LOGE(f"{command[0]} failed: {error}")
        return False

    return True


def download_file(url: str, output_path: Path) -> Optional[Path]:
    """Download ``url`` into ``output_path`` and return the downloaded file.

    aria2c is preferred for its parallel connections, with wget as a fallback.
    """
    url = resolve_url(url)

    filename = sanitize_filename(Path(urlparse(url).path).name)
    destination = output_path / filename

    output_path.mkdir(parents=True, exist_ok=True)

    LOGI(f"Downloading {filename}")

    if which("aria2c") and _run_downloader(_aria2c_command(url, destination)):
        return destination

    # A partial file from a failed aria2c run would be appended to by wget.
    destination.unlink(missing_ok=True)

    if which("wget") and _run_downloader(_wget_command(url, destination)):
        return destination

    destination.unlink(missing_ok=True)

    LOGE("Failed to download the firmware")

    return None
