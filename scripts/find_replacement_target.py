#!/usr/bin/env python3
"""
Scan the decompressed inner DXE volume for DXE_DRIVER files large enough
to host our 15,940-byte NvStrapsReBar-depex.ffs via replace-don't-grow,
with preference for network-stack drivers that are safe to remove.
"""

import sys

INNER_FV_PATH = "/root/fv-work/inner-dxe-decompressed.bin"
MIN_SIZE = 15940  # patched FFS size

# Candidate keywords that are safe to replace (per reviewer's suggestions):
# network boot stack and other non-essential features
NETWORK_KEYWORDS = [
    "Ip4", "Ip6", "IpSec",
    "Tcp4", "Tcp6", "Udp4", "Udp6",
    "PxeBc", "PxeDhcp",
    "Tls", "Http", "HttpBoot", "HttpDxe",
    "Dhcp4", "Dhcp6",
    "Mtftp4", "Mtftp6",
    "IScsi",
    "VlanConfig",
    "ArpDxe", "ArpConfig",
    "DnsDxe", "Dns",
    "NetworkStack",
]

# Also tolerable: some manufacturer ornamentation
OPTIONAL_KEYWORDS = [
    "SnpDxe", "MnpDxe", "VlanDxe",
]


def find_fv_offset(data: bytes) -> int:
    """Find where the embedded FV starts by searching for _FVH signature."""
    # The _FVH signature sits at offset 0x28 inside an FV header. So search for _FVH
    # and back up by 0x28.
    i = data.find(b"_FVH")
    if i < 0:
        raise RuntimeError("No _FVH signature found anywhere in decompressed data")
    fv_offset = i - 0x28
    if fv_offset < 0:
        raise RuntimeError(f"_FVH at 0x{i:x} too close to start")
    # Verify ZeroVector just before (16 zeros at fv_offset..fv_offset+0x10)
    if data[fv_offset:fv_offset+0x10] != b"\x00" * 16:
        raise RuntimeError(f"FV ZeroVector at 0x{fv_offset:x} not all zeros")
    return fv_offset


def walk_fv(data: bytes):
    """Walk FFS files in an FV embedded somewhere in the decompressed data."""
    fv_offset = find_fv_offset(data)
    print(f"FV starts at offset 0x{fv_offset:X} in decompressed data")
    fv_length = int.from_bytes(data[fv_offset+0x20:fv_offset+0x28], "little")
    header_length = int.from_bytes(data[fv_offset+0x30:fv_offset+0x32], "little")
    print(f"FV length: 0x{fv_length:X}, header length: 0x{header_length:X}")

    offset = fv_offset + header_length
    end = fv_offset + fv_length
    while offset + 24 <= end:
        name = data[offset:offset+16]
        ftype = data[offset+0x12]
        attrs = data[offset+0x13]
        size = int.from_bytes(data[offset+0x14:offset+0x17], "little")
        state = data[offset+0x17]

        # End-of-volume: both name and size are all-0xFF AND type is 0xFF
        if size == 0xFFFFFF and ftype == 0xFF:
            break
        if size == 0:
            break

        # LARGE_FILE: extended size field after header
        if attrs & 0x01:
            size = int.from_bytes(data[offset+0x18:offset+0x20], "little")

        # Skip PAD files (don't yield, but keep walking)
        if ftype == 0xF0:
            offset = (offset + size + 7) & ~7
            continue

        # Extract UI name if present
        ui_name = ""
        try:
            sec_offset = offset + 0x18
            sec_end = offset + size
            while sec_offset + 4 <= sec_end:
                sec_size = int.from_bytes(data[sec_offset:sec_offset+3], "little")
                sec_type = data[sec_offset+3]
                if sec_size == 0:
                    break
                if sec_type == 0x15:  # USER_INTERFACE
                    raw = data[sec_offset+4:sec_offset+sec_size]
                    try:
                        ui_name = raw.decode("utf-16-le").rstrip("\x00")
                    except:
                        pass
                    break
                sec_offset = (sec_offset + sec_size + 3) & ~3
        except Exception:
            pass

        yield {
            "offset": offset,
            "size": size,
            "type": ftype,
            "state": state,
            "name_guid": name.hex(),
            "ui_name": ui_name,
        }

        offset = (offset + size + 7) & ~7


def main():
    with open(INNER_FV_PATH, "rb") as f:
        data = f.read()

    dxe_drivers = []
    all_files = []
    for f in walk_fv(data):
        all_files.append(f)
        if f["type"] == 0x07 and f["size"] >= MIN_SIZE:
            dxe_drivers.append(f)

    print(f"Total files walked: {len(all_files)}")
    print(f"DXE_DRIVER files >= {MIN_SIZE} bytes: {len(dxe_drivers)}")
    print()

    # Categorize candidates
    network = []
    optional = []
    unnamed = []
    other = []

    for f in dxe_drivers:
        name = f["ui_name"]
        if any(kw.lower() in name.lower() for kw in NETWORK_KEYWORDS):
            network.append(f)
        elif any(kw.lower() in name.lower() for kw in OPTIONAL_KEYWORDS):
            optional.append(f)
        elif not name:
            unnamed.append(f)
        else:
            other.append(f)

    print("=== PREFERRED CANDIDATES (network stack) ===")
    for f in sorted(network, key=lambda x: x["size"]):
        print(f"  @0x{f['offset']:08x}  size={f['size']:6d}  name={f['ui_name']!r}  guid={f['name_guid']}")
    print()

    print("=== OPTIONAL CANDIDATES (less-essential networking) ===")
    for f in sorted(optional, key=lambda x: x["size"]):
        print(f"  @0x{f['offset']:08x}  size={f['size']:6d}  name={f['ui_name']!r}  guid={f['name_guid']}")
    print()

    print("=== OTHER NAMED CANDIDATES (top 30 by name match potential) ===")
    # Print by size ascending, easier to scan
    for f in sorted(other, key=lambda x: x["size"])[:30]:
        print(f"  @0x{f['offset']:08x}  size={f['size']:6d}  name={f['ui_name']!r}")
    print()

    print("=== UNNAMED CANDIDATES (top 10 smallest that still fit) ===")
    for f in sorted(unnamed, key=lambda x: x["size"])[:10]:
        print(f"  @0x{f['offset']:08x}  size={f['size']:6d}  guid={f['name_guid']}")


if __name__ == "__main__":
    main()
