#
# SPDX-FileCopyrightText: Dumpyara Project
# SPDX-License-Identifier: GPL-3.0-or-later
#

from pathlib import Path
from sebaubuntu_libs.liblogging import LOGI
from sebaubuntu_libs.libstring import removesuffix
from shutil import move
from typing import List

(
    FILESYSTEM,
    BOOTIMAGE,
    RAW,
    LOGICAL,
) = range(4)

# partition: type
# Please document partition where possible
PARTITIONS = {
    # Bootloader/raw images
    ## AOSP
    "boot": BOOTIMAGE,
    "boot-debug": BOOTIMAGE,
    "dtb": RAW,
    "dtbo": RAW,
    "init_boot": BOOTIMAGE,
    "recovery": BOOTIMAGE,
    "vendor_boot": BOOTIMAGE,
    "vendor_boot-debug": BOOTIMAGE,
    "vendor_kernel_boot": BOOTIMAGE,
    ## SoC vendor/OEM/ODM
    "exaid": BOOTIMAGE,
    "rescue": BOOTIMAGE,
    "tz": RAW,
    # Logical partitions
    ## AOSP
    "super": LOGICAL,
    # Partitions with a standard filesystem
    ## AOSP
    "odm": FILESYSTEM,
    "odm_dlkm": FILESYSTEM,
    "oem": FILESYSTEM,
    "product": FILESYSTEM,
    "system": FILESYSTEM,
    "system_dlkm": FILESYSTEM,
    "system_ext": FILESYSTEM,
    "system_other": FILESYSTEM,
    "vendor": FILESYSTEM,
    "vendor_dlkm": FILESYSTEM,
    ## SoC vendor/OEM/ODM
    "cust": FILESYSTEM,
    "factory": FILESYSTEM,
    "hw_product": FILESYSTEM,
    "india": FILESYSTEM,
    "mi_ext": FILESYSTEM,
    "modem": FILESYSTEM,
    "my_bigball": FILESYSTEM,
    "my_carrier": FILESYSTEM,
    "my_company": FILESYSTEM,
    "my_country": FILESYSTEM,
    "my_custom": FILESYSTEM,
    "my_engineering": FILESYSTEM,
    "my_heytap": FILESYSTEM,
    "my_manifest": FILESYSTEM,
    "my_odm": FILESYSTEM,
    "my_operator": FILESYSTEM,
    "my_preload": FILESYSTEM,
    "my_product": FILESYSTEM,
    "my_region": FILESYSTEM,
    "my_stock": FILESYSTEM,
    "my_version": FILESYSTEM,
    "nt_log": FILESYSTEM,
    "odm_ext": FILESYSTEM,
    "odmko": FILESYSTEM,
    "oppo_product": FILESYSTEM,
    "opproduct": FILESYSTEM,
    "preas": FILESYSTEM,
    "preavs": FILESYSTEM,
    "preload": FILESYSTEM,
    "preload_common": FILESYSTEM,
    "product_h": FILESYSTEM,
    "radio": FILESYSTEM,
    "reserve": FILESYSTEM,
    "socko": FILESYSTEM,
    "special_preload": FILESYSTEM,
    "systemex": FILESYSTEM,
    "xrom": FILESYSTEM,
}

# alternative name: generic name
ALTERNATIVE_PARTITION_NAMES = {
    "boot-verified": "boot",
    "dtbo-verified": "dtbo",
    "recovery-verified": "recovery",
    "NON-HLOS": "modem",
}


# Extensions a partition image is shipped with.
PARTITION_IMAGE_EXTENSIONS = (
    "",
    ".bin",
    ".ext4",
    ".image",
    ".img",
    ".img.ext4",
    ".mbn",
    ".raw",
    ".raw.img",
)

# Characters OEMs place between the build name and the partition name.
_PREFIX_SEPARATORS = ("-", "_", ".")


def get_partition_name(partition_name: str):
    """Get the unaliased partition name."""
    return ALTERNATIVE_PARTITION_NAMES.get(partition_name, partition_name)


def resolve_partition_name(filename: str):
    """Return the partition an image filename belongs to, if any.

    Several vendors, notably FIH and MediaTek ones, prefix every image with the
    build name, so ``system.img`` ships as ``NE1-0-5120-00WW-system.img``. The
    longest partition wins, which keeps ``vendor_boot`` from resolving to
    ``boot``.
    """
    for partition in sorted(get_partition_names_with_alias(), key=len, reverse=True):
        for extension in PARTITION_IMAGE_EXTENSIONS:
            candidate = f"{partition}{extension}"

            if filename == candidate:
                return partition

            if any(filename.endswith(f"{sep}{candidate}") for sep in _PREFIX_SEPARATORS):
                return partition

    return None


def get_partition_names():
    """Get a list of partition names."""
    return list(PARTITIONS)


def get_partition_names_with_alias():
    """Get a list of partition names with alias."""
    return get_partition_names() + list(ALTERNATIVE_PARTITION_NAMES)


def get_partition_names_with_ab():
    """Get a list of partition names with A/B variants.

    This is used during step 2 to also extract the A/B partitions."""
    partitions: List[str] = []

    for partition in get_partition_names_with_alias():
        partitions.append(partition)
        partitions.append(f"{partition}_a")
        partitions.append(f"{partition}_b")

    return partitions


def fix_aliases(images_path: Path):
    """Move aliased partitions to their generic name."""
    for alt_name, name in ALTERNATIVE_PARTITION_NAMES.items():
        alt_paths = [
            images_path / f"{alt_name}.img",
            images_path / f"{alt_name}.bin",
        ]
        partition_path = images_path / f"{name}.img"

        for alt_path in alt_paths:
            if not alt_path.exists():
                continue

            if partition_path.exists():
                LOGI(f"Ignoring {alt_name} ({name} already extracted)")
                alt_path.unlink()
                continue

            LOGI(f"Fixing alias {alt_name} -> {name}")
            move(alt_path, partition_path)


def get_filename_suffixes(file: Path):
    return "".join(file.suffixes)


def get_filename_without_extensions(file: Path):
    return removesuffix(str(file.name), get_filename_suffixes(file))


def correct_ab_filenames(images_path: Path):
    partitions = get_partition_names_with_alias()
    for file in images_path.iterdir():
        if not file.is_file():
            continue

        file_stem = get_filename_without_extensions(file)

        if not file_stem.endswith("_a") and not file_stem.endswith("_b"):
            continue

        suffix = file_stem[-2:]
        file_stem_unslotted = removesuffix(file_stem, suffix)

        if file_stem_unslotted not in partitions:
            continue

        LOGI(f"correct_ab_filenames: file: {file}, file_stem: {file_stem}")

        non_ab_partition_path = images_path / f"{file_stem_unslotted}{get_filename_suffixes(file)}"
        a_partition_path = images_path / f"{file_stem_unslotted}_a{get_filename_suffixes(file)}"
        b_partition_path = images_path / f"{file_stem_unslotted}_b{get_filename_suffixes(file)}"

        if non_ab_partition_path.is_file():
            LOGI(f"correct_ab_filenames: {non_ab_partition_path} already exists, skipping")
            file.unlink()
            continue

        if a_partition_path.is_file():
            LOGI(f"correct_ab_filenames: {a_partition_path} -> {non_ab_partition_path}")
            move(a_partition_path, non_ab_partition_path)
        elif b_partition_path.is_file():
            LOGI(f"correct_ab_filenames: {b_partition_path} -> {non_ab_partition_path}")
            move(b_partition_path, non_ab_partition_path)
