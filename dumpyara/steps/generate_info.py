#
# SPDX-FileCopyrightText: Dumpyara Project
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""
Step 4.

This step generates the metadata that describes the dump.
"""

from pathlib import Path
from sebaubuntu_libs.liblogging import LOGE, LOGI
from sebaubuntu_libs.libreorder import strcoll_files_key
from typing import Iterable, List

from dumpyara.utils.binary import iter_file_strings
from dumpyara.utils.dtb import process_dtb_image
from dumpyara.utils.files import get_recursive_files_list, rmtree_recursive
from dumpyara.utils.kernel import (
    extract_ikconfig,
    extract_kallsyms,
    extract_kernel_elf,
    run_tool,
)
from dumpyara.utils.props import DeviceInfo, extract_device_info

AOSPDTGEN = "aospdtgen"

# Working directories created inside the dump while it is being built. They are
# removed once the dump is complete, so they must never describe its contents.
TEMPORARY_DIRECTORIES = ("temp_extracted_archive", "temp_raw_images")

# Files describing the dump rather than belonging to it. Excluding them by name
# keeps the listing identical whether or not one is already present, so the
# step can be re-run over a finished dump.
GENERATED_FILES = ("all_files.txt", "README.md")

# Images whose device trees are worth decompiling.
_DTB_SOURCES = ("boot", "vendor_boot", "vendor_kernel_boot", "dtbo")

_QUALCOMM_IMAGE_VERSION = "QC_IMAGE_VERSION_STRING"
_QUALCOMM_MODEM_PREFIX = f"{_QUALCOMM_IMAGE_VERSION}=MPSS."


def generate_board_info(output_path: Path) -> bool:
    """Generate board-info.txt, used by fastboot to gate flashing."""
    entries: List[str] = []

    vendor_build_prop = output_path / "vendor" / "build.prop"
    if vendor_build_prop.is_file():
        for line in vendor_build_prop.read_text(encoding="UTF-8", errors="ignore").splitlines():
            if line.startswith("ro.vendor.build.date.utc="):
                _, _, value = line.partition("=")
                entries.append(f"require version-vendor={value.strip()}")

    modem_path = output_path / "modem"
    if modem_path.is_dir():
        for file in get_recursive_files_list(modem_path):
            for string in iter_file_strings(file):
                if not string.startswith(_QUALCOMM_MODEM_PREFIX):
                    continue

                # MPSS.DE.3.1.c4-00058-... is reported as 3.1.c4-00058-...
                version = string[len(_QUALCOMM_MODEM_PREFIX) :][3:]
                if version:
                    entries.append(f"require version-baseband={version}")

    for trustzone in sorted(output_path.glob("tz*")):
        files: Iterable[Path] = (
            get_recursive_files_list(trustzone) if trustzone.is_dir() else [trustzone]
        )

        for file in files:
            for string in iter_file_strings(file):
                if not string.startswith(f"{_QUALCOMM_IMAGE_VERSION}="):
                    continue

                _, _, version = string.partition("=")
                if version:
                    entries.append(f"require version-trustzone={version}")

    if not entries:
        return False

    LOGI("Generating board-info.txt")

    (output_path / "board-info.txt").write_text(
        "\n".join(sorted(set(entries))) + "\n", encoding="UTF-8"
    )

    return True


def generate_device_trees(output_path: Path):
    """Extract and decompile the device trees shipped in the dump."""
    for name in _DTB_SOURCES:
        # Boot images keep their device trees alongside the extracted contents,
        # while dtbo is copied out as a raw image.
        candidates = (
            output_path / name / "dtb.img",
            output_path / name / "dtbo.img",
            output_path / name / "dt.img",
            output_path / f"{name}.img",
        )

        for image in candidates:
            if not image.is_file():
                continue

            if process_dtb_image(image, output_path / name):
                break


def generate_kernel_info(output_path: Path):
    """Extract the kernel configuration and symbols from the boot image."""
    boot_image = output_path / "boot.img"
    if not boot_image.is_file():
        return

    config = extract_ikconfig(boot_image)
    if config:
        LOGI("Generating ikconfig")
        (output_path / "ikconfig").write_bytes(config)
    else:
        LOGE("Failed to extract ikconfig")

    boot_path = output_path / "boot"
    boot_path.mkdir(parents=True, exist_ok=True)

    extract_kallsyms(boot_image, boot_path / "boot.img-kallsyms")
    extract_kernel_elf(boot_image, boot_path / "boot.img-elf")


def generate_aosp_device_tree(output_path: Path) -> bool:
    """Generate a dummy AOSP device tree with aospdtgen."""
    device_tree_path = output_path / "aosp-device-tree"

    LOGI("Generating AOSP device tree")

    if not run_tool(AOSPDTGEN, [str(output_path), "--output", str(device_tree_path)]):
        LOGE("Failed to generate AOSP device tree")

        if device_tree_path.is_dir():
            rmtree_recursive(device_tree_path)

        return False

    return True


def generate_all_files(output_path: Path):
    """Write the sorted listing of every file in the dump."""
    LOGI("Generating all_files.txt")

    excluded_directories = (".git", *TEMPORARY_DIRECTORIES)

    files_list = sorted(
        (
            file
            for file in get_recursive_files_list(output_path, relative=True)
            if file.parts[0] not in excluded_directories and str(file) not in GENERATED_FILES
        ),
        key=strcoll_files_key,
    )

    (output_path / "all_files.txt").write_text(
        "\n".join(str(file) for file in files_list) + "\n", encoding="UTF-8"
    )


def generate_info(output_path: Path) -> DeviceInfo:
    """Generate every metadata artifact describing the dump."""
    generate_device_trees(output_path)
    generate_kernel_info(output_path)
    generate_board_info(output_path)

    info = extract_device_info(output_path)

    generate_aosp_device_tree(output_path)

    # all_files.txt describes the dump's contents, so it is written once every
    # other artifact is in place. README.md is written afterwards and stays out
    # of the listing, matching the layout of existing dumps.
    generate_all_files(output_path)

    LOGI("Generating README.md")
    (output_path / "README.md").write_text(info.as_markdown(), encoding="UTF-8")

    return info
