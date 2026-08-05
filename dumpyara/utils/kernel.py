#
# SPDX-FileCopyrightText: Dumpyara Project
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Kernel image introspection: embedded config and symbol recovery."""

import bz2
import gzip
import lzma
from pathlib import Path
from sebaubuntu_libs.liblogging import LOGD, LOGE, LOGI
from shutil import which
from subprocess import CalledProcessError, DEVNULL, run
from typing import Callable, Iterator, List, Optional, Tuple

# CONFIG_IKCONFIG stores a gzipped kernel config between these markers.
IKCFG_START = b"IKCFG_ST"
IKCFG_END = b"IKCFG_ED"

# Compressed payload signatures a kernel image may be wrapped in.
_GZIP_MAGIC = b"\x1f\x8b\x08"
_XZ_MAGIC = b"\xfd7zXZ\x00"
_LZMA_MAGIC = b"\x5d\x00\x00"
_BZIP2_MAGIC = b"BZh"
_LZ4_FRAME_MAGIC = b"\x04\x22\x4d\x18"
_LZ4_LEGACY_MAGIC = b"\x02\x21\x4c\x18"
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"

# Guards against spending unbounded time on false-positive magic matches.
_MAX_DECOMPRESS_ATTEMPTS = 64

# vmlinux-to-elf ships two entry points, and is not packaged by distributions,
# so it is run straight from git through uvx when not already installed.
VMLINUX_TO_ELF_PACKAGE = "git+https://github.com/marin-m/vmlinux-to-elf@master"
VMLINUX_TO_ELF = "vmlinux-to-elf"
KALLSYMS_FINDER = "kallsyms-finder"


def _decompress_gzip(data: bytes) -> bytes:
    return gzip.decompress(data)


def _decompress_xz(data: bytes) -> bytes:
    return lzma.decompress(data)


def _decompress_lzma(data: bytes) -> bytes:
    return lzma.decompress(data, format=lzma.FORMAT_ALONE)


def _decompress_bzip2(data: bytes) -> bytes:
    return bz2.decompress(data)


def _decompress_lz4(data: bytes) -> bytes:
    from lz4.frame import decompress

    return decompress(data)


def _decompress_zstd(data: bytes) -> bytes:
    from zstandard import ZstdDecompressor

    return ZstdDecompressor().stream_reader(data).read()


_DECOMPRESSORS: Tuple[Tuple[bytes, Callable[[bytes], bytes]], ...] = (
    (_GZIP_MAGIC, _decompress_gzip),
    (_XZ_MAGIC, _decompress_xz),
    (_BZIP2_MAGIC, _decompress_bzip2),
    (_LZ4_FRAME_MAGIC, _decompress_lz4),
    (_LZ4_LEGACY_MAGIC, _decompress_lz4),
    (_ZSTD_MAGIC, _decompress_zstd),
    (_LZMA_MAGIC, _decompress_lzma),
)


def _iter_decompressed(data: bytes) -> Iterator[bytes]:
    """Yield every payload that can be decompressed out of ``data``.

    Kernel images embed the compressed vmlinux at an arbitrary offset behind a
    small decompressor stub, so each candidate magic is tried in turn.
    """
    attempts = 0

    for magic, decompress in _DECOMPRESSORS:
        offset = data.find(magic)

        while offset != -1 and attempts < _MAX_DECOMPRESS_ATTEMPTS:
            attempts += 1

            try:
                payload = decompress(data[offset:])
            except Exception as error:
                LOGD(f"Decompression at {offset} failed: {error}")
            else:
                if payload:
                    yield payload

            offset = data.find(magic, offset + len(magic))


def _find_ikconfig(data: bytes) -> Optional[bytes]:
    """Return the gzipped kernel config embedded in ``data``, if present."""
    start = data.find(IKCFG_START)
    if start == -1:
        return None

    start += len(IKCFG_START)

    end = data.find(IKCFG_END, start)
    payload = data[start:end] if end != -1 else data[start:]

    try:
        return gzip.decompress(payload)
    except OSError as error:
        LOGD(f"Embedded config is not a valid gzip stream: {error}")
        return None


def extract_ikconfig(image: Path) -> Optional[bytes]:
    """Extract the kernel configuration embedded in a kernel or boot image.

    The config is searched for in the image as-is first, then in each payload
    that can be decompressed out of it, which covers the usual case of a
    compressed vmlinux behind a decompressor stub.
    """
    try:
        data = image.read_bytes()
    except OSError as error:
        LOGE(f"Could not read {image.name}: {error}")
        return None

    config = _find_ikconfig(data)
    if config:
        return config

    for payload in _iter_decompressed(data):
        config = _find_ikconfig(payload)
        if config:
            return config

    return None


def _tool_command(executable: str, package: Optional[str] = None) -> Optional[List[str]]:
    """Return how to invoke ``executable``, preferring an installed copy."""
    if which(executable):
        return [executable]

    if not which("uvx"):
        return None

    if package is None:
        return ["uvx", executable]

    return ["uvx", "-q", "--from", package, executable]


def extract_kallsyms(image: Path, output: Path) -> bool:
    """Recover the kernel symbol table from a boot image."""
    command = _tool_command(KALLSYMS_FINDER, VMLINUX_TO_ELF_PACKAGE)
    if command is None:
        LOGD(f"{KALLSYMS_FINDER} unavailable, skipping {output.name}")
        return False

    LOGI(f"Generating {output.name}")

    try:
        result = run(command + [str(image)], check=True, capture_output=True)
    except (CalledProcessError, OSError) as error:
        LOGE(f"Failed to generate {output.name}: {error}")
        return False

    if not result.stdout:
        return False

    output.write_bytes(result.stdout)

    return True


def extract_kernel_elf(image: Path, output: Path) -> bool:
    """Produce an analysable ELF from a boot image's kernel."""
    command = _tool_command(VMLINUX_TO_ELF, VMLINUX_TO_ELF_PACKAGE)
    if command is None:
        LOGD(f"{VMLINUX_TO_ELF} unavailable, skipping {output.name}")
        return False

    LOGI(f"Generating {output.name}")

    try:
        run(command + [str(image), str(output)], check=True, stdout=DEVNULL, stderr=DEVNULL)
    except (CalledProcessError, OSError) as error:
        LOGE(f"Failed to generate {output.name}: {error}")
        return False

    return output.exists()


def run_tool(executable: str, arguments: List[str]) -> bool:
    """Run an external tool, falling back to running it through uvx."""
    command = _tool_command(executable)
    if command is None:
        LOGD(f"{executable} unavailable")
        return False

    try:
        run(command + arguments, check=True, stdout=DEVNULL, stderr=DEVNULL)
    except (CalledProcessError, OSError) as error:
        LOGE(f"{executable} failed: {error}")
        return False

    return True
