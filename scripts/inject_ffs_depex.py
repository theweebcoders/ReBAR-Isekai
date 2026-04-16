#!/usr/bin/env python3
"""
Inject the DEPEX-patched NvStrapsReBar.ffs into the stock Z690 HERO BIOS .CAP.

Same injection method as the original inject_ffs.py, but reading the patched
FFS file (40 bytes larger due to added DEPEX section) and writing to a new
output file.
"""

import hashlib
import struct
import sys

CAP_PATH = "/root/bios-work/ROG-MAXIMUS-Z690-HERO-ASUS-4505.CAP"
FFS_PATH = "/root/NvStrapsReBar-depex.ffs"
OUT_PATH = "/root/bios-work/MZ690H-MOD-DEPEX.CAP"

# Same injection offset we used successfully before — 8-byte aligned free space
# in the outer FFS3 wrapper volume at CAP offset 0x011D1000..0x01CC1000.
INJECT_OFFSET = 0x019641B8
FV_END        = 0x01CC1000

def main():
    with open(CAP_PATH, "rb") as f:
        cap = bytearray(f.read())
    print(f"Read CAP: {len(cap)} bytes ({CAP_PATH})")
    print(f"SHA256 (original): {hashlib.sha256(cap).hexdigest()}")

    with open(FFS_PATH, "rb") as f:
        ffs = bytearray(f.read())
    print(f"Read FFS: {len(ffs)} bytes ({FFS_PATH})")

    if ffs[0x12] != 0x07:
        print(f"ERROR: FFS type is 0x{ffs[0x12]:02x}, expected 0x07")
        return 1

    ffs_size = int.from_bytes(ffs[0x14:0x17], "little")
    if ffs_size != len(ffs):
        print(f"ERROR: FFS header size {ffs_size} != file size {len(ffs)}")
        return 1

    if INJECT_OFFSET + len(ffs) > FV_END:
        print(f"ERROR: would overrun volume end (0x{FV_END:X})")
        return 1

    target_area = cap[INJECT_OFFSET:INJECT_OFFSET + len(ffs)]
    if not all(b == 0xFF for b in target_area):
        print(f"ERROR: target not all 0xFF at 0x{INJECT_OFFSET:X}")
        return 1

    print(f"Target at 0x{INJECT_OFFSET:X}: {len(target_area)} bytes, all 0xFF - OK")

    # Erase polarity 1 on the outer FFS3 volume: state 0x07 -> 0xF8
    print(f"Flipping state byte 0x{ffs[0x17]:02x} -> 0xF8")
    ffs[0x17] = 0xF8

    cap[INJECT_OFFSET:INJECT_OFFSET + len(ffs)] = ffs
    print(f"Injected {len(ffs)} bytes at CAP offset 0x{INJECT_OFFSET:X}")

    with open(OUT_PATH, "wb") as f:
        f.write(cap)
    print(f"\nSHA256 (modded): {hashlib.sha256(cap).hexdigest()}")
    print(f"Wrote {OUT_PATH}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
