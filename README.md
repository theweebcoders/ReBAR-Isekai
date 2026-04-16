# Re:BAR
## -Upcycling GPUs in Another World-

Hey there, Tribesman. Heard they threw you down from the Sphere? Yeah, welcome
to the Pit. NVIDIA tossed Turing out of the ReBAR party and didn't look back,
and now you're stuck here with the rest of us, staring at a 256 MB BAR1 window
on a card that's got 8 GB of perfectly good VRAM the CPU just can't see.

Well, good news. This is Gachiakuta country. Down here we don't throw things
away — we **give them life back**. That GPU? It's a Vital Instrument now.
Bound to you by eight hours of investigative suffering, five BIOS re-flashes,
and one glorious moment of typing `lspci` and seeing `BAR 1: current size:
8GB`. That's not just a driver trick. That's an Engine.

This is how you become a Giver.

## What it actually does (in the language of the Sphere)

Turing NVIDIA GPUs (RTX 20-series, and many GTX 16-series cards that are also
Turing silicon) never got an official Resizable BAR firmware update from
NVIDIA. Ampere did. Turing got discarded. Device-registry coverage varies —
NvStrapsReBar's `DeviceRegistry.c` lists specific device IDs and their
permitted BAR sizes; check yours is in there before you start.
The community workaround is [terminatorul/NvStrapsReBar][nvsrb] — a UEFI DXE
driver that modifies GPU PCIe straps at boot time so your motherboard's native
ReBAR can allocate the full VRAM BAR (up to 8 GB on a 2070 SUPER) instead of
the old 256 MB window.

Upstream's documentation assumes you're running the companion tool on Windows.
If you're on Linux and/or headless — say, a Proxmox host with a passed-through
GPU — it turns out the Linux-native path is full of Trash Beasts. This repo
is the arc where we fought them.

**TL;DR:** you binary-patch a DEPEX section into the upstream `.ffs`, do LZMA
surgery on your motherboard's compressed DXE firmware volume to inject the
patched driver in the right place, then run a Python port of the Windows
tool's `populateBridgeAndGpuConfig` to write a proper EFI variable with
`gpuConfig`/`bridgeConfig` populated instead of just the selector. Reboot.
Check. Cry tears of joy.

## Before you start (setting)

**What you need to be able to do:**

- Flash a modified BIOS image via USB BIOS FlashBack (or equivalent
  out-of-band flasher). If your motherboard can't do that and you can only
  flash from a running OS, put this repo down and back away slowly. You WILL
  brick your board on the first try otherwise.
- Read hex dumps without flinching.
- Accept that this might not work on your specific hardware and you'll need
  to do detective work from the signals this repo teaches you to read.

**What hardware this was proven on:**

- ASUS ROG Maximus Z690 HERO, BIOS 4505
- Gigabyte RTX 2070 SUPER (device `10de:1e84`, subsystem `1458:4001`)
- Proxmox VE on Linux 6.17.9-1-pve
- Intel i9-12900K

**Reproducibility caveats (read these before flashing ANYTHING):**

- **CAP offsets are BIOS-specific.** Every numeric offset in the "Arc" section
  below is for this exact board and BIOS version. Different board or different
  BIOS: enumerate your firmware volumes yourself.
- **Replacement target (RamDiskDxe) is specific to our BIOS.** Use
  `find_replacement_target.py` to enumerate candidates on your BIOS. Avoid
  anything named `SmmCore`, `DxeCore`, `PchInit`, `CpuInit`, anything
  security-sounding, or anything you can't confidently attribute to a
  discardable feature.
- **LZMA recompression producing smaller-than-original output is lucky, not
  guaranteed.** We hit it with `preset=9|PRESET_EXTREME` + matching `lc/lp/pb`
  + correct dictionary size. On other firmware it might come out larger and
  you'll need different compression params or a bigger replacement target.
- **Every BIOS flash has non-zero brick risk.** Keep an unmodified stock CAP
  on your recovery USB under a different filename.
- **BAR0 top is inclusive.** `base + size - 1`, not `base + size`. Off-by-one
  here silently fails the driver's natural-alignment check. Source reference
  is in the Arc below.

## Quick start (for Tribesmen who skipped the light novel)

Assumes you've already done the discovery work on your own BIOS (CAP offsets,
replacement target, etc.) and just need the command sequence:

