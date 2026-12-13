"""Core logic for the Linux ESP32 Flash Download Tool port."""

from __future__ import annotations

import json
import os
import sys
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

CHIPS = {
    "ESP32": "esp32",
    "ESP32-S2": "esp32s2",
    "ESP32-S3": "esp32s3",
    "ESP32-C3": "esp32c3",
    "ESP32-C2": "esp32c2",
    "ESP32-C5": "esp32c5",
    "ESP32-C6": "esp32c6",
    "ESP32-H2": "esp32h2",
    "ESP8266": "esp8266",
}

SPI_SPEEDS = {
    "80MHz": "80m",
    "40MHz": "40m",
    "26.7MHz": "26m",
    "20MHz": "20m",
}

SPI_MODES = ["QIO", "QOUT", "DIO", "DOUT"]

FLASH_SIZES = ["detect", "1MB", "2MB", "4MB", "8MB", "16MB", "32MB"]

FLASH_SIZE_BYTES = {
    "1MB": "0x100000",
    "2MB": "0x200000",
    "4MB": "0x400000",
    "8MB": "0x800000",
    "16MB": "0x1000000",
    "32MB": "0x2000000",
}

BAUD_RATES = ["115200", "230400", "460800", "921600", "1500000"]


@dataclass
class FirmwareEntry:
    enabled: bool = False
    path: str = ""
    offset: str = "0x1000"


def parse_offset(offset_str: str) -> int:
    """Parse a hex (0x...) or decimal flash offset string into an integer."""
    cleaned = offset_str.strip()
    if not cleaned:
        raise ValueError("Empty flash offset")
    val = int(cleaned, 0)
    if val < 0:
        raise ValueError(f"Negative flash offset: {offset_str}")
    return val


def list_serial_ports() -> list[str]:
    """Return available serial port device paths on Linux."""
    try:
        from serial.tools import list_ports

        ports = sorted(p.device for p in list_ports.comports())
        return ports
    except Exception:
        return []


def esptool_executable() -> list[str]:
    """Return the command prefix to invoke esptool using the current Python."""
    return [sys.executable, "-m", "esptool"]


def espefuse_executable() -> list[str]:
    """Return the command prefix to invoke espefuse using the current Python."""
    return [sys.executable, "-m", "espefuse"]


def espsecure_executable() -> list[str]:
    """Return the command prefix to invoke espsecure using the current Python."""
    return [sys.executable, "-m", "espsecure"]


def build_flash_command(
    chip: str,
    port: str,
    baud: str,
    entries: Iterable[FirmwareEntry],
    spi_speed: str,
    spi_mode: str,
    flash_size: str,
    do_not_chg_bin: bool,
    base_dir: Path | None = None,
) -> list[str]:
    """Build an esptool write_flash command for the enabled firmware entries."""
    active: list[tuple[int, str]] = []
    for entry in entries:
        if not entry.enabled:
            continue
        raw_path = entry.path.strip()
        if not raw_path:
            continue
        resolved = Path(raw_path)
        if not resolved.is_absolute() and base_dir is not None:
            resolved = base_dir / resolved
        if not resolved.is_file():
            raise FileNotFoundError(f"Firmware file not found: {resolved}")
        offset_int = parse_offset(entry.offset)
        active.append((offset_int, str(resolved)))

    if not active:
        raise ValueError("No enabled firmware files to flash")

    cmd = [
        *esptool_executable(),
        "--chip",
        CHIPS.get(chip, chip.lower()),
        "--port",
        port,
        "--baud",
        str(baud),
        "--before",
        "default_reset",
        "--after",
        "hard_reset",
        "write_flash",
        "-z",
    ]

    if not do_not_chg_bin:
        cmd.extend(
            [
                "--flash_mode",
                spi_mode.lower(),
                "--flash_freq",
                SPI_SPEEDS.get(spi_speed, "40m"),
                "--flash_size",
                flash_size,
            ]
        )

    for offset_int, file_path in sorted(active, key=lambda x: x[0]):
        cmd.extend([hex(offset_int), file_path])

    return cmd


