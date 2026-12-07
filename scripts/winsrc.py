# SPDX-License-Identifier: GPL-2.0-or-later
"""Windows install-media abstraction for the provisioning scripts.

The provisioning scripts read everything from Microsoft's retail ESD
(work/downloads/Win11_24H2_ARM64_en-us.esd), where:
    image 1 = setup media files (efi/, boot/, bootmgr.efi, ...)
    image 2 = plain Microsoft Windows PE (becomes boot.wim, runs startnet.cmd)
    image 6 = Windows 11 Pro

A regular Microsoft ISO (e.g. Windows11_Client_arm64_en-us_26300_9457.iso) holds the same pieces
as plain files instead:
    <iso>/efi, <iso>/boot, <iso>/bootmgr.efi    -> setup media files
    <iso>/sources/boot.wim "Microsoft Windows PE (arm64)" -> plain WinPE (image 1; image 2 is Setup)
    <iso>/sources/install.wim "Windows 11 Pro"  -> found by name (image 3 on the consumer ISO)

Source selection: $WINIOS_ISO, else the ESD if present, else the first *.iso in work/downloads/.
"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import subprocess
from pathlib import Path

WIMLIB = "/opt/homebrew/bin/wimlib-imagex"
EDITION = os.environ.get("WINIOS_EDITION", "Windows 11 Pro")


def _run(cmd, **kwargs):
    print(f"+ {' '.join(str(c) for c in cmd)}", flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kwargs)


class WinSource:
    def __init__(self, work: Path, esd: Path):
        iso_env = os.environ.get("WINIOS_ISO")
        isos = sorted((work / "downloads").glob("*.iso")) if (work / "downloads").is_dir() else []
        if iso_env:
            self.kind, self.path = "iso", Path(iso_env).expanduser()
        elif esd.exists():
            self.kind, self.path = "esd", esd
        elif isos:
            self.kind, self.path = "iso", isos[0]
        else:
            raise SystemExit(f"Missing Windows media: put the ESD at {esd} or an ARM64 .iso in {work / 'downloads'}")
        if not self.path.exists():
            raise SystemExit(f"Missing Windows media: {self.path}")
        self._mount = None
        print(f"[winsrc] using {self.kind.upper()}: {self.path}", flush=True)

    # ---- ISO mount (read-only, hidden from Finder, detached automatically on exit) ----
    @property
    def mount(self) -> Path:
        if self._mount is None:
            out = subprocess.check_output(
                ["hdiutil", "attach", "-readonly", "-nobrowse", str(self.path.resolve())], text=True)
            mp = [line.split("\t")[-1].strip() for line in out.splitlines() if "/Volumes/" in line]
            if not mp:
                raise RuntimeError(f"hdiutil attach gave no mount point for {self.path}:\n{out}")
            self._mount = Path(mp[-1])
            atexit.register(lambda: subprocess.run(["hdiutil", "detach", str(self._mount)], check=False))
            print(f"[winsrc] ISO mounted at {self._mount}", flush=True)
        return self._mount

    # ---- the three pieces the scripts need ----
    def extract_boot_files(self, dest: Path) -> None:
        """efi/, boot/ and bootmgr.efi (UEFI boot files for the FAT32 WinPE partition)."""
        dest.mkdir(parents=True, exist_ok=True)
        if self.kind == "esd":
            _run([WIMLIB, "extract", self.path, "1", "/efi", "/boot", "/bootmgr.efi", f"--dest-dir={dest}"])
            return
        for name in ("efi", "boot"):
            shutil.copytree(self.mount / name, dest / name, dirs_exist_ok=True)
        shutil.copy2(self.mount / "bootmgr.efi", dest / "bootmgr.efi")
        # ISO files are read-only (r-x dirs, r-- files) and copy2/copytree keep that, which makes the
        # staging dir undeletable (the scripts' rmtree(ignore_errors=True) then fails silently).
        subprocess.run(["chmod", "-R", "u+w", str(dest)], check=True)

    def export_winpe(self, dest_wim: Path, compress: str = "LZX") -> None:
        """Plain WinPE (not Windows Setup) as a bootable single-image boot.wim.

        Must be the plain "Microsoft Windows PE" image: it runs our startnet.cmd. The "Windows Setup"
        image ignores startnet.cmd and launches interactive Setup instead (it stops
        at "Install driver to show hardware"). ESD image 2 is plain WinPE; in an ISO's boot.wim plain
        WinPE is image 1 and Setup is image 2, so the ISO case looks it up by name.
        """
        if self.kind == "esd":
            src, idx = self.path, "2"
        else:
            src = self.mount / "sources" / "boot.wim"
            idx = self._index_by_name(src, "Microsoft Windows PE (arm64)")
        _run([WIMLIB, "export", src, idx, dest_wim, f"--compress={compress}", "--boot"])

    def export_install(self, dest_wim: Path) -> None:
        """The chosen edition (default Windows 11 Pro) as an unsplit install.wim."""
        if self.kind == "esd":
            src, idx = self.path, "6"
        else:
            src = self.mount / "sources" / "install.wim"
            idx = self._index_by_name(src, EDITION)
        _run([WIMLIB, "export", src, idx, dest_wim, "--compress=LZX"])

    @staticmethod
    def _index_by_name(wim: Path, name: str) -> str:
        info = subprocess.check_output([WIMLIB, "info", str(wim)], text=True)
        for block in info.split("\n\n"):
            idx = re.search(r"^Index:\s+(\d+)", block, re.M)
            nm = re.search(r"^Name:\s+(.+)$", block, re.M)
            if idx and nm and nm.group(1).strip() == name:
                print(f"[winsrc] {name} is image {idx.group(1)} in {wim.name}", flush=True)
                return idx.group(1)
        raise SystemExit(f"No image named {name!r} in {wim} (set WINIOS_EDITION)")