```bash
# 1. Grab upstream .ffs
wget https://github.com/terminatorul/NvStrapsReBar/releases/download/v0.4/NvStrapsReBar.ffs

# 2. Insert a DEPEX section into it
python3 scripts/patch_ffs_depex.py   # edit paths at top of script to match

# 3. Inject into the inner DXE volume of your stock BIOS CAP
python3 scripts/lzma_surgery.py      # edit CAP offsets + replacement target

# 4. Verify the modded CAP parses correctly before flashing
python3 scripts/verify_modded_cap.py

# 5. Copy to USB, FlashBack, reboot. Set Above 4G Decoding, ReBAR, CSM-off.

# 6. Populate the EFI variable with full config
sudo python3 scripts/nvstraps_populate.py --bdf 0000:01:00.0 --write

# 7. Reboot. Just a normal reboot, no BIOS flash.

# 8. Verify
lspci -vvs 01:00.0 | grep -A4 "Physical Resizable BAR"
# BAR 1 should show current size: 8GB (or your card's max)
```

If you want to know *why* each of those steps is necessary — read on, young
Giver.

## The Arc

Three Trash Beasts stand between you and a working 8 GB BAR1. Each one we
diagnosed before we fought it — never the other way around. The same three
diagnostics will work for you.

### Chapter 1: The Forgotten Incantation (upstream `.ffs` has no DEPEX)

> Quick note on this: this is a latent upstream bug — the shipped `.ffs` has
> no DEPEX section even though the INF source declares one. On the mainstream
> UEFITool-into-inner-DXE-volume workflow, dispatch ordering is usually
> fortunate enough that the bug doesn't manifest and ReBAR works anyway. We
> hit it because we inject elsewhere. See **["The elephant: this probably
> should have been a PR"](#the-elephant-this-probably-should-have-been-a-pr)**
> further down for more on the bug itself and why this writeup isn't one.

Parse the upstream pre-built `NvStrapsReBar.ffs` v0.4 and you find it has
exactly two sections: PE32 and USER_INTERFACE. **No DXE_DEPEX section.** Per
the PI spec, a DXE driver with no DEPEX section has implicit DEPEX = TRUE —
the DXE dispatcher runs it the instant it sees it.

Why doesn't this break NvStrapsReBar for everyone? Because the mainstream
workflow injects the `.ffs` into the compressed inner DXE firmware volume
using UEFITool, where the dispatch ordering happens to be fortunate enough
that `LocateProtocol()` on `gEfiPciHostBridgeResourceAllocationProtocol`
succeeds anyway. The implicit-DEPEX-TRUE bug is masked by luck.

Inject anywhere else (like the outer FFS3 wrapper), or run on a firmware
where dispatch ordering is less fortunate, and the driver runs too early,
its hook install silently fails, and you see the same diagnostic signal we
did:

> `nGPUConfig = 0`, `nBridgeConfig = 0` in the `NvStrapsReBar` EFI variable,
> but `OPT_HAS_SETUP_VAR_CRC` flag set and `nSetupVarCRC` populated.

Driver ran (CRC got populated). Hook never fired (both counters zero).

**The fix — your first Jinki.** Binary-patch a DEPEX section into the `.ffs`:

```
PUSH gEfiPciHostBridgeResourceAllocationProtocolGuid
PUSH gEfiPciRootBridgeIoProtocolGuid
AND
END
```

40 bytes total (4-byte section header + 36-byte bytecode). Insert at offset
0x18 right after the FFS file header, push downstream sections down by 40
bytes, update the FFS header's Size field, recompute HeaderChecksum (8-bit
two's complement sum of header bytes excluding 0x10, 0x11, 0x17 must equal
zero) and FileChecksum (8-bit two's complement sum of bytes 0x18 to end must
equal zero, if CHECKSUM attribute 0x40 is set).

Script: `scripts/patch_ffs_depex.py`.

### Chapter 2: Into the Abyss (LZMA surgery on the inner DXE volume)

Even with a correct DEPEX, injecting into the outer FFS3 wrapper volume (the
obvious free space, 3.5 MB of 0xFF begging to be filled) still doesn't work.
The driver dispatches in a different phase than the inner volume's DXE
drivers. By the time it runs, `PreprocessController` has already been called
through cached function pointers our hook replacement can't reach.

