"""Reproduce the LabVault proposal's storage experiment with Python 3.9+.

Run: python3 LabVault_Storage_Pilot.py
Only synthetic bytes in memory are used. This measures new uncompressed
payload, not filesystem allocation, compression speed or backup runtime.
"""

from hashlib import sha256, shake_256


KIB = 1024
MIB = 1024 * KIB
FILE_SIZE = 4 * MIB
METHODS = [
    ("Full copy", None),
    ("Whole-file reuse", FILE_SIZE + 1),
    ("16 KiB blocks", 16 * KIB),
    ("64 KiB blocks", 64 * KIB),
    ("256 KiB blocks", 256 * KIB),
]


def capture(files, block_size, objects):
    manifest = []
    added = 0
    for data in files:
        refs = []
        for offset in range(0, len(data), block_size):
            block = data[offset:offset + block_size]
            key = sha256(block).digest()
            if key not in objects:
                objects[key] = block
                added += len(block)
            refs.append(key)
        manifest.append(refs)
    return manifest, added


def check_restore(manifest, objects, expected):
    if len(manifest) != len(expected):
        raise ValueError("File count mismatch")
    for refs, source in zip(manifest, expected):
        restored = b"".join(objects[key] for key in refs)
        if restored != source:
            raise ValueError("Restored content differs from source")


def run_trial(original, changed, size):
    if size is None:
        # A full copy keeps a separate copy of every file for each version.
        first = [bytearray(data) for data in original]
        second = [bytearray(data) for data in changed]
        if first != original or second != changed:
            raise ValueError("Full copy mismatch")
        return sum(map(len, second)), 0
    objects = {}
    first, _ = capture(original, size, objects)
    second, added = capture(changed, size, objects)
    check_restore(first, objects, original)
    check_restore(second, objects, changed)
    return added, sum(map(len, second))


def main():
    original = [shake_256(f"lab-{i}".encode()).digest(FILE_SIZE) for i in range(8)]
    edited = bytearray(original[0])
    edited[MIB:MIB + 4 * KIB] = b"Z" * (4 * KIB)
    cases = {
        "4 KiB overwrite at 1 MiB": [bytes(edited)] + original[1:],
        "1 byte inserted at start": [b"Z" + original[0]] + original[1:],
    }
    for case, changed in cases.items():
        print(f"\n{case}")
        print(f"{'Method':<20} {'New bytes':>14} {'V2 hash refs':>14} {'Restore V1/V2':>15}")
        for name, size in METHODS:
            added, refs = run_trial(original, changed, size)
            print(f"{name:<20} {added:14,} {refs:14,} {'PASS':>15}")


if __name__ == "__main__":
    main()
