#!/usr/bin/env python3
"""
Complete NvStrapsReBar EFI variable writer — equivalent to the Windows
NvStrapsReBar.exe's populateBridgeAndGpuConfig + save flow.

The shipped Linux port (nvstraps_configure.py) only writes GPUSelector
entries. The driver requires gpuConfig and bridgeConfig to be populated
too, otherwise NvStraps_Setup() bails with StatusVar_NoGpuConfig.

This script scans /sys/bus/pci for the configured GPU, finds its upstream
bridge, and writes the full struct (selectors + configs + bridges) to the
EFI variable.
"""

import argparse
import os
import struct
import subprocess
import sys

VAR_NAME = "NvStrapsReBar"
VAR_GUID = "e3ee4a27-e2a2-4435-bba3-184ccad935a8"
EFIVARFS_PATH = f"/sys/firmware/efi/efivars/{VAR_NAME}-{VAR_GUID}"

EFI_ATTRS = 0x07  # NV + BS + RT

# nPciBarSize special values
TARGET_PCI_BAR_SIZE_DISABLED        = 0
TARGET_PCI_BAR_SIZE_MAX             = 32
TARGET_PCI_BAR_SIZE_GPU_ONLY        = 64
TARGET_PCI_BAR_SIZE_GPU_STRAPS_ONLY = 65

# BarSizeSelector values (from DeviceRegistry)
BAR_SELECTOR = {
    "64M": 0, "128M": 1, "256M": 2, "512M": 3,
    "1G": 4, "2G": 5, "4G": 6, "8G": 7,
    "16G": 8, "32G": 9, "64G": 10,
}


def pack_devfn(device: int, function: int) -> int:
    """Pack device (5 bits) and function (3 bits) into one byte, per
    NvStrapsConfig.c: ((device << 3) & 0xF8) | (function & 0x07)."""
    return ((device << 3) & 0xF8) | (function & 0x07)


def pack_gpu_selector(device_id, subsys_ven, subsys_dev,
                      bus, device, function, bar_size_sel, override_mask=0):
    """10 bytes: u16 devID | u16 svID | u16 sdID | u8 bus | u8 packed_devfn
                 | u8 barSizeSelector | u8 overrideBarSizeMask"""
    return struct.pack(
        "<HHHBBBB",
        device_id & 0xFFFF,
        subsys_ven & 0xFFFF,
        subsys_dev & 0xFFFF,
        bus & 0xFF,
        pack_devfn(device, function),
        bar_size_sel & 0xFF,
        override_mask & 0xFF,
    )


def pack_gpu_config(device_id, subsys_ven, subsys_dev,
                    bus, device, function, bar0_base, bar0_top):
    """24 bytes: u16 devID | u16 svID | u16 sdID | u8 bus | u8 packed_devfn
                 | u64 bar0.base | u64 bar0.top (both inclusive)"""
    return struct.pack(
        "<HHHBBQQ",
        device_id & 0xFFFF,
        subsys_ven & 0xFFFF,
        subsys_dev & 0xFFFF,
        bus & 0xFF,
        pack_devfn(device, function),
        bar0_base & 0xFFFFFFFFFFFFFFFF,
        bar0_top & 0xFFFFFFFFFFFFFFFF,
    )


def pack_bridge_config(vendor_id, device_id, bridge_bus, bridge_device,
                       bridge_function, bridge_secondary_bus):
    """7 bytes: u16 vID | u16 dID | u8 bridgeBus | u8 packed_devfn
                | u8 bridgeSecondaryBus"""
    return struct.pack(
        "<HHBBB",
        vendor_id & 0xFFFF,
        device_id & 0xFFFF,
        bridge_bus & 0xFF,
        pack_devfn(bridge_device, bridge_function),
        bridge_secondary_bus & 0xFF,
    )


def read_hex(path):
    with open(path) as f:
        return int(f.read().strip(), 16)


def read_resource(path):
    """Return list of (base, end_inclusive, flags) from sysfs resource file."""
    with open(path) as f:
        lines = f.read().strip().split("\n")
    out = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 3:
            base = int(parts[0], 16)
            end = int(parts[1], 16)
            flags = int(parts[2], 16)
            out.append((base, end, flags))
    return out


