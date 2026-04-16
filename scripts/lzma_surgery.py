#!/usr/bin/env python3
"""
LZMA surgery: replace RamDiskDxe inside the inner compressed DXE volume
with our DEPEX-patched NvStrapsReBar FFS, followed by a PAD file filling
the remaining slot, then recompress the inner DXE volume and splice the
new LZMA blob back into the BIOS .CAP file.

Target replacement: RamDiskDxe at decompressed-data offset 0x105d678,
original size 28522, slot size 28528 (to next 8-aligned boundary).
"""

import hashlib
import lzma
import struct
import sys

CAP_IN   = "/root/bios-work/ROG-MAXIMUS-Z690-HERO-ASUS-4505.CAP"
CAP_OUT  = "/root/bios-work/MZ690H-MOD-INNER.CAP"
FFS_PATH = "/root/NvStrapsReBar-depex.ffs"

# Inner compressed blob location in CAP
LZMA_OFFSET = 0x011D10A8
# Length of compressed blob = full FFS minus headers; will figure from original.
INNER_FFS_OFFSET = 0x011D1078  # FV_IMAGE FFS file in outer wrapper
INNER_FFS_END    = 0x011D1078 + 0x6C42E4

# Target replacement in decompressed FV
TARGET_OFFSET = 0x105d678        # RamDiskDxe
TARGET_END_ALIGNED = 0x10645e8   # next 8-aligned offset (slot end)

# Inner FV uses erase polarity 1 — state 0x07 → 0xF8 on insertion


def build_pad_file(total_size: int) -> bytes:
    """Construct a valid FFS_PAD file of exactly total_size bytes.
    Header 24 bytes + (total_size - 24) bytes of 0xFF content."""
    assert total_size >= 24
    assert total_size <= 0xFFFFFF

    buf = bytearray(24)
    # Name GUID: all 0xFF
    for i in range(0x10):
        buf[i] = 0xFF
    # HeaderChecksum at 0x10: computed below
    # FileChecksum at 0x11: 0xAA (no CHECKSUM attr)
    buf[0x11] = 0xAA
    # Type at 0x12: 0xF0 (EFI_FV_FILETYPE_FFS_PAD)
    buf[0x12] = 0xF0
    # Attributes at 0x13: 0x00
    buf[0x13] = 0x00
    # Size at 0x14-0x16 (3 bytes LE)
    buf[0x14:0x17] = total_size.to_bytes(3, "little")
    # State at 0x17: 0xF8 for erase polarity 1
    buf[0x17] = 0xF8

    # Compute HeaderChecksum: sum of bytes 0x00..0x17 EXCLUDING 0x10, 0x11, 0x17 mod 256
    s = 0
    for i in range(24):
        if i in (0x10, 0x11, 0x17):
            continue
        s = (s + buf[i]) & 0xFF
    buf[0x10] = (0x100 - s) & 0xFF

    # Content: all 0xFF
    content = bytes([0xFF] * (total_size - 24))
    return bytes(buf) + content


