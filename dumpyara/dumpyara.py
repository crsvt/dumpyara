#
# SPDX-FileCopyrightText: Dumpyara Project
# SPDX-License-Identifier: GPL-3.0-or-later
#

from importlib.util import find_spec
from pathlib import Path
from sebaubuntu_libs.liblogging import LOGI
from shutil import which

from dumpyara.lib.libsevenzip import SEVEN_ZIP_EXECUTABLE, P7ZIP_EXECUTABLE
from dumpyara.utils.files import rmtree_recursive
from dumpyara.utils.props import DeviceInfo
from dumpyara.steps.extract_archive import extract_archive
from dumpyara.steps.extract_images import extract_images
from dumpyara.steps.generate_info import TEMPORARY_DIRECTORIES, generate_info
from dumpyara.steps.prepare_images import prepare_images

_HAS_FIRMWARE_PARSERS = find_spec("firmware_parsers") is not None

# Package name to package commands
REQUIRED_TOOLS = {
    "7-zip or p7zip": [SEVEN_ZIP_EXECUTABLE, P7ZIP_EXECUTABLE],
    "erofs-utils": ["fsck.erofs"],
}

if not _HAS_FIRMWARE_PARSERS:
    REQUIRED_TOOLS["android-sdk-libsparse-utils or platform-utils"] = ["simg2img"]


def dumpyara(file: Path, output_path: Path, debug: bool = False) -> DeviceInfo:
    """Dump an Android firmware and return the device information it carries."""

    # Temporary directories, excluded from the dump's own file listing
    extracted_archive_path = output_path / TEMPORARY_DIRECTORIES[0]
    raw_images_path = output_path / TEMPORARY_DIRECTORIES[1]

    # First, check if the necessary tools are installed
    for package, tools in REQUIRED_TOOLS.items():
        installed = any(which(tool) for tool in tools)

        if installed:
            continue

        raise RuntimeError(
            f"You are missing {tools[0]}, please install {package} from your distro's repositories"
        )

    try:
        # Make output and temporary directories
        output_path.mkdir(exist_ok=True)
        extracted_archive_path.mkdir()
        raw_images_path.mkdir()

        LOGI("Step 1 - Extracting archive")
        extract_archive(file, extracted_archive_path)

        LOGI("Step 2 - Preparing partition images")
        prepare_images(extracted_archive_path, raw_images_path)

        LOGI("Step 3 - Extracting partitions")
        extract_images(raw_images_path, output_path)

        # A dump without a system partition is not usable, and the cause is
        # almost always an unrecognised or unsupported firmware layout.
        system_path = output_path / "system"
        if not system_path.is_dir() or not any(system_path.iterdir()):
            raise RuntimeError(
                "no system partition was extracted, so this firmware layout is not "
                "supported. Re-run with --debug to keep the intermediate files"
            )

        LOGI("Step 4 - Generating dump information")
        return generate_info(output_path)
    finally:
        if not debug:
            # Remove temporary directories if they exist
            if extracted_archive_path.exists():
                rmtree_recursive(extracted_archive_path)

            if raw_images_path.exists():
                rmtree_recursive(raw_images_path)
