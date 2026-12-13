#!/usr/bin/env python3
"""Linux port of the Espressif ESP32 Flash Download Tool."""

from __future__ import annotations

import getpass
import os
import queue
import re
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk

from flasher_core import (
    BAUD_RATES,
    CHIPS,
    FLASH_SIZES,
    SPI_MODES,
    SPI_SPEEDS,
    FirmwareEntry,
    build_burn_efuse_command,
    build_burn_key_command,
    build_detect_command,
    build_efuse_summary_command,
    build_encrypt_flash_data_command,
    build_erase_command,
    build_erase_region_command,
    build_flash_command,
    build_flash_status_command,
    build_generate_key_command,
    build_read_flash_command,
    build_set_flash_voltage_command,
    combine_bins,
    compute_combined_crc32,
    list_serial_ports,
    load_profile,
    parse_offset,
    save_profile,
)

DEFAULT_OFFSETS = [
    "0x1000",
    "0x8000",
    "0x10000",
    "0x20000",
    "0x0",
    "0x0",
    "0x0",
    "0x0",
]


class EspFlashToolApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("ESP32 Flash Download Tool (Linux Port)")
        self.minsize(960, 720)

        self.app_dir = Path(__file__).resolve().parent
        self.log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self.processes: list[subprocess.Popen[str]] = []
        self.stop_requested = False

        # Top-level state variables
        self.chip_var = tk.StringVar(value="ESP32")
        self.mode_var = tk.StringVar(value="Develop")
        self.lock_var = tk.BooleanVar(value=False)
        self.lock_password_var = tk.StringVar(value="")
        self.crc32_var = tk.StringVar(value="CRC32: --")

        self.spi_speed_var = tk.StringVar(value="40MHz")
        self.spi_mode_var = tk.StringVar(value="DIO")
        self.flash_size_var = tk.StringVar(value="detect")
        self.do_not_chg_var = tk.BooleanVar(value=False)

        self.baud_var = tk.StringVar(value="460800")
        self.dev_port_var = tk.StringVar(value="")
        self.read_start_var = tk.StringVar(value="0x0")
        self.read_len_var = tk.StringVar(value="ALL")

        # Security / eFuse state
        self.sb_key_var = tk.StringVar(value="")
        self.fe_key_var = tk.StringVar(value="")
        self.efuse_jtag_var = tk.BooleanVar(value=False)
        self.efuse_dl_enc_var = tk.BooleanVar(value=False)
        self.efuse_dl_dec_var = tk.BooleanVar(value=False)
        self.efuse_dl_cache_var = tk.BooleanVar(value=False)
        self.flash_volt_var = tk.StringVar(value="3.3V")

        # 8-channel Multi-Download state
        self.multi_channels: list[dict] = []
        for idx in range(8):
            self.multi_channels.append(
                {
                    "enabled": tk.BooleanVar(value=(idx < 2)),
                    "port": tk.StringVar(value=""),
                    "status": tk.StringVar(value="IDLE"),
                }
            )

        self.row_widgets: list[dict] = []
        self._build_ui()
        self.update_idletasks()
        self.minsize(self.winfo_reqwidth(), self.winfo_reqheight())
        self.geometry("")
        self._refresh_ports()
        self.after(100, self._drain_log_queue)

    def _build_ui(self) -> None:
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        main = ttk.Frame(self, padding=10)
        main.pack(fill=tk.BOTH, expand=True)

        # --- Top Bar: Chip, Mode, Lock, CRC32, Profiles ---
        top = ttk.LabelFrame(main, text="Device & Work Mode", padding=8)
        top.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(top, text="ChipType:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Combobox(
            top,
            textvariable=self.chip_var,
            values=list(CHIPS.keys()),
            state="readonly",
            width=11,
        ).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(top, text="WorkMode:").pack(side=tk.LEFT, padx=(0, 4))
        mode_cb = ttk.Combobox(
            top,
            textvariable=self.mode_var,
            values=["Develop", "Factory"],
            state="readonly",
            width=9,
        )
        mode_cb.pack(side=tk.LEFT, padx=(0, 10))
        mode_cb.bind("<<ComboboxSelected>>", lambda _e: self._on_mode_change())

        self.lock_chk = ttk.Checkbutton(
            top,
            text="Lock Settings",
            variable=self.lock_var,
            command=self._on_lock_toggle,
        )
        self.lock_chk.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(top, text="Set Lock PW", command=self._set_lock_password).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        self.crc_btn = ttk.Button(
            top, text="CRC32 Cal", command=self._calc_crc32
        )
        self.crc_btn.pack(side=tk.LEFT, padx=(0, 6))
        ttk.Label(top, textvariable=self.crc32_var, width=18).pack(side=tk.LEFT)

        ttk.Button(top, text="Save Profile", command=self._save_profile).pack(
            side=tk.RIGHT, padx=(4, 0)
        )
        ttk.Button(top, text="Load Profile", command=self._load_profile).pack(
            side=tk.RIGHT, padx=(4, 0)
        )

        # --- Notebook Tabs ---
        self.notebook = ttk.Notebook(main)
        self.notebook.pack(fill=tk.X, pady=(0, 8))

        self.tab_flash = ttk.Frame(self.notebook, padding=6)
        self.tab_multi = ttk.Frame(self.notebook, padding=6)
        self.tab_info = ttk.Frame(self.notebook, padding=6)
        self.tab_sec = ttk.Frame(self.notebook, padding=6)

        self.notebook.add(self.tab_flash, text="Flash & Factory")
        self.notebook.add(self.tab_multi, text="Multi-Download")
        self.notebook.add(self.tab_info, text="ChipInfo & eFuse")
        self.notebook.add(self.tab_sec, text="Security / eFuse")

        self._build_flash_tab()
        self._build_multi_tab()
        self._build_info_tab()
        self._build_security_tab()

        # --- Shared Console Output ---
        log_frame = ttk.LabelFrame(main, text="Console Output", padding=6)
        log_frame.pack(fill=tk.BOTH, expand=True)

        self.log_box = scrolledtext.ScrolledText(
            log_frame,
            height=11,
            bg="#121212",
            fg="#e0e0e0",
            insertbackground="#ffffff",
            font=("monospace", 9),
            state=tk.DISABLED,
        )
        self.log_box.pack(fill=tk.BOTH, expand=True)
        self.log_box.tag_config("info", foreground="#e0e0e0")
        self.log_box.tag_config("ok", foreground="#4ec9b0")
        self.log_box.tag_config("err", foreground="#f44747")
        self.log_box.tag_config("cmd", foreground="#569cd6")

    def _build_flash_tab(self) -> None:
        paths_frame = ttk.LabelFrame(
            self.tab_flash, text="Download Path Config", padding=6
        )
        paths_frame.pack(fill=tk.X, pady=(0, 6))

        hdr = ttk.Frame(paths_frame)
        hdr.pack(fill=tk.X, pady=(0, 2))
        ttk.Label(hdr, text="En", width=4).pack(side=tk.LEFT)
        ttk.Label(hdr, text="Firmware Binary (.bin)").pack(
            side=tk.LEFT, expand=True, fill=tk.X, padx=(4, 4)
        )
        ttk.Label(hdr, text="Offset (Hex)", width=14).pack(side=tk.RIGHT, padx=(4, 0))

        for i in range(8):
            row = ttk.Frame(paths_frame)
            row.pack(fill=tk.X, pady=1)

            en_var = tk.BooleanVar(value=False)
            path_var = tk.StringVar(value="")
            off_var = tk.StringVar(value=DEFAULT_OFFSETS[i])

            chk = ttk.Checkbutton(row, variable=en_var, width=3)
            chk.pack(side=tk.LEFT)

            ent_path = ttk.Entry(row, textvariable=path_var)
            ent_path.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(4, 4))

            btn_browse = ttk.Button(
                row,
                text="...",
                width=3,
                command=lambda v=path_var: self._browse_bin(v),
            )
            btn_browse.pack(side=tk.LEFT, padx=(0, 6))

            ttk.Label(row, text="@").pack(side=tk.LEFT)
            ent_off = ttk.Entry(row, textvariable=off_var, width=12)
            ent_off.pack(side=tk.LEFT, padx=(4, 0))

            self.row_widgets.append(
                {
                    "enabled": en_var,
                    "path": path_var,
                    "offset": off_var,
                    "chk": chk,
                    "ent_path": ent_path,
                    "btn_browse": btn_browse,
                    "ent_off": ent_off,
                }
            )

        mid = ttk.Frame(self.tab_flash)
        mid.pack(fill=tk.X, pady=(0, 6))

        spi_frame = ttk.LabelFrame(mid, text="SPI Flash Config", padding=6)
        spi_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 6))

        ttk.Label(spi_frame, text="SPI SPEED:").grid(row=0, column=0, sticky=tk.W, pady=2)
        self.speed_cb = ttk.Combobox(
            spi_frame,
            textvariable=self.spi_speed_var,
            values=list(SPI_SPEEDS.keys()),
            state="readonly",
            width=11,
        )
        self.speed_cb.grid(row=0, column=1, sticky=tk.W, padx=6, pady=2)

        ttk.Label(spi_frame, text="SPI MODE:").grid(row=1, column=0, sticky=tk.W, pady=2)
        self.mode_cb = ttk.Combobox(
            spi_frame,
            textvariable=self.spi_mode_var,
            values=SPI_MODES,
            state="readonly",
            width=11,
        )
        self.mode_cb.grid(row=1, column=1, sticky=tk.W, padx=6, pady=2)

        ttk.Label(spi_frame, text="FLASH SIZE:").grid(row=2, column=0, sticky=tk.W, pady=2)
        self.size_cb = ttk.Combobox(
            spi_frame,
            textvariable=self.flash_size_var,
            values=FLASH_SIZES,
            state="readonly",
            width=11,
        )
        self.size_cb.grid(row=2, column=1, sticky=tk.W, padx=6, pady=2)

        self.dnchg_chk = ttk.Checkbutton(
            spi_frame, text="DoNotChgBin", variable=self.do_not_chg_var
        )
        self.dnchg_chk.grid(row=0, column=2, sticky=tk.W, padx=(12, 0))

        ttk.Button(spi_frame, text="CombineBin", command=self._combine_bins).grid(
            row=1, column=2, sticky=tk.W, padx=(12, 0)
        )

        info_frame = ttk.LabelFrame(mid, text="DETECTED INFO", padding=6)
        info_frame.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=(6, 0))
        self.info_text = tk.Text(
            info_frame, height=4, width=36, state=tk.DISABLED, bg="#1e1e1e", fg="#d4d4d4"
        )
        self.info_text.pack(fill=tk.BOTH, expand=True)

        port_frame = ttk.LabelFrame(
            self.tab_flash, text="Serial Port, Partial Read & Controls", padding=6
        )
        port_frame.pack(fill=tk.X)

        row1 = ttk.Frame(port_frame)
        row1.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(row1, text="Port:").pack(side=tk.LEFT)
        self.dev_port_cb = ttk.Combobox(
            row1, textvariable=self.dev_port_var, width=20
        )
        self.dev_port_cb.pack(side=tk.LEFT, padx=(4, 10))

        ttk.Label(row1, text="BAUD:").pack(side=tk.LEFT)
        ttk.Combobox(
            row1,
            textvariable=self.baud_var,
            values=BAUD_RATES,
            state="readonly",
            width=10,
        ).pack(side=tk.LEFT, padx=(4, 10))

        ttk.Button(row1, text="Refresh Ports", command=self._refresh_ports).pack(
            side=tk.LEFT, padx=(0, 12)
        )

        ttk.Label(row1, text="Start Addr:").pack(side=tk.LEFT)
        ttk.Entry(row1, textvariable=self.read_start_var, width=10).pack(
            side=tk.LEFT, padx=(4, 8)
        )
        ttk.Label(row1, text="Length:").pack(side=tk.LEFT)
        ttk.Entry(row1, textvariable=self.read_len_var, width=10).pack(
            side=tk.LEFT, padx=(4, 0)
        )

        row2 = ttk.Frame(port_frame)
        row2.pack(fill=tk.X)
        self.start_btn = ttk.Button(row2, text="START", command=self._start_flash)
        self.start_btn.pack(side=tk.LEFT, padx=(0, 4))

        self.stop_btn = ttk.Button(
            row2, text="STOP", command=self._stop_all, state=tk.DISABLED
        )
        self.stop_btn.pack(side=tk.LEFT, padx=(0, 4))

        self.erase_btn = ttk.Button(row2, text="ERASE", command=self._erase_flash)
        self.erase_btn.pack(side=tk.LEFT, padx=(0, 4))

        self.erase_reg_btn = ttk.Button(
            row2, text="ERASE REGION", command=self._erase_region
        )
        self.erase_reg_btn.pack(side=tk.LEFT, padx=(0, 4))

        self.read_btn = ttk.Button(
            row2, text="READ FLASH", command=self._read_flash
        )
        self.read_btn.pack(side=tk.LEFT, padx=(0, 4))

        self.progress = ttk.Progressbar(row2, mode="determinate", maximum=100)
        self.progress.pack(side=tk.RIGHT, fill=tk.X, expand=True, padx=(10, 0))

    def _build_multi_tab(self) -> None:
        top = ttk.Frame(self.tab_multi)
        top.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(top, text="Scan Ports", command=self._refresh_ports).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        self.multi_start_btn = ttk.Button(
            top, text="START MULTI-DOWNLOAD", command=self._start_multi_flash
        )
        self.multi_start_btn.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(top, text="STOP ALL", command=self._stop_all).pack(side=tk.LEFT)

        self.multi_port_cbs: list[ttk.Combobox] = []
        for idx, ch in enumerate(self.multi_channels):
            row = ttk.Frame(self.tab_multi)
            row.pack(fill=tk.X, pady=2)
            ttk.Checkbutton(
                row, text=f"CH{idx + 1}", variable=ch["enabled"], width=6
            ).pack(side=tk.LEFT)
            cb = ttk.Combobox(row, textvariable=ch["port"], width=22)
            cb.pack(side=tk.LEFT, padx=(4, 10))
            self.multi_port_cbs.append(cb)
            pb = ttk.Progressbar(row, mode="determinate", maximum=100, length=240)
            pb.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
            ch["progress"] = pb
            ttk.Label(row, textvariable=ch["status"], width=10).pack(side=tk.RIGHT)

    def _build_info_tab(self) -> None:
        row = ttk.Frame(self.tab_info)
        row.pack(fill=tk.X, pady=6)
        self.chip_info_btn = ttk.Button(
            row, text="CHIP INFO (ID & Status)", command=self._detect_info
        )
        self.chip_info_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.read_efuse_btn = ttk.Button(
            row, text="READ EFUSE", command=self._read_efuse
        )
        self.read_efuse_btn.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(row, text="Save .txt", command=self._save_console_txt).pack(
            side=tk.LEFT
        )

    def _build_security_tab(self) -> None:
        warn = ttk.Label(
            self.tab_sec,
            text="WARNING: eFuse burns are permanent and irreversible. Double-confirmation + OS password required.",
            foreground="#f44747",
        )
        warn.pack(anchor=tk.W, pady=(0, 6))

        # Secure Boot V2
        sb = ttk.LabelFrame(self.tab_sec, text="Secure Boot V2", padding=6)
        sb.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(sb, text="Key (.pem / .bin):").pack(side=tk.LEFT)
        ttk.Entry(sb, textvariable=self.sb_key_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=6
        )
        ttk.Button(
            sb,
            text="...",
            width=3,
            command=lambda: self._browse_file(
                self.sb_key_var, [("Key/Digest", "*.pem *.bin"), ("All", "*.*")]
            ),
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            sb, text="Burn Secure Boot Key", command=self._burn_secure_boot
        ).pack(side=tk.LEFT)

        # Flash Encryption
        fe = ttk.LabelFrame(self.tab_sec, text="Flash Encryption (256-bit AES)", padding=6)
        fe.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(fe, text="AES Key (.bin):").pack(side=tk.LEFT)
        ttk.Entry(fe, textvariable=self.fe_key_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=6
        )
        ttk.Button(
            fe,
            text="...",
            width=3,
            command=lambda: self._browse_file(
                self.fe_key_var, [("Binary", "*.bin"), ("All", "*.*")]
            ),
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(fe, text="Gen Key", command=self._gen_fe_key).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(fe, text="Burn Key", command=self._burn_fe_key).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(
            fe, text="Pre-Encrypt Bins", command=self._pre_encrypt_bins
        ).pack(side=tk.LEFT)

        # Hardware Lockouts & Voltage
        hw = ttk.LabelFrame(
            self.tab_sec, text="Hardware eFuse Lockouts & Flash Voltage", padding=6
        )
        hw.pack(fill=tk.X)
        ttk.Checkbutton(hw, text="jtag_disable", variable=self.efuse_jtag_var).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        ttk.Checkbutton(
            hw, text="dl_encrypt_disable", variable=self.efuse_dl_enc_var
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Checkbutton(
            hw, text="dl_decrypt_disable", variable=self.efuse_dl_dec_var
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Checkbutton(
            hw, text="dl_cache_disable", variable=self.efuse_dl_cache_var
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(hw, text="Burn Lockouts", command=self._burn_lockouts).pack(
            side=tk.LEFT, padx=(0, 12)
        )

        ttk.Combobox(
            hw,
            textvariable=self.flash_volt_var,
            values=["1.8V", "3.3V"],
            state="readonly",
            width=6,
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(hw, text="Set Voltage", command=self._burn_flash_voltage).pack(
            side=tk.LEFT
        )

    def _on_mode_change(self) -> None:
        is_factory = self.mode_var.get() == "Factory"
        self.lock_var.set(is_factory)
        self._apply_lock_state()

    def _set_lock_password(self) -> None:
        pw = simpledialog.askstring(
            "Lock Password", "Set optional lock_setting_password:", show="*"
        )
        if pw is not None:
            self.lock_password_var.set(pw)
            self._log("Updated lock_setting_password.", "ok")

    def _on_lock_toggle(self) -> None:
        if not self.lock_var.get() and self.lock_password_var.get():
            entered = simpledialog.askstring(
                "Unlock Settings", "Enter lock_setting_password:", show="*"
            )
            if entered != self.lock_password_var.get():
                self.lock_var.set(True)
                messagebox.showerror("Denied", "Incorrect lock_setting_password.")
                return
        self._apply_lock_state()

    def _apply_lock_state(self) -> None:
        state = tk.DISABLED if self.lock_var.get() else tk.NORMAL
        ro_state = tk.DISABLED if self.lock_var.get() else "readonly"
        for rw in self.row_widgets:
            rw["chk"].config(state=state)
            rw["ent_path"].config(state=state)
            rw["btn_browse"].config(state=state)
            rw["ent_off"].config(state=state)
        self.speed_cb.config(state=ro_state)
        self.mode_cb.config(state=ro_state)
        self.size_cb.config(state=ro_state)
        self.dnchg_chk.config(state=state)

    def _browse_file(self, var: tk.StringVar, filetypes: list[tuple[str, str]]) -> None:
        chosen = filedialog.askopenfilename(title="Select File", filetypes=filetypes)
        if chosen:
            var.set(chosen)

    def _browse_bin(self, path_var: tk.StringVar) -> None:
        initial = (
            str(self.app_dir / "bin")
            if self.mode_var.get() == "Factory" and (self.app_dir / "bin").is_dir()
            else os.path.expanduser("~")
        )
        chosen = filedialog.askopenfilename(
            title="Select Firmware Binary",
            initialdir=initial,
            filetypes=[("Binary files", "*.bin"), ("All files", "*.*")],
        )
        if not chosen:
            return
        if self.mode_var.get() == "Factory":
            try:
                chosen = os.path.relpath(chosen, self.app_dir)
            except ValueError:
                pass
        path_var.set(chosen)

    def _refresh_ports(self) -> None:
        ports = list_serial_ports()
        self.dev_port_cb["values"] = ports
        if ports and self.dev_port_var.get() not in ports:
            self.dev_port_var.set(ports[0])
        for idx, cb in enumerate(self.multi_port_cbs):
            cb["values"] = ports
            if idx < len(ports) and not self.multi_channels[idx]["port"].get():
                self.multi_channels[idx]["port"].set(ports[idx])
        self._log(f"Detected serial ports: {ports or ['None']}", "info")

    def _get_entries(self) -> list[FirmwareEntry]:
        return [
            FirmwareEntry(
                enabled=rw["enabled"].get(),
                path=rw["path"].get(),
                offset=rw["offset"].get(),
            )
            for rw in self.row_widgets
        ]

    def _calc_crc32(self) -> None:
        try:
            base = self.app_dir if self.mode_var.get() == "Factory" else None
            crc_hex, count = compute_combined_crc32(self._get_entries(), base_dir=base)
            self.crc32_var.set(f"CRC32: {crc_hex}")
            self._log(f"Master CRC32 ({count} files): {crc_hex}", "ok")
        except Exception as exc:
            messagebox.showerror("CRC32 Error", str(exc))

    def _combine_bins(self) -> None:
        out = filedialog.asksaveasfilename(
            title="Save Combined Binary",
            defaultextension=".bin",
            filetypes=[("Binary files", "*.bin")],
            initialfile="combined_firmware.bin",
        )
        if not out:
            return
        try:
            base = self.app_dir if self.mode_var.get() == "Factory" else None
            total, path = combine_bins(self._get_entries(), out, base_dir=base)
            self._log(f"Combined {total} bytes -> {path}", "ok")
            messagebox.showinfo("CombineBin", f"Saved {total} bytes to:\n{path}")
        except Exception as exc:
            self._log(f"CombineBin error: {exc}", "err")
            messagebox.showerror("CombineBin Error", str(exc))

    def _save_profile(self) -> None:
        out = filedialog.asksaveasfilename(
            title="Save Profile",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json")],
            initialfile="esp_flash_profile.json",
        )
        if not out:
            return
        cfg = {
            "chip": self.chip_var.get(),
            "mode": self.mode_var.get(),
            "spi_speed": self.spi_speed_var.get(),
            "spi_mode": self.spi_mode_var.get(),
            "flash_size": self.flash_size_var.get(),
            "do_not_chg_bin": self.do_not_chg_var.get(),
            "baud": self.baud_var.get(),
            "entries": self._get_entries(),
        }
        save_profile(out, cfg)
        self._log(f"Saved profile to {out}", "ok")

    def _load_profile(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Load Profile", filetypes=[("JSON files", "*.json")]
        )
        if not chosen:
            return
        try:
            cfg = load_profile(chosen)
            self.chip_var.set(cfg.get("chip", "ESP32"))
            self.mode_var.set(cfg.get("mode", "Develop"))
            self.spi_speed_var.set(cfg.get("spi_speed", "40MHz"))
            self.spi_mode_var.set(cfg.get("spi_mode", "DIO"))
            self.flash_size_var.set(cfg.get("flash_size", "detect"))
            self.do_not_chg_var.set(bool(cfg.get("do_not_chg_bin", False)))
            self.baud_var.set(str(cfg.get("baud", "460800")))
            entries = cfg.get("entries", [])
            for idx, rw in enumerate(self.row_widgets):
                if idx < len(entries):
                    rw["enabled"].set(entries[idx].enabled)
                    rw["path"].set(entries[idx].path)
                    rw["offset"].set(entries[idx].offset)
            self._on_mode_change()
            self._log(f"Loaded profile from {chosen}", "ok")
        except Exception as exc:
            messagebox.showerror("Load Profile Error", str(exc))

    def _set_running(self, running: bool) -> None:
        state = tk.DISABLED if running else tk.NORMAL
        for btn in (
            self.start_btn,
            self.erase_btn,
            self.erase_reg_btn,
            self.read_btn,
            self.multi_start_btn,
            self.chip_info_btn,
            self.read_efuse_btn,
        ):
            btn.config(state=state)
        self.stop_btn.config(state=tk.NORMAL if running else tk.DISABLED)

    def _start_flash(self) -> None:
        port = self.dev_port_var.get().strip()
        if not port:
            messagebox.showwarning("No Port", "Select a serial port first.")
            return
        base = self.app_dir if self.mode_var.get() == "Factory" else None
        try:
            cmd = build_flash_command(
                chip=self.chip_var.get(),
                port=port,
                baud=self.baud_var.get(),
                entries=self._get_entries(),
                spi_speed=self.spi_speed_var.get(),
                spi_mode=self.spi_mode_var.get(),
                flash_size=self.flash_size_var.get(),
                do_not_chg_bin=self.do_not_chg_var.get(),
                base_dir=base,
            )
        except Exception as exc:
            messagebox.showerror("Configuration Error", str(exc))
            return
        self._run_single_async(cmd)

    def _start_multi_flash(self) -> None:
        base = self.app_dir if self.mode_var.get() == "Factory" else None
        entries = self._get_entries()
        targets = [
            (idx, ch["port"].get().strip())
            for idx, ch in enumerate(self.multi_channels)
            if ch["enabled"].get() and ch["port"].get().strip()
        ]
        if not targets:
            messagebox.showwarning("No Ports", "Enable at least one channel.")
            return
        cmds: list[tuple[int, list[str]]] = []
        try:
            for idx, port in targets:
                cmd = build_flash_command(
                    chip=self.chip_var.get(),
                    port=port,
                    baud=self.baud_var.get(),
                    entries=entries,
                    spi_speed=self.spi_speed_var.get(),
                    spi_mode=self.spi_mode_var.get(),
                    flash_size=self.flash_size_var.get(),
                    do_not_chg_bin=self.do_not_chg_var.get(),
                    base_dir=base,
                )
                cmds.append((idx, cmd))
        except Exception as exc:
            messagebox.showerror("Configuration Error", str(exc))
            return

        self.stop_requested = False
        self._set_running(True)

        def worker() -> None:
            threads = []
            for idx, cmd in cmds:
                self.multi_channels[idx]["status"].set("FLASHING")
                self.after(0, lambda i=idx: self.multi_channels[i]["progress"].configure(value=0))
                t = threading.Thread(
                    target=self._run_esptool_proc,
                    args=(cmd, idx),
                    daemon=True,
                )
                t.start()
                threads.append(t)
            for t in threads:
                t.join()
            self.after(0, lambda: self._set_running(False))

        threading.Thread(target=worker, daemon=True).start()

    def _erase_flash(self) -> None:
        port = self.dev_port_var.get().strip()
        if not port:
            messagebox.showwarning("No Port", "Select a serial port first.")
            return
        if not messagebox.askyesno("Confirm Erase", f"Erase entire flash on {port}?"):
            return
        self._run_single_async(
            build_erase_command(self.chip_var.get(), port, self.baud_var.get())
        )

    def _erase_region(self) -> None:
        port = self.dev_port_var.get().strip()
        if not port:
            messagebox.showwarning("No Port", "Select a serial port first.")
            return
        start = self.read_start_var.get().strip()
        length = self.read_len_var.get().strip()
        try:
            cmd = build_erase_region_command(
                self.chip_var.get(), port, self.baud_var.get(), start, length
            )
        except Exception as exc:
            messagebox.showerror("Erase Region Error", str(exc))
            return
        if not messagebox.askyesno(
            "Confirm Erase Region",
            f"Erase {length} bytes starting at {start} on {port}?",
        ):
            return
        self._run_single_async(cmd)

    def _read_flash(self) -> None:
        port = self.dev_port_var.get().strip()
        if not port:
            messagebox.showwarning("No Port", "Select a serial port first.")
            return
        start = self.read_start_var.get().strip() or "0x0"
        length = self.read_len_var.get().strip() or "ALL"
        out = filedialog.asksaveasfilename(
            title="Save Flash Dump",
            defaultextension=".bin",
            filetypes=[("Binary files", "*.bin")],
            initialfile=f"{self.chip_var.get().lower()}_{start}_{length}.bin",
        )
        if not out:
            return
        try:
            cmd = build_read_flash_command(
                self.chip_var.get(),
                port,
                self.baud_var.get(),
                out,
                flash_size=self.flash_size_var.get(),
                start_addr=start,
                length=length,
            )
        except Exception as exc:
            messagebox.showerror("Read Flash Error", str(exc))
            return
        self._run_single_async(cmd)

    def _detect_info(self) -> None:
        port = self.dev_port_var.get().strip()
        if not port:
            messagebox.showwarning("No Port", "Select a serial port first.")
            return
        cmd1 = build_detect_command(self.chip_var.get(), port, self.baud_var.get())
        cmd2 = build_flash_status_command(self.chip_var.get(), port, self.baud_var.get())
        self.stop_requested = False
        self._set_running(True)

        def worker() -> None:
            self._run_esptool_proc(cmd1, parse_info=True)
            if not self.stop_requested:
                self._run_esptool_proc(cmd2)
            self.after(0, lambda: self._set_running(False))

        threading.Thread(target=worker, daemon=True).start()

    def _read_efuse(self) -> None:
        port = self.dev_port_var.get().strip()
        if not port:
            messagebox.showwarning("No Port", "Select a serial port first.")
            return
        self._run_single_async(build_efuse_summary_command(self.chip_var.get(), port))

    def _save_console_txt(self) -> None:
        out = filedialog.asksaveasfilename(
            title="Save Console Output",
            defaultextension=".txt",
            filetypes=[("Text files", "*.txt")],
            initialfile="efuse_chip_info.txt",
        )
        if not out:
            return
        Path(out).write_text(self.log_box.get("1.0", tk.END), encoding="utf-8")
        self._log(f"Saved console output to {out}", "ok")

    def _confirm_efuse_burn(self, action_desc: str) -> bool:
        """Strict 3-step confirmation: OS user password + typed YES + second typed YES."""
        user = getpass.getuser()
        pw = simpledialog.askstring(
            "OS Password Required",
            f"Irreversible eFuse action:\n{action_desc}\n\nEnter password for {user}:",
            show="*",
        )
        if not pw:
            return False
        check = subprocess.run(
            ["sudo", "-k", "-S", "-v"],
            input=pw + "\n",
            text=True,
            capture_output=True,
        )
        if check.returncode != 0:
            messagebox.showerror("Authentication Failed", "Incorrect OS password.")
            return False

        c1 = simpledialog.askstring(
            "Confirmation 1 of 2",
            f"About to permanently burn eFuse:\n{action_desc}\n\nType YES to continue:",
        )
        if c1 != "YES":
            return False

        c2 = simpledialog.askstring(
            "Final Confirmation (2 of 2)",
            "This CANNOT be undone. Type YES again to burn:",
        )
        return c2 == "YES"

    def _burn_secure_boot(self) -> None:
        port = self.dev_port_var.get().strip()
        key = self.sb_key_var.get().strip()
        if not port or not key:
            messagebox.showwarning("Missing Input", "Select port and Secure Boot key.")
            return
        if not self._confirm_efuse_burn(f"Burn Secure Boot V2 key ({key}) on {port}"):
            return
        self._run_single_async(
            build_burn_key_command(self.chip_var.get(), port, "secure_boot_v2", key)
        )

    def _gen_fe_key(self) -> None:
        out = filedialog.asksaveasfilename(
            title="Save 256-bit AES Key",
            defaultextension=".bin",
            filetypes=[("Binary files", "*.bin")],
            initialfile="flash_encryption_key.bin",
        )
        if not out:
            return
        self.fe_key_var.set(out)
        self._run_single_async(build_generate_key_command(out))

    def _burn_fe_key(self) -> None:
        port = self.dev_port_var.get().strip()
        key = self.fe_key_var.get().strip()
        if not port or not key:
            messagebox.showwarning("Missing Input", "Select port and AES key.")
            return
        if not self._confirm_efuse_burn(f"Burn Flash Encryption key ({key}) on {port}"):
            return
        self._run_single_async(
            build_burn_key_command(self.chip_var.get(), port, "flash_encryption", key)
        )

    def _pre_encrypt_bins(self) -> None:
        key = self.fe_key_var.get().strip()
        if not key:
            messagebox.showwarning("Missing Key", "Select an AES key first.")
            return
        base = self.app_dir if self.mode_var.get() == "Factory" else None
        cmds = []
        for entry in self._get_entries():
            if not entry.enabled or not entry.path.strip():
                continue
            src = Path(entry.path.strip())
            if not src.is_absolute() and base is not None:
                src = base / src
            dst = src.with_name(src.stem + "_encrypted" + src.suffix)
            cmds.append(
                build_encrypt_flash_data_command(key, entry.offset, src, dst)
            )
        if not cmds:
            messagebox.showwarning("No Files", "Enable at least one firmware row.")
            return
        self.stop_requested = False
        self._set_running(True)

        def worker() -> None:
            for cmd in cmds:
                if self.stop_requested:
                    break
                self._run_esptool_proc(cmd)
            self.after(0, lambda: self._set_running(False))

        threading.Thread(target=worker, daemon=True).start()

    def _burn_lockouts(self) -> None:
        port = self.dev_port_var.get().strip()
        if not port:
            messagebox.showwarning("No Port", "Select a serial port first.")
            return
        pairs: list[tuple[str, str]] = []
        if self.efuse_jtag_var.get():
            pairs.append(("JTAG_DISABLE", "1"))
        if self.efuse_dl_enc_var.get():
            pairs.append(("DIS_DOWNLOAD_MANUAL_ENCRYPT", "1"))
        if self.efuse_dl_dec_var.get():
            pairs.append(("DIS_DOWNLOAD_ICACHE", "1"))
        if self.efuse_dl_cache_var.get():
            pairs.append(("DIS_DOWNLOAD_DCACHE", "1"))
        if not pairs:
            messagebox.showwarning("No Selection", "Check at least one eFuse lockout.")
            return
        if not self._confirm_efuse_burn(f"Burn eFuses {pairs} on {port}"):
            return
        self._run_single_async(build_burn_efuse_command(self.chip_var.get(), port, pairs))

    def _burn_flash_voltage(self) -> None:
        port = self.dev_port_var.get().strip()
        volt = self.flash_volt_var.get()
        if not port:
            messagebox.showwarning("No Port", "Select a serial port first.")
            return
        if not self._confirm_efuse_burn(f"Set flash voltage to {volt} on {port}"):
            return
        self._run_single_async(
            build_set_flash_voltage_command(self.chip_var.get(), port, volt)
        )

    def _run_single_async(self, cmd: list[str], parse_info: bool = False) -> None:
        self.stop_requested = False
        self.progress["value"] = 0
        self._set_running(True)

        def worker() -> None:
            self._run_esptool_proc(cmd, parse_info=parse_info)
            self.after(0, lambda: self._set_running(False))

        threading.Thread(target=worker, daemon=True).start()

    def _run_esptool_proc(
        self,
        cmd: list[str],
        channel_idx: int | None = None,
        parse_info: bool = False,
    ) -> None:
        prefix = f"[CH{channel_idx + 1}] " if channel_idx is not None else ""
        self._log(f"{prefix}$ {' '.join(cmd)}", "cmd")
        collected: list[str] = []
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            self.processes.append(proc)
            assert proc.stdout is not None
            for line in proc.stdout:
                if self.stop_requested:
                    proc.terminate()
                    break
                text = line.rstrip()
                collected.append(text)
                self._log(f"{prefix}{text}", "info")
                m = re.search(r"\((\d+)\s*%\)", text)
                if m:
                    pct = int(m.group(1))
                    if channel_idx is not None:
                        pb = self.multi_channels[channel_idx]["progress"]
                        self.after(0, lambda p=pct, bar=pb: bar.configure(value=p))
                    else:
                        self.after(0, lambda p=pct: self.progress.configure(value=p))
            rc = proc.wait()
            if rc == 0 and not self.stop_requested:
                self._log(f"{prefix}Done (exit 0).", "ok")
                if channel_idx is not None:
                    self.multi_channels[channel_idx]["status"].set("PASS")
                    pb = self.multi_channels[channel_idx]["progress"]
                    self.after(0, lambda bar=pb: bar.configure(value=100))
                else:
                    self.after(0, lambda: self.progress.configure(value=100))
            else:
                self._log(f"{prefix}Failed (exit {rc}).", "err")
                if channel_idx is not None:
                    self.multi_channels[channel_idx]["status"].set("FAIL")
            if parse_info:
                self._update_detected_info(collected)
        except Exception as exc:
            self._log(f"{prefix}Error: {exc}", "err")
            if channel_idx is not None:
                self.multi_channels[channel_idx]["status"].set("FAIL")

    def _update_detected_info(self, lines: list[str]) -> None:
        wanted = (
            "Chip is ",
            "Features:",
            "Crystal is ",
            "MAC:",
            "Manufacturer:",
            "Device:",
            "Detected flash size:",
        )
        summary = [ln.strip() for ln in lines if any(w in ln for w in wanted)]
        text = "\n".join(summary) if summary else "No chip/flash info parsed."

        def apply() -> None:
            self.info_text.config(state=tk.NORMAL)
            self.info_text.delete("1.0", tk.END)
            self.info_text.insert(tk.END, text)
            self.info_text.config(state=tk.DISABLED)

        self.after(0, apply)

    def _stop_all(self) -> None:
        self.stop_requested = True
        for proc in self.processes:
            if proc.poll() is None:
                proc.terminate()
        self._log("Stop requested.", "err")

    def _log(self, msg: str, tag: str = "info") -> None:
        self.log_queue.put((msg, tag))

    def _drain_log_queue(self) -> None:
        while not self.log_queue.empty():
            msg, tag = self.log_queue.get_nowait()
            self.log_box.config(state=tk.NORMAL)
            self.log_box.insert(tk.END, msg + "\n", tag)
            self.log_box.see(tk.END)
            self.log_box.config(state=tk.DISABLED)
        self.after(100, self._drain_log_queue)


if __name__ == "__main__":
    app = EspFlashToolApp()
    app.mainloop()