Same diagnostic signal as Chapter 1. DEPEX fix alone doesn't resolve it.

Inject in the wrong volume and your Jinki is just scrap metal. We needed to
get it into the inner volume — the compressed DXE volume where all the real
drivers live. Which meant going into the Pit with LZMA.

**The descent:**

1. The inner DXE firmware volume is LZMA-compressed inside a
   `EFI_GUID_DEFINED_SECTION` inside an `FV_IMAGE` FFS file inside an outer
   FFS3 wrapper volume. Decompress it with Python's `lzma.FORMAT_ALONE`.
   On our BIOS the compressed blob is at CAP offset `0x011D10A8`,
   decompressed size is 21,913,616 bytes (`0x14E6010`).
2. Walk the 540 FFS files in the decompressed volume. Pick a DXE_DRIVER that
   is (a) at least as big as your patched `.ffs`, (b) clearly non-essential,
   (c) ideally named so you can tell what you're deleting. We used
   `RamDiskDxe` (28,522 bytes, removes RAM-disk boot support — a feature
   nobody uses on purpose).
3. Replace-don't-grow: overwrite the target file's slot with `[your .ffs]
   [alignment pad] [FFS_PAD file]`, total bytes unchanged, so downstream
   offsets don't shift and no FV header updates are needed.
4. Recompress with matching LZMA parameters:
   `filters=[{id: FILTER_LZMA1, preset: 9|PRESET_EXTREME, dict_size: 0x01000000, lc: 3, lp: 0, pb: 2}]`.
