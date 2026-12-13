# ESP32 Flash Download Tool (Linux Port)

A Linux Tkinter GUI port of Espressif's Flash Download Tool, built on `esptool`, `espefuse`, `espsecure`, and `pyserial`.

## Screenshots

| Main Flash & Factory View | Multi-Download View |
| :---: | :---: |
| ![Main Flash View](Screenshot_20261213_231037.png) | ![Multi-Download View](Screenshot_20261213_231129.png) |

| ChipInfo & eFuse View | Security & eFuse Lockouts |
| :---: | :---: |
| ![ChipInfo & eFuse View](Screenshot_20261213_231155.png) | ![Security & eFuse View](Screenshot_20261213_231210.png) |

## Features

- **Flash & Factory**: `Develop` and `Factory` modes, optional `lock_setting_password`, `CRC32 Cal`, 8-row firmware path/offset mapping, SPI speed/mode/flash size config, `DoNotChgBin`, `CombineBin`, partial `READ FLASH` (`Start Addr` / `Length`), and 4KB-aligned `ERASE REGION`.
- **Multi-Download**: Concurrent flashing across up to 8 serial ports (`/dev/ttyUSB*`, `/dev/ttyACM*`) with per-port progress bars and `PASS`/`FAIL` badges.
- **ChipInfo & eFuse**: `CHIP INFO` (`flash_id` + `read_flash_status`), `READ EFUSE` (`espefuse summary`), and `Save .txt` export.
- **Security / eFuse**: Secure Boot V2 key burning, 256-bit AES Flash Encryption key generation/burning/pre-encryption, hardware eFuse lockouts, and flash voltage selection, gated behind OS password + double `YES` confirmation.

## Supported Chips

`ESP32`, `ESP32-S2`, `ESP32-S3`, `ESP32-C2`, `ESP32-C3`, `ESP32-C5`, `ESP32-C6`, `ESP32-H2`, `ESP8266`

## Setup & Usage

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./start.sh
```

If you hit serial permission errors on `/dev/ttyUSB*`:

```bash
# Debian/Ubuntu/Fedora:
sudo usermod -aG dialout $USER

# Arch Linux:
sudo usermod -aG uucp $USER

# Apply group change:
exec su - $USER
```

## License

GNU General Public License v3.0 — see [LICENSE](LICENSE).
