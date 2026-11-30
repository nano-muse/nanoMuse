"""Check 16 KiB ELF alignment in an arm64 executable, APK or AAR, without extracting it."""

from __future__ import annotations

import argparse
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile, ZipFile

PAGE_SIZE = 16_384
PT_LOAD = 1
PT_GNU_RELRO = 0x6474E552


@dataclass(frozen=True)
class Segment:
    kind: int
    flags: int
    offset: int
    address: int
    physical_address: int
    file_size: int
    memory_size: int
    alignment: int

    @property
    def end(self) -> int:
        return self.address + self.memory_size


def check_elf(data: bytes, name: str) -> None:
    """Validate LOAD alignment and RELRO's boundary with following writable data."""
    if (
        len(data) < 64
        or data[:6] != b"\x7fELF\x02\x01"
        or struct.unpack_from("<H", data, 18)[0] != 183
    ):
        raise ValueError(f"{name}: expected a little-endian AArch64 ELF")
    table = struct.unpack_from("<Q", data, 32)[0]
    entry_size, count = struct.unpack_from("<HH", data, 54)
    if entry_size != 56 or count == 0 or table < 64 or table + count * entry_size > len(data):
        raise ValueError(f"{name}: invalid ELF program-header table")
    segments = [
        Segment(*struct.unpack_from("<IIQQQQQQ", data, table + i * entry_size))
        for i in range(count)
    ]
    loads = [segment for segment in segments if segment.kind == PT_LOAD]
    if not loads:
        raise ValueError(f"{name}: ELF has no LOAD segments")
    for segment in loads:
        if (
            segment.alignment < PAGE_SIZE
            or segment.alignment & (segment.alignment - 1)
            or (segment.address - segment.offset) % PAGE_SIZE
        ):
            raise ValueError(f"{name}: LOAD segment is not 16 KiB aligned ({segment.alignment:#x})")
    for segment in segments:
        if segment.kind != PT_GNU_RELRO or segment.end % PAGE_SIZE == 0:
            continue
        if any(
            load.flags & 2 and load.address <= segment.address and load.end > segment.end
            for load in loads
        ):
            raise ValueError(f"{name}: RELRO ends inside a writable 16 KiB page")


def verify_artifact(path: Path) -> int:
    """Return the number checked. The legacy ARM32 PRoot helper is not an arm64 library."""
    if path.suffix not in {".apk", ".aar"}:
        check_elf(path.read_bytes(), path.name)
        return 1
    count = 0
    problems: list[str] = []
    with ZipFile(path) as archive:
        for name in sorted(archive.namelist()):
            native = name.startswith(("lib/arm64-v8a/", "jni/arm64-v8a/")) and name.endswith(".so")
            if not native and name != "assets/proot-aarch64":
                continue
            data = archive.read(name)
            if name == "lib/arm64-v8a/libproot-loader32.so":
                if (
                    len(data) >= 52
                    and data[:6] == b"\x7fELF\x01\x01"
                    and data[18:20] == b"\x28\x00"
                ):
                    continue
            try:
                check_elf(data, name)
                count += 1
            except ValueError as error:
                problems.append(str(error))
    if problems:
        raise ValueError("\n".join(problems))
    if count == 0:
        raise ValueError(f"{path.name}: no AArch64 ELF files found")
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path)
    args = parser.parse_args()
    try:
        count = verify_artifact(args.artifact)
    except (BadZipFile, OSError, ValueError) as error:
        print(f"{args.artifact}: {error}", file=sys.stderr)
        return 1
    print(f"{args.artifact}: {count} AArch64 ELF files passed 16 KiB alignment checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