def build_erase_command(chip: str, port: str, baud: str) -> list[str]:
    """Build an esptool erase_flash command."""
    return [
        *esptool_executable(),
        "--chip",
        CHIPS.get(chip, chip.lower()),
        "--port",
        port,
        "--baud",
        str(baud),
        "erase_flash",
    ]


def build_detect_command(chip: str, port: str, baud: str) -> list[str]:
    """Build an esptool flash_id command to detect chip and flash info."""
    return [
        *esptool_executable(),
        "--chip",
        CHIPS.get(chip, chip.lower()),
        "--port",
        port,
        "--baud",
        str(baud),
        "flash_id",
    ]


def build_read_flash_command(
    chip: str,
    port: str,
    baud: str,
    output_path: str | Path,
    flash_size: str = "detect",
    start_addr: str = "0x0",
    length: str = "ALL",
) -> list[str]:
    """Build an esptool read_flash command to dump existing firmware."""
    chip_id = CHIPS.get(chip, chip.lower())
    start_int = parse_offset(start_addr)
    len_clean = length.strip().upper()
    if not len_clean or len_clean == "ALL":
        if flash_size in FLASH_SIZE_BYTES:
            size_hex = FLASH_SIZE_BYTES[flash_size]
        else:
            size_hex = "0x800000" if chip_id == "esp32c5" else "0x400000"
    else:
        size_hex = hex(parse_offset(length))
    return [
        *esptool_executable(),
        "--chip",
        chip_id,
        "--port",
        port,
        "--baud",
        str(baud),
        "read_flash",
        hex(start_int),
        size_hex,
        str(output_path),
    ]


def build_erase_region_command(
    chip: str,
    port: str,
    baud: str,
    start_addr: str,
    length: str,
) -> list[str]:
    """Build an esptool erase_region command, enforcing 4KB sector alignment."""
    start_int = parse_offset(start_addr)
    len_int = parse_offset(length)
    if start_int % 0x1000 != 0 or len_int % 0x1000 != 0 or len_int <= 0:
        raise ValueError(
            "Start address and length must be non-zero multiples of 0x1000 (4KB)."
        )
    return [
        *esptool_executable(),
        "--chip",
        CHIPS.get(chip, chip.lower()),
        "--port",
        port,
        "--baud",
        str(baud),
        "erase_region",
        hex(start_int),
        hex(len_int),
    ]


def build_flash_status_command(chip: str, port: str, baud: str) -> list[str]:
    """Build an esptool read_flash_status command."""
    return [
        *esptool_executable(),
        "--chip",
        CHIPS.get(chip, chip.lower()),
        "--port",
        port,
        "--baud",
        str(baud),
        "read_flash_status",
    ]


def build_efuse_summary_command(chip: str, port: str) -> list[str]:
    """Build an espefuse summary command."""
    return [
        *espefuse_executable(),
        "--chip",
        CHIPS.get(chip, chip.lower()),
        "--port",
        port,
        "summary",
    ]


def build_burn_key_command(
    chip: str, port: str, purpose: str, key_file: str | Path
) -> list[str]:
    """Build an espefuse burn_key command."""
    return [
        *espefuse_executable(),
        "--chip",
        CHIPS.get(chip, chip.lower()),
        "--port",
        port,
        "--do-not-confirm",
        "burn_key",
        purpose,
        str(key_file),
    ]


def build_burn_efuse_command(
    chip: str, port: str, efuse_pairs: list[tuple[str, str]]
) -> list[str]:
    """Build an espefuse burn_efuse command for one or more (name, value) pairs."""
    cmd = [
        *espefuse_executable(),
        "--chip",
        CHIPS.get(chip, chip.lower()),
        "--port",
        port,
        "--do-not-confirm",
        "burn_efuse",
    ]
    for name, val in efuse_pairs:
        cmd.extend([name, str(val)])
    return cmd