def scan_pci_device(bdf):
    """Read sysfs data for a PCI device (format "0000:01:00.0") and
    return a dict with IDs, bars, and parent bridge BDF."""
    dev_path = f"/sys/bus/pci/devices/{bdf}"
    if not os.path.isdir(dev_path):
        raise RuntimeError(f"Device {bdf} not found")

    data = {
        "bdf": bdf,
        "vendor": read_hex(f"{dev_path}/vendor"),
        "device": read_hex(f"{dev_path}/device"),
        "subsys_vendor": read_hex(f"{dev_path}/subsystem_vendor"),
        "subsys_device": read_hex(f"{dev_path}/subsystem_device"),
        "class": read_hex(f"{dev_path}/class"),
        "resources": read_resource(f"{dev_path}/resource"),
    }

    # Parse bdf
    parts = bdf.split(":")
    data["domain"] = int(parts[0], 16)
    data["bus"] = int(parts[1], 16)
    dev_fn = parts[2].split(".")
    data["pci_device"] = int(dev_fn[0], 16)
    data["pci_function"] = int(dev_fn[1], 16)

    # Find parent bridge via symlink
    link = os.readlink(dev_path)
    # Link looks like ../../../devices/pci0000:00/0000:00:01.0/0000:01:00.0
    # Parent directory gives us the bridge
    path_parts = link.split("/")
    if len(path_parts) >= 2:
        parent_bdf = path_parts[-2]
        if parent_bdf.startswith("0000:") and parent_bdf != bdf:
            data["parent_bdf"] = parent_bdf
        else:
            data["parent_bdf"] = None
    else:
        data["parent_bdf"] = None

    return data


def validate_bar0(base, end_inclusive, flags):
    """Per Windows tool: not 64-bit, at least 16-byte aligned, naturally
    aligned to size. BAR flags bit 0x04 indicates 64-bit."""
    if flags & 0x04:
        raise RuntimeError(f"BAR0 is 64-bit (flags 0x{flags:x}); not supported")
    if base & 0xF:
        raise RuntimeError(f"BAR0 base 0x{base:x} not 16-byte aligned")
    size = end_inclusive - base + 1
    if base % size != 0:
        raise RuntimeError(f"BAR0 base 0x{base:x} not naturally aligned to "
                            f"size 0x{size:x}")


