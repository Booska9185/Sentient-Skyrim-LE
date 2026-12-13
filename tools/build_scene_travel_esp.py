"""Stage the Skyrim LE Sentient plugin with its private conversation travel quest."""
import argparse
from pathlib import Path
from struct import pack, pack_into, unpack_from

HEADER = 24
QUEST_ID = 0x01000820
PACKAGE_ID = 0x01000821
# The walker travels to a marker ~95 units in front of the anchor; a tight
# arrival radius stops it at a natural speaking distance.
ARRIVE_RADIUS = 40
OLD_PLDT = b"PLDT\x0c\x00" + pack("<III", 8, 0, 220)


def sub(tag, value=b""):
    return pack("<4sH", tag, len(value)) + value


def text(tag, value):
    return sub(tag, value.encode("ascii") + b"\0")


def integer(tag, value):
    return sub(tag, pack("<I", value))


def record(tag, form_id, data):
    return pack("<4sIIIHHHH", tag, len(data), 0, form_id, 0, 0, 43, 0) + data


def group(tag, data):
    return pack("<4sI4sIII", b"GRUP", HEADER + len(data), tag, 0, 0, 0) + data


def alias(slot, name, with_package=False):
    data = integer(b"ALST", slot) + text(b"ALID", name) + integer(b"FNAM", 2)
    data += integer(b"ALFR", 0)
    if with_package:
        data += integer(b"ALPC", PACKAGE_ID)
    return data + integer(b"VTCK", 0) + sub(b"ALED")


def travel_records():
    quest = text(b"EDID", "SentientLEApproachQuest")
    quest += sub(b"DNAM", pack("<HBBII", 0, 80, 0, 0, 0))
    quest += sub(b"NEXT") + integer(b"ANAM", 5) + alias(0, "Anchor")
    for slot in range(1, 5):
        quest += alias(slot, f"Walker{slot}", with_package=True)

    travel = text(b"EDID", "SentientLEApproachTravel")
    travel += sub(b"PKDT", bytes.fromhex("000000001200020000000000"))
    travel += sub(b"PSDT", bytes.fromhex("ffff00ffff00000000000000"))
    travel += integer(b"QNAM", QUEST_ID)
    travel += sub(b"PKCU", pack("<III", 3, 0x00016FAA, 3))
    travel += text(b"ANAM", "Location") + sub(b"PLDT", pack("<III", 8, 0, ARRIVE_RADIUS))
    for _ in range(2):
        travel += text(b"ANAM", "Bool") + sub(b"CNAM", b"\0")
    for index in (0, 2, 4):
        travel += sub(b"UNAM", bytes([index]))
    travel += sub(b"XNAM", b"\x03")
    for tag in (b"POBA", b"POEA", b"POCA"):
        travel += sub(tag) + integer(b"INAM", 0) + sub(b"PDTO", bytes(8))
    return record(b"QUST", QUEST_ID, quest), record(b"PACK", PACKAGE_ID, travel)


HOLD_QUEST_ID = 0x01000822
HOLD_PACKAGE_BASE = 0x01000823
HOLD_SLOTS = 5


def hold_records():
    quest = text(b"EDID", "SentientLESceneHoldQuest")
    quest += sub(b"DNAM", pack("<HBBII", 0, 90, 0, 0, 0))
    quest += sub(b"NEXT") + integer(b"ANAM", HOLD_SLOTS * 2)
    packages = []
    for slot in range(HOLD_SLOTS):
        package_id = HOLD_PACKAGE_BASE + slot
        target_slot = HOLD_SLOTS + slot
        actor = integer(b"ALST", slot) + text(b"ALID", f"Speaker{slot}")
        actor += integer(b"FNAM", 2) + integer(b"ALFR", 0) + integer(b"ALPC", package_id)
        quest += actor + integer(b"VTCK", 0) + sub(b"ALED")
        data = text(b"EDID", f"SentientLESceneHold{slot}")
        data += sub(b"PKDT", bytes.fromhex("000000001204020000000000"))
        data += sub(b"PSDT", bytes.fromhex("ffff00ffff00000000000000"))
        data += integer(b"QNAM", HOLD_QUEST_ID)
        data += sub(b"PKCU", pack("<III", 1, 0x000530D0, 5))
        data += text(b"ANAM", "Location") + sub(b"PLDT", pack("<III", 8, target_slot, 12))
        data += sub(b"UNAM", bytes(1)) + sub(b"XNAM", bytes([6]))
        for tag in (b"POBA", b"POEA", b"POCA"):
            data += sub(tag) + integer(b"INAM", 0) + sub(b"PDTO", bytes(8))
        packages.append(record(b"PACK", package_id, data))
    for slot in range(HOLD_SLOTS):
        quest += alias(HOLD_SLOTS + slot, f"Spot{slot}")
    return record(b"QUST", HOLD_QUEST_ID, quest), b"".join(packages)


