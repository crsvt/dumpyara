#
# SPDX-FileCopyrightText: Dumpyara Project
# SPDX-License-Identifier: GPL-3.0-or-later
#

from argparse import ArgumentParser
from pathlib import Path
from sebaubuntu_libs.liblocale import setup_locale
from sebaubuntu_libs.liblogging import LOGE, LOGI, setup_logging
from tempfile import TemporaryDirectory

from dumpyara.dumpyara import dumpyara
from dumpyara.lib.libpayload import PayloadError
from dumpyara.steps.push import DEFAULT_ORG, PushError, push_dump
from dumpyara.utils.download import download_file, is_url
from dumpyara.utils.shutil import setup_shutil_formats


def main():
    parser = ArgumentParser(description="Dumpyara")

    # Main arguments
    parser.add_argument("file", help="path to a device OTA, or a URL to download it from")
    parser.add_argument("-o", "--output", type=Path, default=None, help="custom output folder")

    # Publishing arguments
    parser.add_argument("-p", "--push", action="store_true", help="publish the dump to GitHub")
    parser.add_argument(
        "--org",
        default=DEFAULT_ORG,
        help=f"GitHub organization to publish to (default: {DEFAULT_ORG})",
    )
    parser.add_argument("--token", default=None, help="GitHub token used to publish the dump")
    parser.add_argument(
        "--repo",
        default=None,
        help="repository name to publish to, overriding the one derived from the dump",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="prepare the commits without creating the repository or pushing",
    )

    # Optional arguments
    parser.add_argument("-v", "--verbose", action="store_true", help="enable verbose output")

    parser.add_argument("-d", "--debug", action="store_true", help="enable debugging features")

    args = parser.parse_args()

    setup_locale()

    setup_logging(args.debug or args.verbose)

    setup_shutil_formats()

    with TemporaryDirectory(prefix="dumpyara-") as download_dir:
        if is_url(args.file):
            file = download_file(args.file, Path(download_dir))
            if file is None:
                return 1
        else:
            file = Path(args.file)
            if not file.exists():
                LOGE(f"{file} does not exist")
                return 1

        output = args.output if args.output else Path.cwd() / file.stem

        try:
            info = dumpyara(file, output, args.debug)
        except (PayloadError, RuntimeError) as error:
            LOGE(f"Could not dump {file.name}: {error}")
            return 1

    print(f"\nDone! You can find the dump in {output}")

    if not args.push and not args.dry_run:
        return 0

    try:
        url = push_dump(output, info, args.org, args.token, args.dry_run, args.repo)
    except PushError as error:
        LOGE(str(error))
        return 1

    if args.dry_run:
        LOGI("Dry run, nothing was pushed")
    else:
        print(f"Published to {url}")

    return 0