def build_payload(bar_size_mode, global_enable,
                  selectors, configs, bridges):
    buf = bytearray()
    # Header
    buf += struct.pack("<B", bar_size_mode)
    buf += struct.pack("<H", global_enable & 0x0003)
    buf += struct.pack("<Q", 0)  # nSetupVarCRC — driver populates on first boot

    # Selectors
    buf += struct.pack("<B", len(selectors))
    for s in selectors:
        buf += s
        assert len(s) == 10

    # Configs
    buf += struct.pack("<B", len(configs))
    for c in configs:
        buf += c
        assert len(c) == 24

    # Bridges
    buf += struct.pack("<B", len(bridges))
    for b in bridges:
        buf += b
        assert len(b) == 7

    return bytes(buf)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--bdf", default="0000:01:00.0",
                   help="PCI BDF of the GPU to configure")
    p.add_argument("--bar-size", choices=list(BAR_SELECTOR), default="8G")
    p.add_argument("--pci-bar-mode",
                   choices=["straps-only", "gpu-only", "max", "disabled"],
                   default="straps-only")
    p.add_argument("--write", action="store_true",
                   help="Actually write to efivarfs (requires root)")
    p.add_argument("--dry-run", action="store_true",
                   help="Print what would be written without writing")
    args = p.parse_args()

    print(f"Scanning PCI device {args.bdf}...")
    gpu = scan_pci_device(args.bdf)
    print(f"  vendor=0x{gpu['vendor']:04x}, device=0x{gpu['device']:04x}")
    print(f"  subsys=0x{gpu['subsys_vendor']:04x}:0x{gpu['subsys_device']:04x}")
    print(f"  class=0x{gpu['class']:06x}")
    print(f"  location: bus=0x{gpu['bus']:02x}, dev={gpu['pci_device']}, fn={gpu['pci_function']}")

    bar0 = gpu["resources"][0]
    print(f"  BAR0: base=0x{bar0[0]:x}, end(inclusive)=0x{bar0[1]:x}, "
          f"flags=0x{bar0[2]:x}, size=0x{bar0[1]-bar0[0]+1:x}")
    validate_bar0(*bar0)

    # Verify this is a VGA device
    if (gpu["class"] >> 16) != 0x03:
        print(f"  WARNING: class 0x{gpu['class']:06x} is not VGA (0x03xxxx)")

    # Find parent bridge
    parent_bdf = gpu["parent_bdf"]
    if not parent_bdf:
        raise RuntimeError("No parent bridge found")
    print(f"\nScanning upstream bridge {parent_bdf}...")
    bridge = scan_pci_device(parent_bdf)
    print(f"  vendor=0x{bridge['vendor']:04x}, device=0x{bridge['device']:04x}")
    print(f"  class=0x{bridge['class']:06x}")
    print(f"  location: bus=0x{bridge['bus']:02x}, dev={bridge['pci_device']}, fn={bridge['pci_function']}")

    # Verify bridge
    if (bridge["class"] >> 16) != 0x06 or ((bridge["class"] >> 8) & 0xFF) != 0x04:
        print(f"  WARNING: class 0x{bridge['class']:06x} is not PCI bridge (0x0604xx)")

    # Build struct
    bar_size_mode = {
        "straps-only": TARGET_PCI_BAR_SIZE_GPU_STRAPS_ONLY,
        "gpu-only":    TARGET_PCI_BAR_SIZE_GPU_ONLY,
        "max":         TARGET_PCI_BAR_SIZE_MAX,
        "disabled":    TARGET_PCI_BAR_SIZE_DISABLED,
    }[args.pci_bar_mode]

    bar_sel = BAR_SELECTOR[args.bar_size]

    selector = pack_gpu_selector(
        gpu["device"], gpu["subsys_vendor"], gpu["subsys_device"],
        0xFF, 0x1F, 0x07,  # any bus/dev/fn (0x1F = 5-bit max, 0x07 = 3-bit max)
        bar_sel, 0x00,
    )

    config = pack_gpu_config(
        gpu["device"], gpu["subsys_vendor"], gpu["subsys_device"],
        gpu["bus"], gpu["pci_device"], gpu["pci_function"],
        bar0[0], bar0[1],  # BAR0 base, top(inclusive)
    )

    bridge_config = pack_bridge_config(
        bridge["vendor"], bridge["device"],
        bridge["bus"], bridge["pci_device"], bridge["pci_function"],
        gpu["bus"],  # secondary bus = bus the GPU lives on
    )

    payload = build_payload(
        bar_size_mode=bar_size_mode,
        global_enable=1,
        selectors=[selector],
        configs=[config],
        bridges=[bridge_config],
    )

    blob = struct.pack("<I", EFI_ATTRS) + payload

    print(f"\nPayload: {len(payload)} bytes ({len(blob)} bytes with EFI attr prefix)")
    print("Hex dump:")
    for i in range(0, len(blob), 16):
        chunk = blob[i:i+16]
        print(f"  {i:04x}  " + " ".join(f"{b:02x}" for b in chunk))

    if args.dry_run:
        return 0

    if args.write:
        if os.geteuid() != 0:
            print("ERROR: --write requires root", file=sys.stderr)
            return 1

        if os.path.exists(EFIVARFS_PATH):
            subprocess.run(["chattr", "-i", EFIVARFS_PATH], check=False)

        fd = os.open(EFIVARFS_PATH, os.O_WRONLY | os.O_CREAT, 0o644)
        try:
            n = os.write(fd, blob)
            if n != len(blob):
                print(f"ERROR: short write {n}/{len(blob)}", file=sys.stderr)
                return 1
        finally:
            os.close(fd)

        print(f"\nWrote {len(blob)} bytes to {EFIVARFS_PATH}")
        print("Reboot for the DXE driver to pick up the new config.")
    else:
        print("\n(no --write flag, not actually writing)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