5. **Critical gotcha**: Python's `lzma.FORMAT_ALONE` writes the 8-byte
   uncompressed-size field in the LZMA header as `ff*8` ("unknown,
   streaming"). UEFI PI's decompressor uses that field to allocate its
   output buffer, so **after compression, overwrite bytes 5–12 with the
   explicit uncompressed size in little-endian**. Otherwise the decompressor
   either panics or tries to allocate 16 exabytes of memory. Both end
   badly.
6. Splice the new compressed blob back into the CAP at `0x011D10A8`, pad
   trailing bytes with 0xFF. If your new compressed output is smaller than
   the original (ours was by 21,559 bytes), no downstream bytes shift and
   you don't have to update the outer `EFI_GUID_DEFINED_SECTION` size field
   — the LZMA stream has an explicit size header, so the decompressor stops
   at the true end regardless of trailing garbage.

Script: `scripts/lzma_surgery.py`. Enumeration helper:
`scripts/find_replacement_target.py`. Post-surgery verification:
`scripts/verify_modded_cap.py`.

Pre-flash sanity: grep the new decompressed volume for the string
`NvStrapsReBar` (UTF-16LE) — should find it. Grep for `RamDiskDxe` (or
whatever you replaced) — should not. Check the ReBAR capability GUID
(`0xBE 0x34 0x80 0xCF ...`) appears at least once inside the decompressed
volume (it does on any halfway-modern BIOS) as sanity that the ecosystem
for HostBridgeResourceAllocation lives in the same volume as our driver.

### Chapter 3: Awakening the Giver's Power (populate the config struct)

Flash the LZMA-surgery CAP. Boot. Check diagnostic signals:

- `nOptionFlags & 0x0010` → set. Driver ran this boot.
- `nGPUConfig`, `nBridgeConfig` → still 0.
- `NvStrapsReBarStatus` EFI variable → **new entry**, status code `0xA2 =
  162 = StatusVar_NoGpuConfig`, attached to the PCI location of your GPU.

`StatusVar_NoGpuConfig` is the Trash Beast's name. There's exactly one call
site in the upstream source (`SetupNvStraps.c`):

```c
if (!gpuConfig)
{
    SetDeviceStatusVar(pciAddress, StatusVar_NoGpuConfig);
    return;
}
```

where `gpuConfig = NvStrapsConfig_LookupGPUConfig(config, bus, device, func)`.
The lookup is by exact PCI bus/dev/func against the pre-populated
`gpuConfig[]` array in the EFI variable. **Not against the `gpuSelector[]`
array** — that's user intent, not device state.

If your EFI variable has `nGPUConfig = 0`, the lookup table is empty, the
lookup returns NULL for everything, and `NvStraps_Setup()` bails on every
device. Including your GPU.

The Python port floating around various communities (`nvstraps_configure.py`)
only writes the `gpuSelector` array. It doesn't populate `gpuConfig` or
`bridgeConfig`. The Windows tool in the upstream repo has a function called
`populateBridgeAndGpuConfig()` that DOES populate them — scans PCI via
DXGI/WinAPI, resolves selectors to actual devices, extracts BAR0 addresses,
walks up to find the upstream bridge, builds full `NvStraps_GPUConfig` and
`NvStraps_BridgeConfig` entries, and serializes them along with the
selectors. The Linux port just... skipped that step.

**The Engine awakens.** Port `populateBridgeAndGpuConfig` to Python against
Linux sysfs. `/sys/bus/pci/devices/<bdf>/resource` line 0 gives BAR0 base
and inclusive end. `readlink` on the device symlink gives the parent bridge
BDF. Everything else is in `/sys/bus/pci/devices/<bdf>/{vendor,device,subsystem_vendor,subsystem_device}`.

**BAR0 top is INCLUSIVE**, not exclusive. The authoritative source is the
validation code inside `populateBridgeAndGpuConfig` in
`ReBarState/ConfigurationWizard.ixx`:

```cpp
if (gpuConfig.bar0.base % (gpuConfig.bar0.top - gpuConfig.bar0.base + 1u))
    throw runtime_error("PCI BARs must be naturally aligned...");
```

The `+1u` only makes the natural-alignment check valid if
`top - base + 1 == size`, i.e., `top = base + size - 1`. For a 16 MB BAR0
at `0x76000000`, `top = 0x76FFFFFF`. Linux sysfs stores it inclusive too,
so no conversion needed when reading from `/sys`.

Script: `scripts/nvstraps_populate.py`. Run with `--dry-run` first to see
the blob it'll write. Then `--write` to commit. Reboot after.

After reboot, check `NvStrapsReBarStatus`:

- `100 = GpuStrapsConfirm` or `120 = GpuReBarConfigured` → **you won**.
  Check `lspci` — BAR 1 should be resized.
- `160 = BadBridgeConfig` → bridge struct rejected validation. Check your
  bridge discovery.
- `163 = BadGpuConfig` → GPU struct rejected validation. Likely BAR0
  inclusive/exclusive off-by-one.
- `140 = GpuNoReBarCapability` → the card itself doesn't actually have
  ReBAR support in its silicon, even with straps modified. Different problem.
- `162 = NoGpuConfig` still → the variable didn't write, or got clobbered
  between your `--write` and the reboot. Rewrite and try again.

## Exact struct layouts (for Givers who want to build their own Jinki)

`NvStrapsReBar` EFI variable (GUID `e3ee4a27-e2a2-4435-bba3-184ccad935a8`):

```
+0x00  u8   nPciBarSize          0=disabled, 32=max, 64=gpu-only, 65=straps-only
+0x01  u16  nOptionFlags         bit0-1=global_enable, bit4=OPT_HAS_SETUP_VAR_CRC,
                                 bit5=OPT_DISABLE_SETUP_CRC (inverted semantics)
+0x03  u64  nSetupVarCRC         driver-populated on first boot
+0x0B  u8   nGPUSelector         count
+0x0C       GPUSelector[count]   10 bytes each:
               u16 deviceID
               u16 subsysVendorID
               u16 subsysDeviceID
               u8  bus
               u8  packed_devfn   ((device<<3)&0xF8) | (function&0x07)
               u8  barSizeSelector  0-10 (64M..64G), 0xFE excluded, 0xFF none
               u8  overrideBarSizeMask
+       u8   nGPUConfig           count
+            GPUConfig[count]     24 bytes each:
               u16 deviceID
               u16 subsysVendorID
               u16 subsysDeviceID
               u8  bus
               u8  packed_devfn
               u64 bar0.base
               u64 bar0.top       INCLUSIVE
+       u8   nBridgeConfig        count
+            BridgeConfig[count]  7 bytes each:
               u16 vendorID
               u16 deviceID
               u8  bridgeBus
               u8  packed_devfn
               u8  bridgeSecondaryBus
```

All fields little-endian. Use `struct.pack('<HHHBBQQ', ...)` explicitly in
Python to avoid native alignment padding insertion.

`NvStrapsReBarStatus` EFI variable (same GUID, volatile, 8 bytes):

```
+0x00  u32  status code          see StatusVar enum
+0x04  u16  extra / reserved
+0x06  u16  PCI location         low byte = devfn, high byte = bus
```

StatusVar enum (from `ReBarDxe/include/StatusVar.h`):

| Code | Name | Meaning |
|------|------|---------|
| 10 | NotLoaded | Driver didn't load |
| 20–50 | various intermediate states | see `StatusVar.h` if you hit one |
| 60 | BridgeFound | Hook fired, bridge seen |
| 70 | GpuFound | Hook fired, GPU matched selector |
| 80 | GpuStrapsConfigured | Straps write attempted |
| 100 | GpuStrapsConfirm | Straps write confirmed |
| 120 | GpuReBarConfigured | Full success |
| 140 | GpuNoReBarCapability | Card doesn't support ReBAR at all |
| 150 | GpuExcluded | Excluded by user |
| 159 | NoBridgeConfig | bridgeConfig table empty |
| 160 | BadBridgeConfig | bridgeConfig validation failed |
| 161 | BridgeNotEnumerated | bridge not seen during enumeration |
| 162 | NoGpuConfig | **gpuConfig table empty** |
| 163 | BadGpuConfig | gpuConfig validation failed |
| 164 | BadSetupVarAttributes | Setup var weirdness |
| 170 | EFIAllocationError | out of memory |
| 180 | Internal_EFIError | unhelpful |
| 190 | NVAR_API_Error | unhelpful |
| 200 | ParseError | unhelpful |

Status is global-max-across-devices per boot. After success you'll see
100–120 attached to your GPU's PCI location.

## The two diagnostic questions

When something doesn't work, ask these in order:

1. **Is the driver running at all?** → Check `nOptionFlags & 0x0010` in
   the main variable. If set, the DEPEX was satisfied and the driver ran
   at least through the CRC-populate stage. If not, DEPEX is wrong or the
   variable isn't being read.
2. **Did the hook fire?** → Check `nGPUConfig > 0` or `nBridgeConfig > 0`
   in the main variable. If either is non-zero, per-device logic executed
   and at least one device got added to the config tables. If both are
   still 0, the hook never ran.

## Quest Items (scripts)

- `scripts/patch_ffs_depex.py` — insert DEPEX section into upstream `.ffs`.
  Your first Jinki.
- `scripts/lzma_surgery.py` — replace-don't-grow inner-DXE-volume injection.
  The descent into the Pit.
- `scripts/nvstraps_populate.py` — Linux port of `populateBridgeAndGpuConfig`.
  The Engine.
- `scripts/find_replacement_target.py` — enumerate DXE_DRIVERs in the
  decompressed inner DXE volume to pick a safe replacement target.
- `scripts/verify_modded_cap.py` — decompress modded CAP's inner volume,
  walk FFS files, confirm the injection landed correctly. Sanity before
  flashing.
- `scripts/parse_ffs.py` — parse an `.ffs` file and dump its section
  structure. Useful for confirming what upstream shipped.
- `scripts/inject_ffs_depex.py` — outer-wrapper injection (historical,
  superseded by `lzma_surgery.py`). Kept because the code is useful
  reference for anyone who just wants to stick a file in free space
  without recompression.

All scripts have their paths and offsets hardcoded at the top — edit them
to match your BIOS before running. They all print what they'll do before
they do it. They all verify their work before committing.

## Party Members (credits)

This landed after ~5 BIOS reflash cycles and about 8 hours of iterative
investigation. At each step: form a hypothesis, gather a specific data
point from `/sys` or the EFI variables or the upstream source, rewrite or
reflash, check for a new diagnostic signal. Never flash hoping.

- **[terminatorul/NvStrapsReBar][nvsrb]** — the driver, the source code
  that made state-machine diagnosis possible, and the whole reason this
  class of card can do ReBAR at all. Without this project, Turing is
  permanently stuck at 256 MB and nobody has a workaround.
- **[LongSoft/UEFITool][uefit]** — reverse-engineered UEFI PI format
  documentation. Every byte-layout reference in this writeup traces back
  to their work.
- **A reviewer-by-correspondence** who gave sanity checks and occasional
  redirects when I was about to implement a wrong fix. Notably blocked a
  speculative "write gpuConfig from userspace" approach until the source
  confirmed it was actually needed — saved at least one flash cycle and
  produced a better-understood fix when it did get implemented.

## The elephant: this probably should have been a PR

Yeah, we know. A clean patch to `buildffs.py` that adds DEPEX section
generation plus matches the INF-declared dependency would be more useful to
humanity than this markdown file. You're reading an article that should
have been about twenty lines of Python.

We didn't file it. Reason, blunt version: AI-assisted contributions right
now are getting a correctly-earned cold reception. Too many vibe-coded PRs
that don't run, too many issues filed by reporters who can't answer
follow-up questions because they didn't write the diagnosis themselves and
don't understand what they pasted. The bar to contribute is rightly higher
than it used to be. The cost of a maintainer digging a real report out of
a slop pile is real, and we're not interested in adding to the pile.

To be crystal clear about our own choice: we did not file it. We did not
attempt to file it. Nobody at upstream rejected us. We have no idea what
[@terminatorul](https://github.com/terminatorul) or any of the contributors
actually think about AI-assisted work — for all we know they vibe-code too,
for all we know they'd have taken a clean PR in a heartbeat, for all we
know they'd have preferred we didn't bother. We just chose not to find out.
That's picking-our-battles, not a statement about them.

If you're reading this, got help from it, and feel the urge to go file
anything on upstream's tracker on our behalf — please don't. Nobody did
anything wrong, there's no battle to fight for us, and injecting
AI-discourse into an unrelated project's issues poisons wells. Choosing
to not fight a battle is a valid choice. Let us keep it valid.

So this writeup is what we've got. If you're upstream and you want this
as a proper issue or PR, the offer's open — open an issue here on
ReBAR-Isekai saying "yes please" and we'll file it cleanly, minimally, no
AI prose. Or take the diagnosis below and file it yourself. It's public
domain, no credit needed.

For everyone else: the bug is real, Chapter 1's binary-patch works around
it, and an upstream fix would make Chapter 1 unnecessary for future Turing
owners.

### What the bug is

`ReBarDxe/ReBarDxe.inf` declares a DEPEX:

```
[Depex]
  gEfiPciRootBridgeIoProtocolGuid
```

`ReBarDxe/buildffs.py` doesn't include that DEPEX in the packaged `.ffs`.
The script passes only `pe32.sec` and `name.sec` to `GenFfs`. No DEPEX
section is ever generated.

The distributed `NvStrapsReBar.ffs` v0.4 therefore has no DEPEX section at
all — just PE32 and USER_INTERFACE. Verified by parsing the release
download with `scripts/parse_ffs.py`.

### What a fix would look like

Roughly twenty lines added to `buildffs.py`:

1. Construct DEPEX bytecode: `PUSH <guid> END`, where `<guid>` is
   `gEfiPciRootBridgeIoProtocolGuid` in PI wire format. 18 bytes.
2. Wrap in a section header: 3-byte little-endian size + 1-byte type
   (`0x13` for DXE_DEPEX). 22 bytes total.
3. Write to `depex.sec`.
4. Add `depex.sec` to the `GenFfs` invocation alongside `pe32.sec` and
   `name.sec`, DEPEX first by convention.

The INF-declared DEPEX alone (`gEfiPciRootBridgeIoProtocolGuid`) is probably
not quite sufficient — `gEfiPciHostBridgeResourceAllocationProtocolGuid` is
what the driver actually needs at `rebarInit()` time — but shipping the
INF-declared DEPEX would at least make the binary match the source of
truth. Any residual dispatch-order issues would be a separate conversation.

## License

This is the weebcoders. Everything here is
[public domain](https://weebcoders.com/license). No attribution required.
No warranty. Do whatever you want. If you brick your board, that's on
you — but if you actually run the scripts as written, they verify
everything before committing, so it's genuinely hard to brick unless
you're editing offsets blindly.

## Closing note

NVIDIA said Turing doesn't get ReBAR. NVIDIA said the only path was a
signed VBIOS update they were never going to ship. NVIDIA said if you
wanted 8 GB BAR1 on your 2070 SUPER, you should buy a 4070.

The Sphere always throws us away. The Pit is where we learn to Give.

```
BAR 1: current size: 8GB, supported: 64MB 128MB 256MB 512MB 1GB 2GB 4GB 8GB
```

Go make a Jinki.

[nvsrb]: https://github.com/terminatorul/NvStrapsReBar
[uefit]: https://github.com/LongSoft/UEFITool
