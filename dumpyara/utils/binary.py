#
# SPDX-FileCopyrightText: Dumpyara Project
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Helpers for reading printable content out of binary blobs."""

from pathlib import Path
from typing import Iterator, Tuple

# Matches the default of binutils' strings(1).
MINIMUM_STRING_LENGTH = 4

_READ_SIZE = 1024 * 1024


def _scan(data: bytes, carry: bytearray, minimum_length: int) -> Iterator[str]:
    """Yield printable runs in ``data``, continuing the run held in ``carry``.

    ``carry`` is left holding the trailing run, which may continue into the
    next chunk of input.
    """
    for byte in data:
        if 0x20 <= byte <= 0x7E:
            carry.append(byte)
            continue

        if len(carry) >= minimum_length:
            yield carry.decode("ASCII")

        carry.clear()


def iter_strings(data: bytes, minimum_length: int = MINIMUM_STRING_LENGTH) -> Iterator[str]:
    """Yield printable ASCII runs of at least ``minimum_length`` characters."""
    carry = bytearray()

    yield from _scan(data, carry, minimum_length)

    if len(carry) >= minimum_length:
        yield carry.decode("ASCII")


def iter_file_strings(file: Path, minimum_length: int = MINIMUM_STRING_LENGTH) -> Iterator[str]:
    """Yield printable ASCII runs from a file, reading it in chunks.

    The run in progress is carried across chunk boundaries, so a string split
    by a chunk boundary is reported once and in full.
    """
    carry = bytearray()

    try:
        with file.open("rb") as handle:
            while True:
                chunk = handle.read(_READ_SIZE)
                if not chunk:
                    break

                yield from _scan(chunk, carry, minimum_length)
    except OSError:
        return

    if len(carry) >= minimum_length:
        yield carry.decode("ASCII")


def find_magic(data: bytes, magic: bytes, start: int = 0) -> Iterator[Tuple[int, int]]:
    """Yield ``(index, next_search_index)`` for every occurrence of ``magic``."""
    index = data.find(magic, start)

    while index != -1:
        yield index, index + len(magic)
        index = data.find(magic, index + len(magic))