def main():
    # Load CAP
    with open(CAP_IN, "rb") as f:
        cap = bytearray(f.read())
    print(f"Loaded CAP: {len(cap)} bytes")
    print(f"SHA256 (stock):       {hashlib.sha256(cap).hexdigest()}")

    # Extract inner LZMA blob
    original_compressed = bytes(cap[LZMA_OFFSET:INNER_FFS_END])
    orig_comp_len = len(original_compressed)
    print(f"Inner LZMA blob: {orig_comp_len} bytes @ 0x{LZMA_OFFSET:X}")
    print(f"  Header: {original_compressed[:16].hex(' ')}")

    orig_header_prefix = original_compressed[:13]  # props + dict + uncomp_size
    prop_byte   = original_compressed[0]
    dict_size   = int.from_bytes(original_compressed[1:5], "little")
    uncomp_size = int.from_bytes(original_compressed[5:13], "little")
    print(f"  props=0x{prop_byte:02x}, dict=0x{dict_size:X}, uncomp={uncomp_size}")

    # Decompress with Python lzma
    dec = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
    decompressed = bytearray(dec.decompress(original_compressed))
    assert len(decompressed) == uncomp_size, f"Decompressed size mismatch"
    print(f"Decompressed: {len(decompressed)} bytes")

    # Load the DEPEX-patched FFS
    with open(FFS_PATH, "rb") as f:
        ffs = bytearray(f.read())
    print(f"Patched FFS: {len(ffs)} bytes ({FFS_PATH})")
    # Flip state byte for erase polarity 1
    assert ffs[0x17] == 0x07, f"Unexpected state byte 0x{ffs[0x17]:02x}"
    ffs[0x17] = 0xF8
    print(f"  state byte flipped 0x07 → 0xF8")

    # Sanity check: target area in decompressed data
    target_before = bytes(decompressed[TARGET_OFFSET:TARGET_OFFSET+4])
    print(f"Target area first 4 bytes before replacement: {target_before.hex()}")
    # RamDiskDxe name GUID wire bytes start with f4 3f a0 28
    expected_guid_start = bytes.fromhex("f43fa028")
    assert target_before == expected_guid_start, f"Target doesn't match RamDiskDxe GUID (got {target_before.hex()})"
    print("  confirmed target is RamDiskDxe")

    # Compute where PAD goes
    our_end = TARGET_OFFSET + len(ffs)          # 0x105d678 + 15940 = 0x10614bc
    pad_start = (our_end + 7) & ~7              # 0x10614c0
    pad_size = TARGET_END_ALIGNED - pad_start   # 0x10645e8 - 0x10614c0 = 12584
    print(f"Our FFS: 0x{TARGET_OFFSET:X}..0x{our_end:X}")
    print(f"Between-file padding: 0x{our_end:X}..0x{pad_start:X} ({pad_start - our_end} bytes of 0xFF)")
    print(f"PAD FFS: 0x{pad_start:X}..0x{TARGET_END_ALIGNED:X} ({pad_size} bytes)")

    # Overwrite RamDiskDxe slot
    # 1. Our FFS
    decompressed[TARGET_OFFSET:TARGET_OFFSET+len(ffs)] = ffs
    # 2. Padding to 8-byte boundary
    decompressed[our_end:pad_start] = bytes([0xFF] * (pad_start - our_end))
    # 3. PAD file
    pad_file = build_pad_file(pad_size)
    assert len(pad_file) == pad_size
    decompressed[pad_start:pad_start+pad_size] = pad_file
    print(f"Decompressed data patched; total size still: {len(decompressed)} bytes")

    # Recompress with matching parameters
    filters = [{
        "id": lzma.FILTER_LZMA1,
        "preset": 9 | lzma.PRESET_EXTREME,
        "dict_size": dict_size,
        "lc": 3,
        "lp": 0,
        "pb": 2,
    }]
    new_compressed = bytearray(lzma.compress(
        bytes(decompressed),
        format=lzma.FORMAT_ALONE,
        filters=filters,
    ))
    print(f"Recompressed: {len(new_compressed)} bytes (delta {len(new_compressed) - orig_comp_len:+d})")

    # Patch LZMA header bytes 5-12 to explicit uncompressed size (UEFI PI expects this)
    # Python writes 0xFF...0xFF for unknown; we know the size exactly.
    orig_size_field = original_compressed[5:13]
    new_size_field = uncomp_size.to_bytes(8, "little")
    assert orig_size_field == new_size_field, "Size field mismatch"
    new_compressed[5:13] = new_size_field
    # Verify headers match byte-for-byte
    if new_compressed[:13] != original_compressed[:13]:
        print("WARNING: new LZMA header differs from original:")
        print(f"  old: {original_compressed[:13].hex()}")
        print(f"  new: {new_compressed[:13].hex()}")
    else:
        print("LZMA header now matches original format byte-for-byte")

    # Verify the recompression round-trips to the same decompressed data
    dec2 = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
    redec = dec2.decompress(bytes(new_compressed))
    assert redec == bytes(decompressed), "Recompression doesn't round-trip!"
    print(f"Recompression round-trip verified ({len(redec)} bytes)")

    # Check fit
    if len(new_compressed) > orig_comp_len:
        print(f"ERROR: new compressed size ({len(new_compressed)}) > original "
              f"({orig_comp_len}). Cannot fit without restructuring outer volume.")
        return 1

    # Splice back, pad trailing with 0xFF
    pad_bytes = orig_comp_len - len(new_compressed)
    print(f"Splicing new blob with {pad_bytes} trailing 0xFF bytes")
    cap[LZMA_OFFSET:LZMA_OFFSET+len(new_compressed)] = new_compressed
    for i in range(len(new_compressed), orig_comp_len):
        cap[LZMA_OFFSET + i] = 0xFF

    # Write output
    with open(CAP_OUT, "wb") as f:
        f.write(cap)
    print(f"\nWrote {CAP_OUT}: {len(cap)} bytes")
    print(f"SHA256 (modded):       {hashlib.sha256(cap).hexdigest()}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
