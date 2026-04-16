#!/usr/bin/env python3
"""Parse NvStrapsReBar.ffs and dump section layout."""

import struct
import sys

FFS_PATH = "/root/NvStrapsReBar.ffs"

# PI spec GUIDs (PI mixed-endian: first 3 fields LE, last 2 byte-sequences)
# gEfiPciRootBridgeIoProtocolGuid = 2F707EBB-4A1A-11D4-9A38-0090273FC14D
GUID_PCI_ROOT_BRIDGE_IO = bytes.fromhex("BB7E702F") + bytes.fromhex("1A4A") + bytes.fromhex("D411") + bytes.fromhex("9A38") + bytes.fromhex("0090273FC14D")
# gEfiPciHostBridgeResourceAllocationProtocolGuid = CF8034BE-6768-4D8B-B739-7CCE683A9FBE
GUID_PCI_HOST_BRIDGE_ALLOC = bytes.fromhex("BE3480CF") + bytes.fromhex("6867") + bytes.fromhex("8B4D") + bytes.fromhex("B739") + bytes.fromhex("7CCE683A9FBE")

SECTION_TYPES = {
    0x01: "COMPRESSION",
    0x02: "GUID_DEFINED",
    0x10: "PE32",
    0x11: "PIC",
    0x12: "TE",
    0x13: "DXE_DEPEX",
    0x14: "VERSION",
    0x15: "USER_INTERFACE",
    0x16: "COMPATIBILITY16",
    0x17: "FIRMWARE_VOLUME_IMAGE",
    0x18: "FREEFORM_SUBTYPE_GUID",
    0x19: "RAW",
    0x1B: "PEI_DEPEX",
    0x1C: "SMM_DEPEX",
}

FFS_TYPES = {
    0x07: "DXE_DRIVER",
    0x0B: "FIRMWARE_VOLUME_IMAGE",
    0xF0: "FFS_PAD",
}

DEPEX_OPCODES = {
    0x00: "BEFORE",
    0x01: "AFTER",
    0x02: "PUSH",
    0x03: "AND",
    0x04: "OR",
    0x05: "NOT",
    0x06: "TRUE",
    0x07: "FALSE",
    0x08: "END",
    0x09: "SOR",
}


def parse_ffs(path):
    with open(path, "rb") as f:
        data = f.read()
    print(f"File: {path}")
    print(f"Size: {len(data)} bytes")
    print()

    # FFS Header (24 bytes)
    name_guid = data[0x00:0x10]
    hdr_cksum = data[0x10]
    file_cksum = data[0x11]
    file_type = data[0x12]
    attrs = data[0x13]
    size = int.from_bytes(data[0x14:0x17], "little")
    state = data[0x17]

    print(f"=== FFS File Header ===")
    print(f"Name GUID: {name_guid.hex()}")
    print(f"HeaderChecksum: 0x{hdr_cksum:02x}")
    print(f"FileChecksum: 0x{file_cksum:02x}")
    print(f"Type: 0x{file_type:02x} ({FFS_TYPES.get(file_type, '?')})")
    print(f"Attributes: 0x{attrs:02x} (CHECKSUM={'Y' if attrs & 0x40 else 'N'}, LARGE={'Y' if attrs & 0x01 else 'N'})")
    print(f"Size: 0x{size:06x} ({size} bytes)")
    print(f"State: 0x{state:02x}")

    # Verify header checksum
    hdr_sum = sum(data[i] for i in range(0x18) if i not in (0x10, 0x11, 0x17))
    print(f"Header checksum verify: 0x{hdr_sum & 0xFF:02x} + 0x{hdr_cksum:02x} = 0x{(hdr_sum + hdr_cksum) & 0xFF:02x} (want 0x00)")

    # Verify file checksum (if CHECKSUM attr set)
    if attrs & 0x40:
        file_sum = sum(data[0x18:])
        print(f"File checksum verify: 0x{file_sum & 0xFF:02x} + 0x{file_cksum:02x} = 0x{(file_sum + file_cksum) & 0xFF:02x} (want 0x00)")
    else:
        print(f"File checksum: not in use (attr 0x40 clear), expected 0xAA, got 0x{file_cksum:02x}")

    # Parse sections
    print()
    print(f"=== Sections ===")
    offset = 0x18  # after FFS header
    section_num = 0
    while offset < len(data):
        if offset + 4 > len(data):
            break
        sec_size = int.from_bytes(data[offset:offset+3], "little")
        sec_type = data[offset+3]
        if sec_size == 0xFFFFFF:
            # Extended section header
            sec_size_ext = int.from_bytes(data[offset+4:offset+8], "little")
            sec_hdr_size = 8
            actual_size = sec_size_ext
        else:
            sec_hdr_size = 4
            actual_size = sec_size

        if actual_size == 0:
            print(f"Section {section_num} @ 0x{offset:04x}: zero-size, stopping parse")
            break

        type_name = SECTION_TYPES.get(sec_type, f"UNKNOWN_0x{sec_type:02x}")
        print(f"Section {section_num} @ 0x{offset:04x}: type=0x{sec_type:02x} ({type_name}), size={actual_size}")

        content_offset = offset + sec_hdr_size
        content_end = offset + actual_size

        if sec_type == 0x13:  # DXE_DEPEX
            print(f"  DEPEX bytecode:")
            op_offset = content_offset
            while op_offset < content_end:
                op = data[op_offset]
                op_name = DEPEX_OPCODES.get(op, "UNKNOWN")
                if op == 0x02:  # PUSH + GUID
                    guid = data[op_offset+1:op_offset+17]
                    # Detect known GUIDs
                    tag = ""
                    if guid == GUID_PCI_ROOT_BRIDGE_IO:
                        tag = "  <-- gEfiPciRootBridgeIoProtocolGuid"
                    elif guid == GUID_PCI_HOST_BRIDGE_ALLOC:
                        tag = "  <-- gEfiPciHostBridgeResourceAllocationProtocolGuid"
                    print(f"    @ 0x{op_offset:04x}: PUSH {guid.hex()}{tag}")
                    op_offset += 17
                else:
                    print(f"    @ 0x{op_offset:04x}: 0x{op:02x} ({op_name})")
                    op_offset += 1
        elif sec_type == 0x15:  # USER_INTERFACE
            # UTF-16LE null-terminated string
            raw = data[content_offset:content_end]
            try:
                name = raw.decode("utf-16-le").rstrip("\x00")
                print(f"  Name: {name!r}")
            except Exception as e:
                print(f"  (could not decode: {e})")

        section_num += 1
        # Sections are 4-byte aligned; advance to next 4-byte boundary
        offset = (content_end + 3) & ~3

    # Check whether either GUID is anywhere in the file
    print()
    print(f"=== Global GUID grep ===")
    for guid, label in [(GUID_PCI_ROOT_BRIDGE_IO, "RootBridgeIo"),
                        (GUID_PCI_HOST_BRIDGE_ALLOC, "HostBridgeResourceAllocation")]:
        count = 0
        pos = 0
        while True:
            i = data.find(guid, pos)
            if i < 0:
                break
            print(f"  {label} GUID found at offset 0x{i:04x}")
            count += 1
            pos = i + 1
        if count == 0:
            print(f"  {label} GUID: not found")


if __name__ == "__main__":
    parse_ffs(FFS_PATH)
