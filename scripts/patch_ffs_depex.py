#!/usr/bin/env python3
"""
Add a DXE_DEPEX section to NvStrapsReBar.ffs so the driver is only dispatched
after both gEfiPciRootBridgeIoProtocolGuid and
gEfiPciHostBridgeResourceAllocationProtocolGuid are available.

Input:  /root/NvStrapsReBar.ffs           (stock v0.4 from upstream)
Output: /root/NvStrapsReBar-depex.ffs     (patched)
"""

import struct
import sys

IN_PATH  = "/root/NvStrapsReBar.ffs"
OUT_PATH = "/root/NvStrapsReBar-depex.ffs"

# Protocol GUIDs in PI mixed-endian wire format
# Standard: 2F707EBB-4A1A-11D4-9A38-0090273FC14D
# Wire: BB 7E 70 2F 1A 4A D4 11 9A 38 00 90 27 3F C1 4D
GUID_PCI_ROOT_BRIDGE_IO = bytes.fromhex(
    "BB7E702F" "1A4A" "D411" "9A38" "0090273FC14D".replace(" ", "")
)
# Standard: CF8034BE-6768-4D8B-B739-7CCE683A9FBE
# Wire: BE 34 80 CF 68 67 8B 4D B7 39 7C CE 68 3A 9F BE
GUID_PCI_HOST_BRIDGE_ALLOC = bytes.fromhex(
    "BE3480CF" "6867" "8B4D" "B739" "7CCE683A9FBE".replace(" ", "")
)
assert len(GUID_PCI_ROOT_BRIDGE_IO) == 16
assert len(GUID_PCI_HOST_BRIDGE_ALLOC) == 16

# DEPEX opcodes (PI spec)
OP_PUSH = 0x02
OP_AND  = 0x03
OP_END  = 0x08

# Section type for DXE_DEPEX
SECTION_DXE_DEPEX = 0x13


def build_depex_section() -> bytes:
    bytecode = bytearray()
    bytecode.append(OP_PUSH)
    bytecode += GUID_PCI_HOST_BRIDGE_ALLOC
    bytecode.append(OP_PUSH)
    bytecode += GUID_PCI_ROOT_BRIDGE_IO
    bytecode.append(OP_AND)
    bytecode.append(OP_END)
    assert len(bytecode) == 1 + 16 + 1 + 16 + 1 + 1 == 36

    # Section header: 3-byte LE size (includes header), 1-byte type
    sec_size = 4 + len(bytecode)  # 40
    header = sec_size.to_bytes(3, "little") + bytes([SECTION_DXE_DEPEX])
    assert len(header) == 4
    section = header + bytes(bytecode)
    assert len(section) == 40
    return section


def compute_header_checksum(header24: bytes) -> int:
    """Sum bytes 0x00..0x17 EXCLUDING 0x10, 0x11, 0x17; 2's complement at byte width."""
    s = 0
    for i in range(24):
        if i in (0x10, 0x11, 0x17):
            continue
        s = (s + header24[i]) & 0xFF
    return (0x100 - s) & 0xFF


def compute_file_checksum(content_after_header: bytes) -> int:
    """Sum of all bytes after FFS header (0x18..end); return two's complement byte."""
    s = sum(content_after_header) & 0xFF
    return (0x100 - s) & 0xFF


def main():
    with open(IN_PATH, "rb") as f:
        orig = f.read()
    print(f"Input: {IN_PATH}  {len(orig)} bytes")

    # Sanity-check original
    orig_size = int.from_bytes(orig[0x14:0x17], "little")
    if orig_size != len(orig):
        print(f"ERROR: FFS header size {orig_size} != file size {len(orig)}")
        return 1
    if orig[0x12] != 0x07:
        print(f"ERROR: expected DXE_DRIVER (0x07), got 0x{orig[0x12]:02x}")
        return 1
    orig_hdr_cksum_calc = compute_header_checksum(orig[:24])
    if orig_hdr_cksum_calc != orig[0x10]:
        print(f"ERROR: original header checksum mismatch "
              f"(calc 0x{orig_hdr_cksum_calc:02x}, file 0x{orig[0x10]:02x})")
        return 1
    orig_file_cksum_calc = compute_file_checksum(orig[0x18:])
    if orig_file_cksum_calc != orig[0x11]:
        print(f"ERROR: original file checksum mismatch "
              f"(calc 0x{orig_file_cksum_calc:02x}, file 0x{orig[0x11]:02x})")
        return 1
    print("Original checksums verified OK.")

    # Build the DEPEX section
    depex_section = build_depex_section()
    print(f"DEPEX section: {len(depex_section)} bytes")
    print("  " + " ".join(f"{b:02x}" for b in depex_section))

    # Build new FFS
    new_header = bytearray(orig[:24])
    new_content = depex_section + orig[0x18:]  # DEPEX first, then original PE32+UI
    # Alignment check: depex is 40 bytes, already 4-aligned
    assert len(depex_section) % 4 == 0, "DEPEX section not 4-aligned"

    new_size = 24 + len(new_content)
    delta = new_size - len(orig)
    print(f"New file size: {new_size} bytes (delta +{delta})")

    # Update size field
    new_header[0x14:0x17] = new_size.to_bytes(3, "little")

    # Keep State = 0x07 (matches upstream .ffs; inject_ffs.py flips to 0xF8 on CAP insert)
    assert new_header[0x17] == 0x07, f"Unexpected state byte 0x{new_header[0x17]:02x}"

    # Recompute file checksum
    new_file_cksum = compute_file_checksum(new_content)
    new_header[0x11] = new_file_cksum

    # Recompute header checksum (must do after updating size and file checksum,
    # since header checksum excludes 0x10 and 0x11 but header checksum calc skips them)
    # Actually, the calc skips 0x10, 0x11, 0x17 — so file checksum at 0x11 doesn't affect
    # header checksum. But size at 0x14-0x16 does.
    new_hdr_cksum = compute_header_checksum(bytes(new_header))
    new_header[0x10] = new_hdr_cksum

    # Final validation: reconstruct and verify
    patched = bytes(new_header) + new_content
    if compute_header_checksum(patched[:24]) != patched[0x10]:
        # This should never happen because we just computed it correctly
        print("ERROR: post-patch header checksum verify failed")
        return 1
    if compute_file_checksum(patched[0x18:]) != patched[0x11]:
        print("ERROR: post-patch file checksum verify failed")
        return 1

    print(f"New HeaderChecksum: 0x{new_hdr_cksum:02x}")
    print(f"New FileChecksum:   0x{new_file_cksum:02x}")
    print(f"New Size field:     0x{new_size:06x}")
    print()
    print("Patched header bytes (0x00..0x18):")
    print("  " + " ".join(f"{b:02x}" for b in patched[:24]))

    with open(OUT_PATH, "wb") as f:
        f.write(patched)
    print(f"\nWrote {OUT_PATH}  {len(patched)} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
