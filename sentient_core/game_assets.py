"""Read authentic Skyrim LE artwork, constellations, banners, murals, maps, and book illustrations
at runtime from the player's own Data\\ BSAs for the Web Control Panel.

Reads loose files under ``Data\\`` first, then ``Skyrim - Textures.bsa``, ``Skyrim - Interface.bsa``,
``Dawnguard.bsa``, ``Dragonborn.bsa``, and ``HearthFires.bsa`` (BSA version 104, including embedded
filenames ``flags & 0x100``). Passes embedded ``.png`` files straight through and decodes ``.dds``
(DXT1/DXT3/DXT5 and uncompressed, mipmap-aware for fast UI delivery) and ``.tga`` to PNG using the
Python standard library only. Nothing is extracted to disk and zero Bethesda art ships with the mod.
"""
from __future__ import annotations

import math
import os
import struct
import threading
import zlib
from pathlib import Path
from typing import Optional


class Tes4Bsa:
    """Minimal reader for Skyrim LE / TES4 BSA archives (version 103/104, including flags=0x107)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.index: dict[str, tuple[int, int, bool]] = {}
        with open(path, "rb") as fh:
            head = fh.read(36)
            magic, version, folder_offset, flags, folders, files, folder_names, file_names, _ff = struct.unpack(
                "<4sIIIIIIII", head
            )
            if magic != b"BSA\x00" or version not in (103, 104):
                raise ValueError(f"{path.name} is not a supported BSA v103/104 archive")
            self.compressed_default = bool(flags & 0x4)
            self.embedded_names = version == 104 and bool(flags & 0x100)
            fh.seek(folder_offset)
            folder_recs = [struct.unpack("<QII", fh.read(16))[1] for _ in range(folders)]
            block = fh.read(folders + folder_names + 16 * files)
            names = fh.read(file_names).split(b"\x00")
        pos = 0
        n = 0
        for count in folder_recs:
            nlen = block[pos]
            folder = block[pos + 1 : pos + nlen].rstrip(b"\x00").decode("cp1252", "replace").lower()
            pos += 1 + nlen
            for _ in range(count):
                size, offset = struct.unpack_from("<II", block, pos + 8)
                pos += 16
                name = names[n].decode("cp1252", "replace").lower() if n < len(names) else ""
                n += 1
                compressed = self.compressed_default != bool(size & 0x40000000)
                self.index[f"{folder}\\{name}"] = (offset, size & 0x3FFFFFFF, compressed)

    def read(self, name: str) -> Optional[bytes]:
        hit = self.index.get(name.lower())
        if not hit:
            return None
        offset, size, compressed = hit
        with open(self.path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(size)
        if self.embedded_names and data:
            data = data[1 + data[0] :]
        if compressed and len(data) > 4:
            return zlib.decompress(data[4:])
        return data


def _rgb565(c: int) -> tuple[int, int, int]:
    r = (c >> 11) & 0x1F
    g = (c >> 5) & 0x3F
    b = c & 0x1F
    return (r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)


def _palette(block: bytes, dxt1: bool) -> list[bytes]:
    c0, c1 = struct.unpack_from("<HH", block)
    p0, p1 = _rgb565(c0), _rgb565(c1)
    if c0 > c1 or not dxt1:
        p2 = tuple((2 * a + b) // 3 for a, b in zip(p0, p1))
        p3 = tuple((a + 2 * b) // 3 for a, b in zip(p0, p1))
        return [bytes(p0 + (255,)), bytes(p1 + (255,)), bytes(p2 + (255,)), bytes(p3 + (255,))]
    p2 = tuple((a + b) // 2 for a, b in zip(p0, p1))
    return [bytes(p0 + (255,)), bytes(p1 + (255,)), bytes(p2 + (255,)), b"\x00\x00\x00\x00"]


def _bc4_values(block: bytes) -> list[int]:
    low, high = block[0], block[1]
    if low > high:
        palette = [low, high] + [((7 - i) * low + i * high) // 7 for i in range(1, 7)]
    else:
        palette = [low, high] + [((5 - i) * low + i * high) // 5 for i in range(1, 5)] + [0, 255]
    bits = int.from_bytes(block[2:8], "little")
    return [palette[(bits >> (3 * i)) & 7] for i in range(16)]


def _decode_dds(data: bytes, *, max_dim: int = 768, opaque: bool = False) -> tuple[int, int, bytearray]:
    if data[:4] != b"DDS ":
        raise ValueError("not a DDS file")
    flags, height, width, _pitch, _depth, mip_count = struct.unpack_from("<IIIIII", data, 8)
    pf_flags, fourcc, bitcount, rmask, gmask, bmask, amask = struct.unpack_from("<I4sIIIII", data, 80)
    pos = 128
    mips = mip_count if (flags & 0x20000) and mip_count > 1 else 1

    if pf_flags & 0x4:
        kind = fourcc.decode("ascii", "replace")
        bc5 = kind in ("ATI2", "BC5U")
        if not bc5 and kind not in ("DXT1", "DXT3", "DXT5"):
            raise ValueError(f"unsupported DDS format {kind}")
        block_size = 8 if kind == "DXT1" else 16
        # Jump straight to the first mipmap <= max_dim for instant UI decoding (<20ms)
        lvl = 0
        while lvl + 1 < mips and max(width, height) > max_dim and width >= 8 and height >= 8:
            bw = max(1, (width + 3) // 4)
            bh = max(1, (height + 3) // 4)
            next_pos = pos + bw * bh * block_size
            next_bw = max(1, ((width // 2) + 3) // 4)
            next_bh = max(1, ((height // 2) + 3) // 4)
            if next_pos + next_bw * next_bh * block_size > len(data):
                break
            pos = next_pos
            width = max(1, width // 2)
            height = max(1, height // 2)
            lvl += 1

        out = bytearray(width * height * 4)
        stride = width * 4
        for by in range(0, height, 4):
            rows = min(4, height - by)
            for bx in range(0, width, 4):
                block = data[pos : pos + block_size]
                pos += block_size
                if len(block) < block_size:
                    return width, height, out
                cols = min(4, width - bx)
                if bc5:
                    red, green = _bc4_values(block[:8]), _bc4_values(block[8:])
                    for y in range(rows):
                        offset = (by + y) * stride + bx * 4
                        for x in range(cols):
                            i = y * 4 + x
                            r, g = red[i], green[i]
                            z = math.sqrt(max(0, 127.5 ** 2 - (r - 127.5) ** 2 - (g - 127.5) ** 2))
                            out[offset:offset + 4] = bytes((r, g, round(127.5 + z), 255))
                            offset += 4
                    continue
                if kind == "DXT1":
                    pal = _palette(block, not opaque)
                    bits = int.from_bytes(block[4:8], "little")
                    alphas = None
                else:
                    pal = _palette(block[8:], False)
                    bits = int.from_bytes(block[12:16], "little")
                    if opaque:
                        alphas = None
                    elif kind == "DXT3":
                        raw = int.from_bytes(block[:8], "little")
                        alphas = [((raw >> (4 * i)) & 0xF) * 17 for i in range(16)]
                    else:
                        alphas = _bc4_values(block[:8])
                for y in range(rows):
                    o = (by + y) * stride + bx * 4
                    for x in range(cols):
                        i = y * 4 + x
                        px = pal[(bits >> (2 * i)) & 3]
                        if alphas is not None:
                            px = px[:3] + bytes((alphas[i],))
                        elif opaque:
                            px = px[:3] + b"\xff"
                        out[o : o + 4] = px
                        o += 4
        return width, height, out

    if not (pf_flags & 0x40) or bitcount not in (24, 32):
        raise ValueError("unsupported uncompressed DDS")

    def channel(px: int, mask: int) -> int:
        if not mask:
            return 255
        shift = (mask & -mask).bit_length() - 1
        top = mask >> shift
        return ((px & mask) >> shift) * 255 // top

    step = bitcount // 8
    out = bytearray(width * height * 4)
    for i in range(width * height):
        px = int.from_bytes(data[pos : pos + step], "little")
        pos += step
        a_val = 255 if (opaque or not (pf_flags & 0x1)) else channel(px, amask)
        out[i * 4 : i * 4 + 4] = bytes((channel(px, rmask), channel(px, gmask), channel(px, bmask), a_val))
    return width, height, out


def _decode_tga(data: bytes) -> tuple[int, int, bytearray]:
    id_len, cmap_type, img_type = data[0], data[1], data[2]
    width, height, bpp, desc = struct.unpack_from("<HHBB", data, 12)
    if cmap_type != 0 or img_type not in (2, 3, 10, 11) or bpp not in (8, 24, 32):
        raise ValueError("unsupported TGA")
    pos = 18 + id_len
    step = bpp // 8
    pixels: list[bytes] = []
    total = width * height
    if img_type in (2, 3):
        for _ in range(total):
            pixels.append(data[pos : pos + step])
            pos += step
    else:
        while len(pixels) < total:
            head = data[pos]
            pos += 1
            run = (head & 0x7F) + 1
            if head & 0x80:
                px = data[pos : pos + step]
                pos += step
                pixels.extend([px] * run)
            else:
                for _ in range(run):
                    pixels.append(data[pos : pos + step])
                    pos += step
    out = bytearray(total * 4)
    top_down = bool(desc & 0x20)
    for i, px in enumerate(pixels[:total]):
        x, y = i % width, i // width
        if not top_down:
            y = height - 1 - y
        o = (y * width + x) * 4
        if step == 1:
            out[o : o + 4] = bytes((px[0], px[0], px[0], 255))
        else:
            out[o : o + 4] = bytes((px[2], px[1], px[0], px[3] if step == 4 else 255))
    return width, height, out


def _encode_png(width: int, height: int, rgba: bytearray) -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    stride = width * 4
    raw = b"".join(b"\x00" + bytes(rgba[y * stride : (y + 1) * stride]) for y in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


# Curated Skyrim LE artwork routes. Every panel page gets its own backdrop and its own framed
# feature piece, all read live from the player's Skyrim LE archives. Each path below was checked
# against Skyrim - Textures.bsa / Dawnguard.bsa / Dragonborn.bsa / HearthFires.bsa on 2026-12-02.
_B = "textures\\interface\\books\\"
_LOGICAL_ROUTES: dict[str, str] = {
    # Skills-menu skies and star art (Skyrim - Textures.bsa, textures\interface)
    "hero/nebula": "textures\\interface\\intfullnebulapanarama01.dds",
    "hero/nebula_alt": "textures\\interface\\intfullnebulapanarama02.dds",
    "hero/nebula_wide": "textures\\interface\\intfullnebulapanarama.dds",
    "hero/constellations": "textures\\interface\\intconstellationimages.dds",
    "hero/eye": "textures\\interface\\inteyeconst.dds",
    "hero/sovngarde": "textures\\sky\\sovngardenebula01.dds",
    "hero/alduins_wall": "textures\\architecture\\skyhaventemple\\skyhavenremanswall02.dds",
    "tile/stars": "textures\\interface\\intstarstile01.dds",
    "glow/perk_star": "textures\\interface\\intperkstars01.dds",
    "emblem/dragon": "textures\\interface\\objects\\logo01_d.dds",
    "emblem/imperial_book": _B + "kbemblem.png",
    "emblem/seal": "textures\\architecture\\solitude\\sbanner01.dds",

    # One feature piece per panel page (11 pages, no repeats)
    "page/overview": _B + "map_illustration\\skyrim map_sky haven temple.png",
    "page/character": _B + "constellation\\the warrior.png",
    "page/magic": _B + "arcane scribblings\\arcane01.png",
    "page/inventory": _B + "dlc01chalicepicture.png",
    "page/quests": _B + "dunriverwoodtreasmap.png",
    "page/map": "textures\\clutter\\quest\\tgmap.dds",
    "page/legend": _B + "ndpainting.png",
    "page/chronicle": _B + "dlc1ld_mapsmall.png",
    "page/people": "textures\\clutter\\signbanneredmare01.dds",
    "page/saves": _B + "byohhub.png",
    "page/settings": _B + "dlc01puzzleresonator01.png",
    "page/system": _B + "woodenmask.png",

    # Full-colour scenes and maps
    "scene/painting": _B + "ndpainting.png",
    "scene/chalice": _B + "dlc01chalicepicture.png",
    "scene/house_plan": _B + "byohhub.png",
    "scene/longhouse": _B + "byohlonghouse_left.png",
    "scene/porch": _B + "byohporch_left.png",
    "scene/tower": _B + "byohtower_left.png",
    "map/skyrim": _B + "map_illustration\\skyrim map_sky haven temple.png",
    "map/tamriel": "textures\\clutter\\quest\\tgshippingmap.dds",
    "map/burial": "textures\\clutter\\dragonmap\\dragonparchment_d.dds",
    "map/sketch": _B + "dlc1ld_mapsmall.png",
    "map/dragonstone": "textures\\clutter\\dragonmap\\dragonmap_d.dds",

    # Parchment & carved trim surfaces
    "surface/parchment": "textures\\clutter\\books\\largebookpaper01.dds",
    "surface/parchment_large": "textures\\clutter\\books\\largebookpaper01.dds",
    "surface/handwriting": "textures\\clutter\\books\\book01paper.dds",
    "surface/dragon_parchment": "textures\\clutter\\dragonmap\\dragonparchment_d.dds",
    "surface/nordic_trim": "textures\\dungeons\\hallmurallintel01.dds",
    "surface/sovngarde_trim": "textures\\architecture\\sovngarde\\sovcarving01.dds",

    # All 13 Standing Stone constellation woodcuts
    "stone/warrior": _B + "constellation\\the warrior.png",
    "stone/mage": _B + "constellation\\the mage.png",
    "stone/thief": _B + "constellation\\the thief.png",
    "stone/lover": _B + "constellation\\the lover.png",
    "stone/lord": _B + "constellation\\the lord.png",
    "stone/lady": _B + "constellation\\the lady.png",
    "stone/steed": _B + "constellation\\the steed.png",
    "stone/atronach": _B + "constellation\\the atronach.png",
    "stone/apprentice": _B + "constellation\\the apprentice.png",
    "stone/ritual": _B + "constellation\\the ritual.png",
    "stone/shadow": _B + "constellation\\the shadow.png",
    "stone/tower": _B + "constellation\\the tower.png",
    "stone/serpent": _B + "constellation\\the serpent.png",

    # Hold, faction and guild banners. citybannermarkarth01.dds is a Bethesda placeholder that
    # only says "MARKARTH", so Markarth uses the real green ram banner from the city itself.
    "banner/whiterun": "textures\\clutter\\citybannerwhiterun01.dds",
    "banner/solitude": "textures\\clutter\\citybannersolitude01.dds",
    "banner/haafingar": "textures\\clutter\\citybannersolitude01.dds",
    "banner/windhelm": "textures\\architecture\\windhelm\\sonsofskyrimfancybanner.dds",
    "banner/eastmarch": "textures\\architecture\\windhelm\\sonsofskyrimfancybanner.dds",
    "banner/stormcloak": "textures\\architecture\\windhelm\\sonsofskyrimfancybanner.dds",
    "banner/imperial": "textures\\architecture\\solitude\\sbanner01.dds",
    "banner/riften": "textures\\clutter\\citybannerriften01.dds",
    "banner/the_rift": "textures\\clutter\\citybannerriften01.dds",
    "banner/markarth": "textures\\architecture\\markarth\\mrkbanner01.dds",
    "banner/the_reach": "textures\\architecture\\markarth\\mrkbanner01.dds",
    "banner/winterhold": "textures\\clutter\\citybannerwinterhold01.dds",
    "banner/falkreath": "textures\\clutter\\citybannerfalkreath01.dds",
    "banner/dawnstar": "textures\\clutter\\citybannerdawnstar01.dds",
    "banner/the_pale": "textures\\clutter\\citybannerdawnstar01.dds",
    "banner/morthal": "textures\\clutter\\citybannerhjaalmarch01.dds",
    "banner/hjaalmarch": "textures\\clutter\\citybannerhjaalmarch01.dds",
    "banner/solstheim": "textures\\dlc02\\clutter\\dlc2banner02.dds",
    "banner/raven_rock": "textures\\dlc02\\clutter\\dlc2banner02.dds",
    "banner/greybeards": "textures\\clutter\\citybannerhighhrothgard01.dds",
    "banner/high_hrothgar": "textures\\clutter\\citybannerhighhrothgard01.dds",
    "banner/thieves_guild": "textures\\clutter\\tgbanner01.dds",
    "banner/dawnguard": "textures\\dlc01\\architecture\\dawnguard\\dbanner01.dds",
    "banner/sovngarde": "textures\\architecture\\sovngarde\\sovngardebanner01.dds",

    # Ancient Nordic hall murals
    "mural/dragon": "textures\\dungeons\\hallmuraldragon01.dds",
    "mural/wolf": "textures\\dungeons\\hallmuralwolf01.dds",
    "mural/bear": "textures\\dungeons\\hallmuralbear01.dds",
    "mural/owl": "textures\\dungeons\\hallmuralowl01.dds",
    "mural/hawk": "textures\\dungeons\\hallmuralhawk01.dds",
    "mural/fox": "textures\\dungeons\\hallmuralfox01.dds",
    "mural/moth": "textures\\dungeons\\hallmuralmoth01.dds",

    # Book illustrations, relics and creature sketches
    "relic/nightingale": _B + "nightingale.png",
    "relic/dark_brotherhood": _B + "dbhand.png",
    "relic/dragon_priest_mask": _B + "woodenmask.png",
    "relic/gauldur_amulet": _B + "gaulduramulet.png",
    "relic/vampire_face": _B + "dlc1puzzlevampireface.png",
    "relic/resonator": _B + "dlc01puzzleresonator01.png",
    "relic/karliah": _B + "karliah_alias.png",
    "relic/labyrinth": _B + "labyrinthdrawing.png",
    "relic/daedric_0": _B + "daedric artifact book\\daedric artifac00.png",
    "relic/daedric_1": _B + "daedric artifact book\\daedric artifact01.png",
    "relic/arcane_0": _B + "arcane scribblings\\arcane00.png",
    "relic/arcane_1": _B + "arcane scribblings\\arcane01.png",
    "relic/arcane_2": _B + "arcane scribblings\\arcane02.png",
    "relic/dwemer_lock": _B + "dlc01arkngthamzpuzzlesolution.png",
    "relic/dwemer_gears": _B + "dlc2fahlbtharzjournal01.png",
    "relic/dwemer_gears_2": _B + "dlc2fahlbtharzjournal02.png",
    "relic/dwemer_gears_3": _B + "dlc2fahlbtharzjournal03.png",
    "relic/gratian_boat": _B + "dlc02gratianboat.png",
    "relic/gratian_door": _B + "dlc02gratiandoor.png",
    "relic/gratian_sword": _B + "dlc02gratiansword.png",
    "relic/lockpick": "textures\\interface\\objects\\lockpicking\\skeletonkeylockpicking.dds",
    "relic/shipping_map": "textures\\clutter\\quest\\tgshippingmap.dds",
    "relic/treasure_whiterun": _B + "dunwhiteruntreasmap.png",
    "relic/treasure_riverwood": _B + "dunriverwoodtreasmap.png",
    "relic/treasure_solitude": _B + "dunsollighthousetreasmap.png",
    "relic/treasure_dragon_bridge": _B + "dundragonbridgetreasmap.png",
    "relic/treasure_valtheim": _B + "dunvaltheimtreasmap.png",
    "creature/frostbite_spider": _B + "frostbitespider.png",
    "creature/troll": _B + "trollbook.png",
    "creature/horker": _B + "horkerhead.png",
    "creature/horker_hunt": _B + "horkerscene.png",

    # Shop & inn signs (the shield is cropped out of each sign atlas)
    "sign/bannered_mare": "textures\\clutter\\signbanneredmare01.dds",
    "sign/drunken_huntsman": "textures\\clutter\\signdrunkenhuntsman.dds",
    "sign/ragged_flagon": "textures\\clutter\\signraggedflagon01.dds",
    "sign/alchemy": "textures\\clutter\\signalchemyshop01.dds",
    "sign/general_goods": "textures\\clutter\\signgeneralgoods01.dds",
    "sign/fletcher": "textures\\clutter\\signage\\solitude\\sfletcher.dds",
    "sign/radiant_raiment": "textures\\clutter\\signage\\solitude\\sradientraiments.dds",
    "sign/angeline": "textures\\clutter\\signage\\solitude\\sangelinearomatics.dds",
    "sign/bits_and_pieces": "textures\\clutter\\signage\\solitude\\sbitsandpices.dds",
    "sign/winking_skeever": "textures\\clutter\\signage\\solitude\\swinkingskeever.dds",
    "sign/pawnshop": "textures\\clutter\\signage\\riften\\signrtpawnshop01.dds",
    "sign/honningbrew": "textures\\clutter\\signhonningbrewmeadery01.dds",
    "sign/blackbriar": "textures\\clutter\\signage\\riften\\signrtblackbriarmeadery01.dds",
    "sign/bee_and_barb": "textures\\clutter\\signage\\riften\\signrtbeeandbarb01.dds",
    "sign/candlehearth": "textures\\clutter\\signcandlehearthinn01.dds",
    "sign/stables": "textures\\clutter\\signstables01.dds",
    "sign/fishery": "textures\\clutter\\signage\\riften\\signrtfishery01.dds",

    # Thieves Guild shadowmarks (sidebar and badge icons)
    "shadowmark/guild": _B + "shadowmarks\\smguildmember01.png",
    "shadowmark/safe": _B + "shadowmarks\\smsafe01.png",
    "shadowmark/danger": _B + "shadowmarks\\smdanger01.png",
    "shadowmark/loot": _B + "shadowmarks\\smloot01.png",
    "shadowmark/fence": _B + "shadowmarks\\smfence01.png",
    "shadowmark/cache": _B + "shadowmarks\\smcache01.png",
    "shadowmark/protected": _B + "shadowmarks\\smprotected01.png",
    "shadowmark/escape": _B + "shadowmarks\\smescape01.png",

    # Botanical book plates
    "flora/deathbell": _B + "alchemy ingredients\\deathbell.png",
    "flora/jazbay": _B + "alchemy ingredients\\jazbay.png",
    "flora/tundra_cotton": _B + "alchemy ingredients\\tundracotton.png",
    "flora/moth_wing": _B + "alchemy ingredients\\mothwing.png",
    "flora/bleeding_crown": _B + "alchemy ingredients\\bleedingcrown.png",
    "flora/dragonfly": _B + "alchemy ingredients\\dragonfly.png",
    "flora/hagraven_claw": _B + "alchemy ingredients\\hagravenclaw.png",
    "flora/wolfsbane": _B + "alchemy ingredients\\wolfsbane.png",

    # Sidebar navigation marks, one per page
    "nav/overview": _B + "shadowmarks\\smguildmember01.png",
    "nav/character": _B + "shadowmarks\\smprotected01.png",
    "nav/magic": _B + "nightingale.png",
    "nav/inventory": _B + "shadowmarks\\smloot01.png",
    "nav/quests": _B + "shadowmarks\\smcache01.png",
    "nav/map": _B + "shadowmarks\\smempty01.png",
    "nav/legend": _B + "dbhand.png",
    "nav/chronicle": _B + "shadowmarks\\smescape01.png",
    "nav/people": _B + "shadowmarks\\smfence01.png",
    "nav/saves": _B + "shadowmarks\\smsafe01.png",
    "nav/settings": _B + "shadowmarks\\smdanger01.png",
    "nav/system": _B + "woodenmask.png",
}

# Per-route image treatment for DDS atlases: crop = (x0, y0, x1, y1) as fractions of the decoded
# image, alpha_test = cut-out threshold (Skyrim cloth uses alpha testing, not blending),
# opaque = ignore the alpha channel (it holds gloss or burn masks on these textures).
_SIGN_CROP = (0.0, 0.0, 0.835, 0.985)
_ROUTE_FX: dict[str, dict[str, object]] = {
    "banner/solitude": {"crop": (0.16, 0.0, 1.0, 1.0)},
    "banner/haafingar": {"crop": (0.16, 0.0, 1.0, 1.0)},
    "banner/windhelm": {"crop": (0.5, 0.0, 1.0, 1.0)},
    "banner/eastmarch": {"crop": (0.5, 0.0, 1.0, 1.0)},
    "banner/stormcloak": {"crop": (0.5, 0.0, 1.0, 1.0)},
    "banner/imperial": {"crop": (0.0, 0.0, 0.49, 1.0)},
    "emblem/seal": {"crop": (0.07, 0.16, 0.43, 0.80), "alpha_test": 8},
    "banner/markarth": {"crop": (0.0, 0.0, 0.42, 1.0)},
    "banner/the_reach": {"crop": (0.0, 0.0, 0.42, 1.0)},
    "map/tamriel": {"crop": (0.0, 0.0, 1.0, 0.72), "opaque": True},
    "relic/shipping_map": {"crop": (0.0, 0.0, 1.0, 0.72), "opaque": True},
    "map/burial": {"crop": (0.0, 0.04, 0.79, 0.98), "opaque": True},
    "map/dragonstone": {"crop": (0.0, 0.0, 0.5, 1.0), "opaque": True},
    "page/map": {"opaque": True},
    "surface/dragon_parchment": {"crop": (0.0, 0.04, 0.79, 0.98), "opaque": True},
    "surface/parchment": {"crop": (0.01, 0.01, 0.71, 0.99), "opaque": True},
    "surface/parchment_large": {"crop": (0.01, 0.01, 0.71, 0.99), "opaque": True},
    "surface/handwriting": {"crop": (0.01, 0.01, 0.53, 0.99), "opaque": True},
    "page/people": {"crop": _SIGN_CROP, "opaque": True},
}

# Surface textures where DDS alpha holds specular/normal gloss rather than transparency
_OPAQUE_SURFACES = frozenset({
    "textures\\architecture\\skyhaventemple\\skyhavenremanswall02.dds",
    "textures\\dungeons\\hallmuraldragon01.dds",
    "textures\\dungeons\\hallmuralwolf01.dds",
    "textures\\dungeons\\hallmuralbear01.dds",
    "textures\\dungeons\\hallmuralowl01.dds",
    "textures\\dungeons\\hallmuralhawk01.dds",
    "textures\\dungeons\\hallmuralfox01.dds",
    "textures\\dungeons\\hallmuralmoth01.dds",
    "textures\\dungeons\\hallmurallintel01.dds",
    "textures\\architecture\\sovngarde\\sovcarving01.dds",
    "textures\\clutter\\books\\book01paper.dds",
    "textures\\clutter\\books\\largebookpaper01.dds",
    "textures\\clutter\\dragonmap\\dragonmap_d.dds",
    "textures\\clutter\\dragonmap\\dragonparchment_d.dds",
    "textures\\clutter\\quest\\tgshippingmap.dds",
    "textures\\interface\\intfullnebulapanarama.dds",
    "textures\\interface\\intfullnebulapanarama01.dds",
    "textures\\interface\\intfullnebulapanarama02.dds",
    "textures\\interface\\inteyeconst.dds",
})

_WIDE_HERO_TEXTURES = frozenset({
    "textures\\interface\\intfullnebulapanarama.dds",
    "textures\\interface\\intfullnebulapanarama01.dds",
    "textures\\interface\\intfullnebulapanarama02.dds",
    "textures\\interface\\intconstellationimages.dds",
    "textures\\architecture\\skyhaventemple\\skyhavenremanswall02.dds",
    "textures\\clutter\\dragonmap\\dragonparchment_d.dds",
    "textures\\clutter\\quest\\tgshippingmap.dds",
})

_ALLOWED_PREFIXES = (
    "textures\\interface\\",
    "textures\\clutter\\",
    "textures\\dungeons\\hallmural",
    "textures\\architecture\\",
    "textures\\dlc01\\",
    "textures\\dlc02\\",
    "textures\\sky\\",
    "textures\\armor\\amuletsandrings\\",
)


def _route_fx(key: str, resolved: str) -> dict[str, object]:
    """Image treatment for one route: explicit entry, else banner cut-out / sign crop / opaque surface."""
    fx: dict[str, object] = dict(_ROUTE_FX.get(key, {}))
    if key.startswith("banner/"):
        fx.setdefault("alpha_test", 8)
    if key.startswith("sign/"):
        fx.setdefault("crop", _SIGN_CROP)
        fx.setdefault("opaque", True)
    if resolved in _OPAQUE_SURFACES:
        fx.setdefault("opaque", True)
    return fx


def _apply_fx(width: int, height: int, rgba: bytearray, fx: dict[str, object]) -> tuple[int, int, bytearray]:
    crop = fx.get("crop")
    if isinstance(crop, tuple) and len(crop) == 4:
        x0 = max(0, min(width - 1, int(round(float(crop[0]) * width))))
        y0 = max(0, min(height - 1, int(round(float(crop[1]) * height))))
        x1 = max(x0 + 1, min(width, int(round(float(crop[2]) * width))))
        y1 = max(y0 + 1, min(height, int(round(float(crop[3]) * height))))
        stride = width * 4
        out = bytearray()
        for y in range(y0, y1):
            out += rgba[y * stride + x0 * 4 : y * stride + x1 * 4]
        width, height, rgba = x1 - x0, y1 - y0, out
    if fx.get("opaque"):
        rgba[3::4] = b"\xff" * (width * height)
    else:
        threshold = fx.get("alpha_test")
        if isinstance(threshold, int):
            table = bytes(255 if v >= threshold else 0 for v in range(256))
            rgba[3::4] = bytes(rgba[3::4]).translate(table)
    return width, height, rgba


class GameAssets:
    """Locate a Skyrim LE asset by logical route or safe Data\\ path and return PNG bytes."""

    MAX_CACHE = 400

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.data_dir = self.root / "Data"
        self._archives: Optional[list[Tes4Bsa]] = None
        self._cache: dict[str, Optional[bytes]] = {}
        self._lock = threading.Lock()
        self._load_lock = threading.Lock()

    def _load_archives(self) -> list[Tes4Bsa]:
        with self._load_lock:
            if self._archives is not None:
                return self._archives
            archives: list[Tes4Bsa] = []
            if self.data_dir.is_dir():
                preferred = [
                    "skyrim - textures.bsa",
                    "skyrim - interface.bsa",
                    "dawnguard.bsa",
                    "dragonborn.bsa",
                    "hearthfires.bsa",
                ]
                found = [
                    p for p in self.data_dir.glob("*.bsa")
                    if not any(
                        skip in p.name.lower()
                        for skip in ("voices", "sounds", "meshes", "animations", "shaders", "invalidation", "highrestexturepack")
                    )
                ]
                found.sort(key=lambda p: (preferred.index(p.name.lower()) if p.name.lower() in preferred else 99, p.name.lower()))
                for bsa in found:
                    try:
                        archives.append(Tes4Bsa(bsa))
                    except Exception:
                        continue
            self._archives = archives
            return archives

    def resolve_logical(self, key: str) -> Optional[str]:
        clean = str(key or "").strip().lower().strip("/")
        if not clean or ".." in clean or ":" in clean:
            return None
        if clean in _LOGICAL_ROUTES:
            return _LOGICAL_ROUTES[clean]
        if clean.startswith("letter/") and len(clean) == 8 and clean[7].isalpha():
            return f"textures\\interface\\books\\illuminated_letters\\{clean[7]}_letter.png"
        if clean.startswith("stone/"):
            slug = clean[6:].replace("_", " ").replace("-", " ").strip()
            for prefix in ("the ", ""):
                cand = f"textures\\interface\\books\\constellation\\{prefix}{slug}.png"
                if self._read_raw(cand) is not None:
                    return cand
        if clean.startswith("banner/"):
            slug = clean[7:].replace("-", "_").replace(" ", "_").strip()
            return _LOGICAL_ROUTES.get(f"banner/{slug}", _LOGICAL_ROUTES["banner/greybeards"])
        if clean.startswith("flora/"):
            slug = clean[6:].replace("_", "").replace("-", "").replace(" ", "").strip()
            if slug.isalnum():
                return f"{_B}alchemy ingredients\\{slug}.png"
        norm = clean.replace("/", "\\").lstrip("\\")
        if norm.startswith("raw\\"):
            norm = norm[4:]
            if norm.startswith("textures\\"):
                return norm
        if any(norm.startswith(p) for p in _ALLOWED_PREFIXES):
            return norm
        return None

    @staticmethod
    def candidates(game_path: str) -> list[str]:
        p = str(game_path or "").strip().lower().replace("/", "\\").lstrip("\\")
        if not p or ".." in p or ":" in p:
            return []
        stem, ext = os.path.splitext(p)
        exts = [ext] if ext else []
        exts += [e for e in (".png", ".dds", ".tga") if e not in exts]
        bases = [stem] if stem.startswith("textures\\") else ["textures\\" + stem, stem]
        return [b + e for b in bases for e in exts]

    def _read_raw(self, game_path: str) -> Optional[tuple[str, bytes]]:
        for cand in self.candidates(game_path):
            loose = self.data_dir / cand.replace("\\", os.sep)
            if loose.is_file():
                try:
                    return cand, loose.read_bytes()
                except OSError:
                    pass
        for cand in self.candidates(game_path):
            for archive in self._load_archives():
                data = archive.read(cand)
                if data:
                    return cand, data
        return None

    def png(self, key_or_path: str) -> Optional[bytes]:
        key = str(key_or_path or "").strip().lower().strip("/")
        resolved = self.resolve_logical(key)
        if not resolved:
            return None
        map_texture = key.startswith("raw/textures/")
        fx = {} if map_texture else _route_fx(key, resolved)
        max_dim = 4096 if map_texture else (1024 if resolved in _WIDE_HERO_TEXTURES else 512)
        cache_key = f"map/{resolved}" if map_texture else (f"{resolved}|{sorted(fx.items())}" if fx else resolved)
        with self._lock:
            if cache_key in self._cache:
                return self._cache[cache_key]
        result: Optional[bytes] = None
        try:
            raw = self._read_raw(resolved)
            if raw:
                name, data = raw
                if data[:8] == b"\x89PNG\r\n\x1a\n":
                    result = data
                elif name.endswith(".dds"):
                    w, h, rgba = _decode_dds(data, max_dim=max_dim, opaque=bool(fx.get("opaque")))
                    if w and h:
                        w, h, rgba = _apply_fx(w, h, rgba, fx)
                        result = _encode_png(w, h, rgba)
                elif name.endswith(".tga"):
                    w, h, rgba = _decode_tga(data)
                    if w and h:
                        w, h, rgba = _apply_fx(w, h, rgba, fx)
                        result = _encode_png(w, h, rgba)
        except Exception:
            result = None
        with self._lock:
            if len(self._cache) >= self.MAX_CACHE:
                self._cache.clear()
            self._cache[cache_key] = result
        return result

    def prewarm(self, keys: Optional[list[str]] = None) -> int:
        """Decode the panel's artwork once in the background so the first page view is instant."""
        done = 0
        for key in keys or self.list_routes():
            if self.png(key):
                done += 1
        return done

    def list_routes(self) -> list[str]:
        return sorted(_LOGICAL_ROUTES.keys())
