#
# SPDX-FileCopyrightText: Dumpyara Project
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Device tree blob extraction and decompilation."""

from pathlib import Path
from sebaubuntu_libs.liblogging import LOGD, LOGE, LOGI
from shutil import which
from struct import unpack_from
from subprocess import CalledProcessError, DEVNULL, run
from typing import List

# Flattened device tree header, see the devicetree specification.
FDT_MAGIC = b"\xd0\x0d\xfe\xed"
FDT_HEADER_SIZE = 40

# A blob smaller than the header cannot be valid, and one larger than this is
# far past anything a real device ships and indicates a false positive match.
_MAX_DTB_SIZE = 8 * 1024 * 1024

DTC_EXECUTABLE = "dtc"


def split_dtb(data: bytes) -> List[bytes]:
    """Split a blob into the flattened device trees it contains.

    Boot images and ``dtbo`` partitions both store device trees as a sequence
    of concatenated FDTs, optionally behind a table of contents. Scanning for
    the FDT magic handles either layout without needing to parse the table.
    """
    blobs: List[bytes] = []
    offset = 0

    while True:
        index = data.find(FDT_MAGIC, offset)
        if index == -1:
            break

        if index + FDT_HEADER_SIZE > len(data):
            break

        (total_size,) = unpack_from(">I", data, index + 4)

        if not FDT_HEADER_SIZE <= total_size <= _MAX_DTB_SIZE:
            LOGD(f"Ignoring FDT magic at {index} with implausible size {total_size}")
            offset = index + len(FDT_MAGIC)
            continue

        if index + total_size > len(data):
            LOGD(f"Ignoring truncated FDT at {index}")
            offset = index + len(FDT_MAGIC)
            continue

        blobs.append(data[index : index + total_size])
        offset = index + total_size

    return blobs


def extract_dtbs(image: Path, output_path: Path) -> List[Path]:
    """Write every device tree blob found in ``image`` to ``output_path``."""
    try:
        data = image.read_bytes()
    except OSError as error:
        LOGE(f"Could not read {image.name}: {error}")
        return []

    blobs = split_dtb(data)
    if not blobs:
        return []

    output_path.mkdir(parents=True, exist_ok=True)

    written: List[Path] = []
    for index, blob in enumerate(blobs):
        dtb_path = output_path / f"{index:02d}_{image.stem}.dtb"
        dtb_path.write_bytes(blob)
        written.append(dtb_path)

    return written


def decompile_dtbs(dtbs: List[Path], output_path: Path) -> List[Path]:
    """Decompile device tree blobs to source with ``dtc``."""
    if not dtbs:
        return []

    if not which(DTC_EXECUTABLE):
        LOGE("dtc not found, skipping device tree decompilation")
        return []

    output_path.mkdir(parents=True, exist_ok=True)

    written: List[Path] = []
    for dtb in dtbs:
        dts = output_path / f"{dtb.stem}.dts"

        try:
            run(
                [DTC_EXECUTABLE, "-q", "-I", "dtb", "-O", "dts", "-o", str(dts), str(dtb)],
                check=True,
                stdout=DEVNULL,
                stderr=DEVNULL,
            )
        except CalledProcessError:
            LOGE(f"Failed to decompile {dtb.name}")
            dts.unlink(missing_ok=True)
            continue

        written.append(dts)

    return written


def process_dtb_image(image: Path, output_path: Path) -> bool:
    """Extract and decompile the device trees of a single image.

    Blobs are written to ``output_path/dtb`` and sources to ``output_path/dts``.
    Returns whether anything was extracted.
    """
    dtbs = extract_dtbs(image, output_path / "dtb")
    if not dtbs:
        return False

    LOGI(f"Extracted {len(dtbs)} device tree(s) from {image.name}")

    decompile_dtbs(dtbs, output_path / "dts")

    return True
