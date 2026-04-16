#!/usr/bin/env python3
"""Verify the LZMA-surgery modded CAP by decompressing and re-parsing."""

import lzma
import sys
sys.path.insert(0, "/root")
from find_replacement_target import walk_fv

CAP_PATH = "/root/bios-work/MZ690H-MOD-INNER.CAP"
LZMA_OFFSET = 0x011D10A8
INNER_FFS_END = 0x011D1078 + 0x6C42E4

with open(CAP_PATH, "rb") as f:
    cap = f.read()
compressed = cap[LZMA_OFFSET:INNER_FFS_END]

# Strip trailing 0xFF to get just the LZMA data
# (Python's lzma will ignore trailing junk)
dec = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
decompressed = dec.decompress(compressed)
print(f"Decompressed modded inner DXE: {len(decompressed)} bytes")

# Walk FFS files
files = list(walk_fv(decompressed))
print(f"Walked {len(files)} files total")

# Find our NvStrapsReBar
TARGET_NAME_GUID = "9007d190fabb4b40873b5bdb3ada3c56"
found = False
for f in files:
    if f["name_guid"] == TARGET_NAME_GUID:
        found = True
        print(f"\n*** NvStrapsReBar found in inner DXE volume ***")
        print(f"  offset: 0x{f['offset']:x}")
        print(f"  size:   {f['size']}")
        print(f"  type:   0x{f['type']:02x}")
        print(f"  state:  0x{f['state']:02x}")
        print(f"  name:   {f['ui_name']!r}")

if not found:
    print(f"\n*** NvStrapsReBar NOT found — surgery FAILED ***")
    sys.exit(1)

# Confirm RamDiskDxe is gone
ramdisk_found = any(f["ui_name"] == "RamDiskDxe" for f in files)
print(f"\nRamDiskDxe present in modded volume: {ramdisk_found}  (should be False)")

# Quick sanity: walk didn't crash, total files is near original 540
print(f"Total DXE_DRIVER files in modded volume: {sum(1 for f in files if f['type'] == 0x07)}")
print(f"Total files (excluding PAD): {len(files)}")
# We added 1 file (NvStrapsReBar) and added 1 PAD (which walker skips)
# We removed 1 file (RamDiskDxe). So net file count should be unchanged.