def stage_hold(source):
    if b"SentientLESceneHoldQuest\0" in source:
        return source
    if source[:4] != b"TES4" or b"SentientLEApproachQuest\0" not in source:
        raise ValueError("Expected the installed LE travel plugin")
    end_header = HEADER + unpack_from("<I", source, 4)[0]
    header = bytearray(source[:end_header])
    count, next_id = unpack_from("<II", header, HEADER + 10)
    if next_id > (HOLD_QUEST_ID & 0xFFFFFF):
        raise ValueError("Reserved scene hold IDs may be occupied")
    quest, packages = hold_records()
    additions = {b"QUST": quest, b"PACK": packages}
    groups = []
    pos = end_header
    while pos < len(source):
        tag, size, label = unpack_from("<4sI4s", source, pos)
        if tag != b"GRUP" or size < HEADER or pos + size > len(source):
            raise ValueError("Unexpected top-level record in Sentient.esp")
        data = source[pos:pos + size]
        extra = additions.pop(label, b"")
        if extra:
            updated = bytearray(data)
            pack_into("<I", updated, 4, size + len(extra))
            data = bytes(updated) + extra
        groups.append(data)
        pos += size
    if additions:
        raise ValueError("Expected existing quest and package groups")
    pack_into("<II", header, HEADER + 10, count + 1 + HOLD_SLOTS,
              (HOLD_PACKAGE_BASE & 0xFFFFFF) + HOLD_SLOTS)
    return bytes(header) + b"".join(groups)


def stage(source):
    if source[:4] != b"TES4" or source[HEADER:HEADER + 6] != b"HEDR\x0c\x00":
        raise ValueError("Expected a Skyrim LE plugin header")
    end_header = HEADER + unpack_from("<I", source, 4)[0]
    header = bytearray(source[:end_header])
    count, next_id = unpack_from("<II", header, HEADER + 10)
    if b"SentientLEApproachQuest\0" in source and b"SentientLEApproachTravel\0" in source:
        return source.replace(OLD_PLDT, b"PLDT\x0c\x00" + pack("<III", 8, 0, ARRIVE_RADIUS))
    if next_id > (QUEST_ID & 0xFFFFFF) or b"SentientLEApproach" in source:
        raise ValueError("Reserved travel form IDs may be occupied")
    quest, travel = travel_records()
    groups = []
    pos = end_header
    inserted = False
    while pos < len(source):
        tag, size, label = unpack_from("<4sI4s", source, pos)
        if tag != b"GRUP" or size < HEADER or pos + size > len(source):
            raise ValueError("Unexpected top-level record in Sentient.esp")
        if label == b"PACK":
            raise ValueError("Expected the voice plugin to have no package group")
        data = source[pos:pos + size]
        if label == b"QUST":
            if inserted:
                raise ValueError("Multiple quest groups")
            data = group(label, data[HEADER:] + quest)
            inserted = True
        groups.append(data)
        pos += size
    if not inserted:
        raise ValueError("Voice quest group missing")
    pack_into("<II", header, HEADER + 10, count + 2, (PACKAGE_ID & 0xFFFFFF) + 1)
    return bytes(header) + b"".join(groups) + group(b"PACK", travel)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--scene-hold", action="store_true")
    args = parser.parse_args()
    if args.source.resolve() == args.output.resolve():
        parser.error("Stage to a separate path")
    builder = stage_hold if args.scene_hold else stage
    args.output.write_bytes(builder(args.source.read_bytes()))


if __name__ == "__main__":
    main()