def build_set_flash_voltage_command(
    chip: str, port: str, voltage: str
) -> list[str]:
    """Build an espefuse set_flash_voltage command (1.8V or 3.3V)."""
    return [
        *espefuse_executable(),
        "--chip",
        CHIPS.get(chip, chip.lower()),
        "--port",
        port,
        "--do-not-confirm",
        "set_flash_voltage",
        voltage,
    ]


def build_generate_key_command(output_path: str | Path) -> list[str]:
    """Build an espsecure generate_flash_encryption_key command."""
    return [
        *espsecure_executable(),
        "generate_flash_encryption_key",
        str(output_path),
    ]


def build_encrypt_flash_data_command(
    key_file: str | Path,
    address: str,
    input_bin: str | Path,
    output_bin: str | Path,
) -> list[str]:
    """Build an espsecure encrypt_flash_data command."""
    return [
        *espsecure_executable(),
        "encrypt_flash_data",
        "--keyfile",
        str(key_file),
        "--address",
        hex(parse_offset(address)),
        "--output",
        str(output_bin),
        str(input_bin),
    ]


def compute_combined_crc32(
    entries: Iterable[FirmwareEntry], base_dir: Path | None = None
) -> tuple[str, int]:
    """Calculate a combined master CRC32 across all enabled binaries and offsets."""
    crc = 0
    count = 0
    for entry in entries:
        if not entry.enabled:
            continue
        raw_path = entry.path.strip()
        if not raw_path:
            continue
        resolved = Path(raw_path)
        if not resolved.is_absolute() and base_dir is not None:
            resolved = base_dir / resolved
        if not resolved.is_file():
            raise FileNotFoundError(f"Firmware file not found: {resolved}")
        off_bytes = hex(parse_offset(entry.offset)).encode("utf-8")
        crc = zlib.crc32(off_bytes, crc)
        crc = zlib.crc32(resolved.read_bytes(), crc)
        count += 1
    if count == 0:
        raise ValueError("No enabled firmware files to checksum.")
    return f"0x{crc & 0xFFFFFFFF:08X}", count


def combine_bins(
    entries: Iterable[FirmwareEntry],
    output_path: str | Path,
    base_dir: Path | None = None,
) -> tuple[int, Path]:
    """Merge enabled firmware binaries at their offsets, padding gaps with 0xFF."""
    segments: list[tuple[int, bytes, str]] = []
    for entry in entries:
        if not entry.enabled:
            continue
        raw_path = entry.path.strip()
        if not raw_path:
            continue
        resolved = Path(raw_path)
        if not resolved.is_absolute() and base_dir is not None:
            resolved = base_dir / resolved
        if not resolved.is_file():
            raise FileNotFoundError(f"Firmware file not found: {resolved}")
        offset_int = parse_offset(entry.offset)
        data = resolved.read_bytes()
        segments.append((offset_int, data, str(resolved)))

    if not segments:
        raise ValueError("No enabled firmware files to combine")

    segments.sort(key=lambda s: s[0])
    base_offset = segments[0][0]
    total_end = max(off + len(data) for off, data, _ in segments)
    combined = bytearray([0xFF] * (total_end - base_offset))

    prev_end = base_offset
    for off, data, name in segments:
        if off < prev_end:
            raise ValueError(
                f"Overlapping binary at {hex(off)} ({os.path.basename(name)})"
            )
        rel_start = off - base_offset
        combined[rel_start : rel_start + len(data)] = data
        prev_end = off + len(data)

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(combined)
    return len(combined), out


def save_profile(path: str | Path, config: dict) -> None:
    """Save tool configuration and firmware rows to JSON."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    serializable = dict(config)
    if "entries" in serializable:
        serializable["entries"] = [
            asdict(e) if isinstance(e, FirmwareEntry) else e
            for e in serializable["entries"]
        ]
    p.write_text(json.dumps(serializable, indent=2), encoding="utf-8")


def load_profile(path: str | Path) -> dict:
    """Load tool configuration and firmware rows from JSON."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if "entries" in data:
        data["entries"] = [FirmwareEntry(**e) for e in data["entries"]]
    return data
