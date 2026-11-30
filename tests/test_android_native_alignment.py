"""Inspect ELF load geometry, including compressed APK libraries that zipalign skips."""

from __future__ import annotations

import importlib.util
import struct
import sys
from pathlib import Path
from types import ModuleType
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import pytest


@pytest.fixture(scope="module")
def checker() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "scripts/android/native_alignment.py"
    spec = importlib.util.spec_from_file_location("native_alignment", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def elf(*segments: tuple[int, int, int, int, int, int, int, int]) -> bytes:
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", header, 18, 183)
    struct.pack_into("<Q", header, 32, 64)
    struct.pack_into("<HH", header, 54, 56, len(segments))
    return bytes(header) + b"".join(struct.pack("<IIQQQQQQ", *s) for s in segments)


def load(alignment: int = 16384, address: int = 0) -> tuple[int, ...]:
    return 1, 5, 0, address, address, 256, 256, alignment


@pytest.mark.parametrize("alignment", [16384, 65536])
def test_accepts_16k_and_larger_load_alignment(checker: ModuleType, alignment: int) -> None:
    checker.check_elf(elf(load(alignment)), "libtest.so")


@pytest.mark.parametrize("compression", [ZIP_DEFLATED, ZIP_STORED])
def test_checks_elf_even_when_zipalign_cannot_check_compressed_libraries(
    checker: ModuleType, tmp_path: Path, compression: int
) -> None:
    apk = tmp_path / "app.apk"
    with ZipFile(apk, "w", compression=compression) as archive:
        archive.writestr("lib/arm64-v8a/libtest.so", elf(load(4096)))
    with pytest.raises(ValueError, match="libtest.so: LOAD segment is not 16 KiB aligned"):
        checker.verify_artifact(apk)


def test_rejects_segment_offset_address_mismatch(checker: ModuleType) -> None:
    with pytest.raises(ValueError, match="LOAD segment"):
        checker.check_elf(elf(load(address=4096)), "libtest.so")


def test_rejects_relro_with_writable_data_on_the_same_16k_page(checker: ModuleType) -> None:
    writable = (1, 6, 0, 0x4000, 0, 0x3000, 0x3000, 0x4000)
    relro = (0x6474E552, 4, 0, 0x4000, 0, 0x1000, 0x1000, 1)
    with pytest.raises(ValueError, match="RELRO"):
        checker.check_elf(elf(writable, relro), "libtest.so")


def test_allows_relro_at_a_page_boundary_or_the_end_of_its_load(checker: ModuleType) -> None:
    writable = (1, 6, 0, 0x4000, 0, 0x5000, 0x5000, 0x4000)
    relro = (0x6474E552, 4, 0, 0x4000, 0, 0x4000, 0x4000, 1)
    checker.check_elf(elf(writable, relro), "libtest.so")
    same_end = (1, 6, 0, 0x4000, 0, 0x1000, 0x1000, 0x4000)
    relro_short = (0x6474E552, 4, 0, 0x4000, 0, 0x1000, 0x1000, 1)
    checker.check_elf(elf(same_end, relro_short), "libtest.so")


@pytest.mark.parametrize("data", [b"not elf", elf(load())[:80], elf()])
def test_rejects_malformed_headers(checker: ModuleType, data: bytes) -> None:
    with pytest.raises(ValueError):
        checker.check_elf(data, "libtest.so")


def test_checks_aar_jni_and_raw_executable(checker: ModuleType, tmp_path: Path) -> None:
    executable = tmp_path / "proot-aarch64"
    executable.write_bytes(elf(load()))
    assert checker.verify_artifact(executable) == 1
    aar = tmp_path / "rclone.aar"
    with ZipFile(aar, "w") as archive:
        archive.writestr("jni/arm64-v8a/libgojni.so", elf(load()))
    assert checker.verify_artifact(aar) == 1


def test_only_the_known_arm32_loader_is_exempt(checker: ModuleType, tmp_path: Path) -> None:
    helper = bytearray(52)
    helper[:6] = b"\x7fELF\x01\x01"
    helper[18:20] = b"\x28\x00"
    apk = tmp_path / "app.apk"
    with ZipFile(apk, "w") as archive:
        archive.writestr("lib/arm64-v8a/libproot-loader32.so", helper)
        archive.writestr("lib/arm64-v8a/libproot.so", elf(load()))
        archive.writestr("assets/proot-aarch64", elf(load()))
    assert checker.verify_artifact(apk) == 2
    with ZipFile(apk, "w") as archive:
        archive.writestr("lib/arm64-v8a/libother.so", helper)
    with pytest.raises(ValueError, match="AArch64"):
        checker.verify_artifact(apk)


def test_rejects_archives_without_arm64_libraries(checker: ModuleType, tmp_path: Path) -> None:
    aar = tmp_path / "empty.aar"
    with ZipFile(aar, "w") as archive:
        archive.writestr("classes.jar", b"unrelated")
    with pytest.raises(ValueError, match="no AArch64"):
        checker.verify_artifact(aar)
