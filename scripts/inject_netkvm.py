#!/opt/homebrew/bin/python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Inject Red Hat's WHQL-signed NetKVM (VirtIO Ethernet, Windows 11 ARM64) driver into
work/windows11_lite.img, offline, with DISM /Add-Driver from a throwaway WinPE.

The README/THIRD_PARTY_NOTICES say provisioning injects NetKVM, but the upstream
scripts contain no such step, so Windows boots with no network adapter driver.

Driver source: virtio-win ISO (https://fedorapeople.org/groups/virt/virtio-win/), path
NetKVM/w11/ARM64. Its INF matches the emulator's adapter, PCI\\VEN_1AF4&DEV_1000 (devices/virtio_net.c).

Flow (same machinery as optimize_windows_lite.py):
  1. Build a small FAT32 WinPE disk (_opt_pe.img) whose boot.wim contains startnet.cmd +
     X:\\drivers\\NetKVM\\*.
  2. Hide the Windows disk's ESP \\EFI as \\EFI_HOLD so firmware boots the WinPE disk instead.
  3. WinPE finds the Windows volume, runs DISM /Add-Driver, logs to <ESP>\\EFI_HOLD\\netkvm.log,
     and shuts down.
  4. Restore \\EFI and check the log for DISM success.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import optimize_windows_lite as opt  # reuse run(), toggle_efi_boot_folder(), run_winpe_optimizer()
from winsrc import WinSource

ROOT = opt.ROOT
WORK = opt.WORK
VIRTIO_ISO = Path(os.environ.get("VIRTIO_ISO", WORK / "downloads" / "virtio-win.iso"))
DRIVER_SUBDIR = "NetKVM/w11/ARM64"

STARTNET_CMD = r"""@echo off
setlocal EnableDelayedExpansion
wpeinit
(
  echo automount enable
  echo select volume 0
  echo assign noerr
  echo select volume 1
  echo assign noerr
  echo select volume 2
  echo assign noerr
  echo select volume 3
  echo assign noerr
  echo select volume 4
  echo assign noerr
  echo list volume
) > X:\mount.txt
diskpart /s X:\mount.txt > X:\mount.log 2>&1

set "ESPDRV="
for %%E in (C D E F G H I J K L M N O P Q R S T U V W Y Z) do (
    if exist "%%E:\EFI_HOLD\Microsoft\Boot\bootmgfw.efi" set "ESPDRV=%%E:"
)
set "LOGFILE=X:\netkvm.log"
if not "%ESPDRV%"=="" set "LOGFILE=%ESPDRV%\EFI_HOLD\netkvm.log"

set "WINDRV="
for %%D in (C D E F G H I J K L M N O P Q R S T U V W Y Z) do (
    if exist "%%D:\Windows\System32\ntoskrnl.exe" set "WINDRV=%%D:"
)
echo [NETKVM] ESP=%ESPDRV% WINDOWS=%WINDRV% > "%LOGFILE%"
type X:\mount.log >> "%LOGFILE%"
if "%WINDRV%"=="" (
    echo [NETKVM] ERROR: no Windows volume found >> "%LOGFILE%"
    wpeutil shutdown
    goto :eof
)

rem --- 1) DISM offline add. WinPE's own DISM (26100) can't service a newer image (0x80004002 on
rem        build 26300), so use the target image's own, matching-version Dism.exe first.
set "TDISM=%WINDRV%\Windows\System32\Dism.exe"
echo [NETKVM] target-image DISM /Add-Driver >> "%LOGFILE%"
"%TDISM%" /Image:%WINDRV%\ /Add-Driver /Driver:X:\drivers\NetKVM /Recurse >> "%LOGFILE%" 2>&1
set "D2=!ERRORLEVEL!"
echo [NETKVM] DISM_TARGET_EXIT=!D2! >> "%LOGFILE%"
if not "!D2!"=="0" (
    echo [NETKVM] WinPE DISM /Add-Driver >> "%LOGFILE%"
    dism /Image:%WINDRV%\ /Add-Driver /Driver:X:\drivers\NetKVM /Recurse >> "%LOGFILE%" 2>&1
    echo [NETKVM] DISM_WINPE_EXIT=!ERRORLEVEL! >> "%LOGFILE%"
)

rem --- 2) Fallback that needs no DISM: copy the driver into the image, add it to the PnP driver
rem        search path (DevicePath) so the NIC installs as new hardware on next boot, and queue a
rem        one-time elevated pnputil install at the next (auto)logon of the admin account.
xcopy /e /i /y X:\drivers\NetKVM "%WINDRV%\Drivers\NetKVM" >> "%LOGFILE%" 2>&1
echo [NETKVM] COPY_EXIT=!ERRORLEVEL! >> "%LOGFILE%"
reg load HKLM\OFFSOFT "%WINDRV%\Windows\System32\config\SOFTWARE" >> "%LOGFILE%" 2>&1
set "DP=%%SystemRoot%%\inf"
for /f "tokens=2,*" %%a in ('reg query "HKLM\OFFSOFT\Microsoft\Windows\CurrentVersion" /v DevicePath 2^>nul ^| find /i "DevicePath"') do set "DP=%%b"
reg add "HKLM\OFFSOFT\Microsoft\Windows\CurrentVersion" /v DevicePath /t REG_EXPAND_SZ /d "!DP!;%%SystemDrive%%\Drivers\NetKVM" /f >> "%LOGFILE%" 2>&1
echo [NETKVM] DEVICEPATH_EXIT=!ERRORLEVEL! >> "%LOGFILE%"
reg add "HKLM\OFFSOFT\Microsoft\Windows\CurrentVersion\RunOnce" /v NetKVM /t REG_SZ /d "pnputil.exe /add-driver C:\Drivers\NetKVM\netkvm.inf /install" /f >> "%LOGFILE%" 2>&1
echo [NETKVM] RUNONCE_EXIT=!ERRORLEVEL! >> "%LOGFILE%"
reg query "HKLM\OFFSOFT\Microsoft\Windows\CurrentVersion" /v DevicePath >> "%LOGFILE%" 2>&1
reg unload HKLM\OFFSOFT >> "%LOGFILE%" 2>&1
dir "%WINDRV%\Drivers\NetKVM" >> "%LOGFILE%" 2>&1
echo [NETKVM] DONE >> "%LOGFILE%"
wpeutil shutdown
goto :eof
"""


def stage_driver(dest: Path) -> None:
    out = subprocess.check_output(["hdiutil", "attach", "-readonly", "-nobrowse", str(VIRTIO_ISO)], text=True)
    mp = Path([l.split("\t")[-1].strip() for l in out.splitlines() if "/Volumes/" in l][-1])
    try:
        src = mp / DRIVER_SUBDIR
        if not (src / "netkvm.inf").exists():
            raise SystemExit(f"{DRIVER_SUBDIR}/netkvm.inf not found in {VIRTIO_ISO}")
        dest.mkdir(parents=True, exist_ok=True)
        for f in src.iterdir():                      # skip the large .pdb debug symbols
            if f.suffix.lower() != ".pdb":
                shutil.copy2(f, dest / f.name)
        subprocess.run(["chmod", "-R", "u+w", str(dest)], check=True)
    finally:
        subprocess.run(["hdiutil", "detach", str(mp)], check=False)


def build_pe() -> None:
    pe = opt.PE_IMG
    pe.unlink(missing_ok=True)
    with open(pe, "wb") as f:
        f.truncate(2200 * 1024 * 1024)   # same as optimize_windows_lite: uncompressed WinPE needs >1.2 GB
    out = subprocess.check_output(
        ["hdiutil", "attach", "-imagekey", "diskimage-class=CRawDiskImage", "-nomount", str(pe)], text=True)
    whole = out.strip().splitlines()[0].split()[0]
    stage = WORK / "_stage_netkvm_pe"
    try:
        opt.run(["diskutil", "partitionDisk", whole, "GPT", "MS-DOS", "OPTPE", "R"])
        root = Path("/Volumes/OPTPE")
        shutil.rmtree(stage, ignore_errors=True)
        opt.SRC.extract_boot_files(stage / "media")
        for item in (stage / "media").iterdir():
            (shutil.copytree if item.is_dir() else shutil.copy2)(item, root / item.name)
        boot_wim = root / "sources" / "boot.wim"
        boot_wim.parent.mkdir(parents=True, exist_ok=True)
        opt.SRC.export_winpe(boot_wim, "none")

        drv = stage / "NetKVM"
        stage_driver(drv)
        snet = stage / "startnet.cmd"
        snet.write_bytes(STARTNET_CMD.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii"))
        cmds = [f"add '{snet}' '/Windows/System32/startnet.cmd'"]
        cmds += [f"add '{f}' '/drivers/NetKVM/{f.name}'" for f in sorted(drv.iterdir())]
        opt.run([opt.WIMLIB if hasattr(opt, "WIMLIB") else "/opt/homebrew/bin/wimlib-imagex",
                 "update", boot_wim, "1"], input=("\n".join(cmds) + "\n").encode())
    finally:
        subprocess.run(["hdiutil", "detach", whole], check=False)
        if stage.exists():
            subprocess.run(["chmod", "-R", "u+w", str(stage)], check=False)
            shutil.rmtree(stage, ignore_errors=True)


def read_log() -> str:
    out = subprocess.check_output(
        ["hdiutil", "attach", "-readonly", "-imagekey", "diskimage-class=CRawDiskImage", "-nomount",
         str(opt.LITE_IMG)], text=True)
    whole = out.strip().splitlines()[0].split()[0]
    try:
        subprocess.run(["diskutil", "mount", "readOnly", "-mountOptions", "nobrowse", f"{whole}s1"],
                       check=True, capture_output=True)
        mp = Path(subprocess.check_output(["diskutil", "info", f"{whole}s1"], text=True)
                  .split("Mount Point:")[1].splitlines()[0].strip())
        log = mp / "EFI" / "netkvm.log"
        return log.read_bytes().decode("utf-8", "replace").replace("\r", "") if log.exists() else ""
    finally:
        subprocess.run(["hdiutil", "detach", whole], check=False, capture_output=True)


def main() -> None:
    if not opt.LITE_IMG.exists():
        sys.exit(f"Missing {opt.LITE_IMG} (run optimize_windows_lite.py first)")
    if not VIRTIO_ISO.exists():
        sys.exit(f"Missing {VIRTIO_ISO}: download https://fedorapeople.org/groups/virt/virtio-win/"
                 "direct-downloads/stable-virtio/virtio-win.iso")
    opt.SRC = WinSource(WORK, opt.ESD)
    build_pe()
    opt.toggle_efi_boot_folder(opt.LITE_IMG, hide=True)
    try:
        opt.run_winpe_optimizer()   # boots --disk LITE_IMG --disk1 PE_IMG, waits for shutdown
    finally:
        opt.toggle_efi_boot_folder(opt.LITE_IMG, hide=False)
        opt.PE_IMG.unlink(missing_ok=True)
        opt.PE_VARS.unlink(missing_ok=True)

    log = read_log()
    (WORK / "netkvm_guest.log").write_text(log)
    keep = [l for l in log.splitlines() if l.startswith("[NETKVM]") or "Error" in l or "DevicePath" in l
            or "netkvm" in l.lower() or "successfully" in l.lower()]
    print("----- netkvm.log (key lines; full copy in work/netkvm_guest.log) -----\n" + "\n".join(keep), flush=True)
    dism_ok = "DISM_TARGET_EXIT=0" in log or "DISM_WINPE_EXIT=0" in log
    fallback_ok = all(s in log for s in ("COPY_EXIT=0", "DEVICEPATH_EXIT=0", "RUNONCE_EXIT=0"))
    if dism_ok:
        print("SUCCESS: NetKVM added to the driver store by DISM (fallback also staged)", flush=True)
    elif fallback_ok:
        print("PARTIAL: DISM failed, but the driver is staged in C:\\Drivers\\NetKVM with DevicePath + "
              "RunOnce pnputil; Windows installs it on the next boot/logon", flush=True)
    else:
        sys.exit("NetKVM injection did NOT succeed; see the log above")


if __name__ == "__main__":
    main()
