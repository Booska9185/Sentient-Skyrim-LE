"""Creation Engine FaceGen ``.lip`` encoder, decoder, and WAV normalizer for Skyrim LE, Skyrim SE, and Fallout 4.

Binary layout verified directly against vanilla archives and executables:
- Skyrim LE (Skyrim - Voices.bsa) & Skyrim SE (Skyrim - Voices_en0.bsa):
  * Outer 12-byte header: ``<3I`` = ``(1, 28 + 132*N, 13)``
  * Zero-RLE inner payload: ``<IiI`` = ``(N, start_offset, 16)`` + ``N x 33 float32``
- Fallout 4 (Fallout4 - Voices.ba2 & Fallout4.exe 1.11.240 @ 0x247B180):
  * Outer 12-byte header: ``<3I`` = ``(1, 28 + 240*N, 13)``
  * Zero-RLE inner payload: ``<IiI`` = ``(N, start_offset, 43)`` + ``N x 60 float32``
  * Tracks 0..42 are the 43 ARPAbet speech phoneme targets:
    0:IY 1:IH 2:EH 3:EY 4:AE 5:AA 6:AW 7:AY 8:AH 9:AO 10:OY 11:OW 12:UH 13:UW 14:ER 15:AX
    16:S 17:SH 18:Z 19:ZH 20:F 21:TH 22:V 23:DH 24:M 25:N 26:NG 27:L 28:R 29:W 30:Y 31:HH
    32:B 33:D 34:JH 35:G 36:P 37:T 38:K 39:CH 40:SIL 41:SHORTSIL 42:FLAP
  * Tracks 43..59 are expression/head targets:
    43:BlinkLeft 44:BlinkRight 45:BrowDownLeft 46:BrowDownRight 47:BrowInLeft 48:BrowInRight
    49:BrowUpLeft 50:BrowUpRight 51:LookDown 52:LookLeft 53:LookRight 54:LookUp
    55:SquintLeft 56:SquintRight 57:HeadPitch 58:HeadRoll 59:HeadYaw
"""
from __future__ import annotations

import math
import struct
import wave
import zlib
from pathlib import Path
from typing import Sequence

from sentient_game_profile import PROFILE, PROFILES, SentientGameProfile

LIP_FPS = 30
LIP_VERSION = 1
LIP_RLE_FLAGS = 13
MAX_WEIGHT = 1.0

# Mouth-motion shaping calibrated against vanilla Skyrim - Voices.bsa (p50 ~0.85, p90 ~1.0)
# and vanilla Fallout4 - Voices.ba2 MaleBoston (max_p50 ~0.88, max_p90 ~0.985, sum_p50 ~1.045).
SKYRIM_LIP_ENVELOPE_POWER = 0.30
SKYRIM_LIP_GAIN = 1.82
SKYRIM_LIP_JAW = 0.90
SKYRIM_LIP_SMOOTH_SIDE = 0.08

FO4_LIP_ENVELOPE_POWER = 0.30
FO4_LIP_GAIN = 1.85
FO4_LIP_JAW_COARTIC = 0.68
FO4_LIP_SMOOTH_SIDE = 0.08

# Skyrim 16-phoneme indices (0..15) + brow/blink tracks (16..32)
SK_AAH = 0
SK_BIGAAH = 1
SK_BMP = 2
SK_CHJSH = 3
SK_DST = 4
SK_EEE = 5
SK_EH = 6
SK_FV = 7
SK_I = 8
SK_K = 9
SK_N = 10
SK_OH = 11
SK_OOHQ = 12
SK_R = 13
SK_TH = 14
SK_W = 15
SK_BLINK_L = 16
SK_BLINK_R = 17
SK_BROW_UP_L = 22
SK_BROW_UP_R = 23
SKYRIM_JAW_VOWELS = (SK_BIGAAH, SK_EH, SK_OH, SK_I)

# Fallout 4 ARPAbet phoneme indices (0..42) verified at Fallout4.exe+0x247B180
FO4_IY = 0
FO4_IH = 1
FO4_EH = 2
FO4_EY = 3
FO4_AE = 4
FO4_AA = 5
FO4_AW = 6
FO4_AY = 7
FO4_AH = 8
FO4_AO = 9
FO4_OY = 10
FO4_OW = 11
FO4_UH = 12
FO4_UW = 13
FO4_ER = 14
FO4_AX = 15
FO4_S = 16
FO4_SH = 17
FO4_Z = 18
FO4_ZH = 19
FO4_F = 20
FO4_TH = 21
FO4_V = 22
FO4_DH = 23
FO4_M = 24
FO4_N = 25
FO4_NG = 26
FO4_L = 27
FO4_R = 28
FO4_W = 29
FO4_Y = 30
FO4_HH = 31
FO4_B = 32
FO4_D = 33
FO4_JH = 34
FO4_G = 35
FO4_P = 36
FO4_T = 37
FO4_K = 38
FO4_CH = 39
FO4_SIL = 40
FO4_SHORTSIL = 41
FO4_FLAP = 42

FO4_BLINK_L = 43
FO4_BLINK_R = 44
FO4_BROW_UP_L = 49
FO4_BROW_UP_R = 50
FO4_LOOK_UP = 54
FO4_HEAD_PITCH = 57

FO4_OPEN_VOWELS = (FO4_AE, FO4_AA, FO4_AW, FO4_AY, FO4_AH, FO4_AO, FO4_OY, FO4_OW, FO4_EH, FO4_EY)
FO4_BILABIAL_CLOSURES = (FO4_M, FO4_B, FO4_P)

# Backwards-compatible mapping from Skyrim's 16 visemes onto Fallout 4's real ARPAbet tracks (0..42)
FO4_VISEME_MAP: dict[int, tuple[tuple[int, float], ...]] = {
    SK_AAH: ((FO4_AA, 0.92), (FO4_AE, 0.35)),
    SK_BIGAAH: ((FO4_AA, 1.00), (FO4_AW, 0.40)),
    SK_BMP: ((FO4_M, 0.95), (FO4_B, 0.30)),
    SK_CHJSH: ((FO4_CH, 0.88), (FO4_SH, 0.35)),
    SK_DST: ((FO4_T, 0.85), (FO4_S, 0.35)),
    SK_EEE: ((FO4_IY, 0.92), (FO4_IH, 0.30)),
    SK_EH: ((FO4_EH, 0.90), (FO4_AE, 0.35)),
    SK_FV: ((FO4_F, 0.92), (FO4_V, 0.35)),
    SK_I: ((FO4_IH, 0.88), (FO4_AY, 0.35)),
    SK_K: ((FO4_K, 0.88), (FO4_G, 0.30)),
    SK_N: ((FO4_N, 0.86), (FO4_L, 0.30)),
    SK_OH: ((FO4_OW, 0.92), (FO4_AO, 0.40)),
    SK_OOHQ: ((FO4_UW, 0.92), (FO4_W, 0.30)),
    SK_R: ((FO4_R, 0.88), (FO4_ER, 0.35)),
    SK_TH: ((FO4_TH, 0.90), (FO4_DH, 0.35)),
    SK_W: ((FO4_W, 0.92), (FO4_UW, 0.30)),
}

_DIGRAPHS: tuple[tuple[str, int], ...] = (
    ("sh", SK_CHJSH), ("ch", SK_CHJSH), ("th", SK_TH), ("ph", SK_FV), ("wh", SK_W),
    ("oo", SK_OOHQ), ("ee", SK_EEE), ("ea", SK_EEE), ("ou", SK_OH), ("ow", SK_OH),
    ("aw", SK_BIGAAH), ("ay", SK_EH), ("ai", SK_EH), ("er", SK_R), ("ar", SK_AAH), ("ng", SK_K),
)

_CHAR_VISEME: dict[str, int] = {
    "a": SK_AAH, "b": SK_BMP, "c": SK_K, "d": SK_DST, "e": SK_EH, "f": SK_FV,
    "g": SK_K, "h": SK_AAH, "i": SK_I, "j": SK_CHJSH, "k": SK_K, "l": SK_N,
    "m": SK_BMP, "n": SK_N, "o": SK_OH, "p": SK_BMP, "q": SK_OOHQ, "r": SK_R,
    "s": SK_DST, "t": SK_DST, "u": SK_OOHQ, "v": SK_FV, "w": SK_W, "x": SK_DST,
    "y": SK_EEE, "z": SK_DST,
}

_FO4_MULTIGRAPHS: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("igh", (FO4_AY,)),
    ("tch", (FO4_CH,)),
    ("dge", (FO4_JH,)),
    ("sh", (FO4_SH,)),
    ("ch", (FO4_CH,)),
    ("th", (FO4_TH,)),
    ("ph", (FO4_F,)),
    ("wh", (FO4_W,)),
    ("qu", (FO4_K, FO4_W)),
    ("ng", (FO4_NG,)),
    ("oo", (FO4_UW,)),
    ("ee", (FO4_IY,)),
    ("ea", (FO4_IY,)),
    ("ou", (FO4_AW,)),
    ("ow", (FO4_OW,)),
    ("aw", (FO4_AO,)),
    ("au", (FO4_AO,)),
    ("ay", (FO4_EY,)),
    ("ai", (FO4_EY,)),
    ("oy", (FO4_OY,)),
    ("oi", (FO4_OY,)),
    ("ar", (FO4_AA, FO4_R)),
    ("or", (FO4_AO, FO4_R)),
    ("er", (FO4_ER,)),
    ("ir", (FO4_ER,)),
    ("ur", (FO4_ER,)),
)

_FO4_CHAR_PHONEME: dict[str, int] = {
    "a": FO4_AE, "b": FO4_B, "c": FO4_K, "d": FO4_D, "e": FO4_EH, "f": FO4_F,
    "g": FO4_G, "h": FO4_HH, "i": FO4_IH, "j": FO4_JH, "k": FO4_K, "l": FO4_L,
    "m": FO4_M, "n": FO4_N, "o": FO4_AA, "p": FO4_P, "q": FO4_K, "r": FO4_R,
    "s": FO4_S, "t": FO4_T, "u": FO4_AH, "v": FO4_V, "w": FO4_W, "x": FO4_S,
    "y": FO4_Y, "z": FO4_Z,
}


def rle_encode_zeros(raw: bytes) -> bytes:
    out = bytearray()
    n = len(raw)
    i = 0
    while i < n:
        if raw[i] == 0:
            run = 0
            while i < n and raw[i] == 0 and run < 0xFFFF:
                run += 1
                i += 1
            out.append(0)
            out.extend(struct.pack("<H", run))
        else:
            out.append(raw[i])
            i += 1
    return bytes(out)


def rle_decode_zeros(encoded: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(encoded)
    while i < n:
        b = encoded[i]
        i += 1
        if b == 0 and i + 2 <= n:
            run = struct.unpack_from("<H", encoded, i)[0]
            i += 2
            out.extend(b"\x00" * run)
        else:
            out.append(b)
    return bytes(out)


def _resolve_profile(profile: SentientGameProfile | str | None) -> SentientGameProfile:
    if isinstance(profile, SentientGameProfile):
        return profile
    if isinstance(profile, str) and profile in PROFILES:
        return PROFILES[profile]
    return PROFILE


def encode_lip(
    frames: Sequence[Sequence[float]],
    *,
    start_offset: int = 0,
    profile: SentientGameProfile | str | None = None,
) -> bytes:
    prof = _resolve_profile(profile)
    tracks = prof.lip_tracks
    morphs = prof.lip_morphs
    frame_count = max(1, len(frames))
    body = bytearray(struct.pack("<IiI", frame_count, int(start_offset), morphs))
    pack_frame = struct.Struct(f"<{tracks}f").pack
    for row in frames:
        vals = [0.0] * tracks
        for idx in range(min(tracks, len(row))):
            v = float(row[idx])
            vals[idx] = max(0.0, min(MAX_WEIGHT, v)) if abs(v) >= 0.012 else 0.0
        body.extend(pack_frame(*vals))
    rle = rle_encode_zeros(bytes(body))
    header = struct.pack("<3I", LIP_VERSION, 28 + (tracks * 4) * frame_count, LIP_RLE_FLAGS)
    return header + rle


def decode_lip(data: bytes) -> tuple[int, int, int, list[tuple[float, ...]]]:
    if len(data) < 12:
        raise ValueError("LIP data too short")
    version, expected_size, rle_flags = struct.unpack_from("<3I", data, 0)
    if version != 1:
        raise ValueError(f"Unsupported LIP version: {version}")
    raw = rle_decode_zeros(data[12:]) if rle_flags else data[12:]
    if len(raw) < 12:
        raise ValueError("LIP payload too short")
    frame_count, start_offset, morphs = struct.unpack_from("<IiI", raw, 0)
    if frame_count <= 0:
        raise ValueError("Invalid LIP frame count")
    bytes_per_frame = (expected_size - 28) // frame_count
    tracks = bytes_per_frame // 4
    if tracks not in (33, 60):
        raise ValueError(f"Unexpected LIP track count: {tracks}")
    needed = bytes_per_frame * frame_count
    body = raw[12:].ljust(needed, b"\x00")[:needed]
    unpack_frame = struct.Struct(f"<{tracks}f").unpack_from
    frames = [unpack_frame(body, i * bytes_per_frame) for i in range(frame_count)]
    return version, start_offset, morphs, frames


SKYRIM_VOWELS = (SK_AAH, SK_BIGAAH, SK_EEE, SK_EH, SK_I, SK_OH, SK_OOHQ)
FO4_ALL_VOWELS = (
    FO4_IY, FO4_IH, FO4_EH, FO4_EY, FO4_AE, FO4_AA, FO4_AW, FO4_AY,
    FO4_AH, FO4_AO, FO4_OY, FO4_OW, FO4_UH, FO4_UW, FO4_ER, FO4_AX,
)


def _expand_vowel_timing(seq: list[int], vowels: tuple[int, ...]) -> list[int]:
    """Give vowels ~2.5x the frame share of consonants so jaw/lip openings hold naturally across
    syllable nuclei instead of spending 65% of speech frames on closed consonant letters."""
    expanded: list[int] = []
    for idx, item in enumerate(seq):
        if item in vowels:
            expanded.extend((item, item, item if idx % 2 == 0 else item))
        else:
            expanded.append(item)
    return expanded or seq


def _text_visemes(text: str) -> list[int]:
    low = text.lower()
    seq: list[int] = []
    i = 0
    n = len(low)
    while i < n:
        matched = False
        for dg, vis in _DIGRAPHS:
            if low.startswith(dg, i):
                seq.append(vis)
                i += len(dg)
                matched = True
                break
        if matched:
            continue
        ch = low[i]
        if ch in _CHAR_VISEME:
            if ch == "e" and i >= 2 and (i + 1 == n or not low[i + 1].isalpha()) and low[i - 1] not in "aeiouy":
                i += 1
                continue
            seq.append(_CHAR_VISEME[ch])
        elif ch in ",.;:!?-":
            seq.append(-1)
        i += 1
    return _expand_vowel_timing(seq or [SK_AAH], SKYRIM_VOWELS)


def _text_fo4_phonemes(text: str) -> list[int]:
    low = text.lower()
    seq: list[int] = []
    i = 0
    n = len(low)
    while i < n:
        matched = False
        for mg, phs in _FO4_MULTIGRAPHS:
            if low.startswith(mg, i):
                seq.extend(phs)
                i += len(mg)
                matched = True
                break
        if matched:
            continue
        ch = low[i]
        if ch in _FO4_CHAR_PHONEME:
            # Skip silent trailing 'e' at word end (e.g. "home", "life", "fine")
            if ch == "e" and i >= 2 and (i + 1 == n or not low[i + 1].isalpha()) and low[i - 1] not in "aeiouy":
                i += 1
                continue
            seq.append(_FO4_CHAR_PHONEME[ch])
        elif ch in ",.;:!?-":
            seq.append(FO4_SHORTSIL)
        i += 1
    return _expand_vowel_timing(seq or [FO4_AA], FO4_ALL_VOWELS)


def _wav_envelope_30fps(wav_path: Path) -> list[float]:
    with wave.open(str(wav_path), "rb") as wf:
        rate = max(1, wf.getframerate())
        channels = max(1, wf.getnchannels())
        sampwidth = wf.getsampwidth()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)
    if sampwidth == 2 and len(raw) >= 2:
        count = len(raw) // 2
        samples = struct.unpack(f"<{count}h", raw[: count * 2])
        if channels > 1:
            samples = samples[0::channels]
        norm = [abs(s) / 32768.0 for s in samples]
    else:
        norm = [0.25] * max(rate // 4, 1)
    hop = max(1, int(round(rate / LIP_FPS)))
    rms_frames: list[float] = []
    for start in range(0, max(1, len(norm)), hop):
        window = norm[start : start + hop]
        if not window:
            break
        rms = math.sqrt(sum(x * x for x in window) / len(window))
        rms_frames.append(rms)
    if not rms_frames:
        return [0.0]
    sorted_rms = sorted(rms_frames)
    p95 = sorted_rms[min(len(sorted_rms) - 1, int(len(sorted_rms) * 0.95))]
    ref_peak = max(p95, max(rms_frames) * 0.75, 0.035)
    return [min(1.0, max(0.0, (r / ref_peak - 0.04) / 0.80)) for r in rms_frames]


def _voiced_progress(env: list[float]) -> list[float]:
    """Advance phoneme index primarily during voiced frames so leading/trailing silence or pauses
    do not consume characters while the speaker is silent."""
    weights = [max(0.04, e) if e > 0.04 else 0.008 for e in env]
    total = sum(weights) or 1.0
    acc = 0.0
    out: list[float] = []
    for w in weights:
        out.append(min(0.9999, acc / total))
        acc += w
    return out


def generate_lip_from_wav(
    wav_path: str | Path,
    text: str,
    out_lip_path: str | Path,
    *,
    profile: SentientGameProfile | str | None = None,
) -> Path:
    prof = _resolve_profile(profile)
    src = Path(wav_path)
    dst = Path(out_lip_path)
    raw_env = _wav_envelope_30fps(src)
    n = max(1, len(raw_env))
    progress = _voiced_progress(raw_env)
    tracks = prof.lip_tracks
    is_fo4 = tracks == 60
    seed = zlib.crc32(text.encode("utf-8", "ignore")) & 0xFFFFFFFF
    blink_at = 25 + (seed % 45)

    frames: list[list[float]] = []
    if is_fo4:
        env = [e ** FO4_LIP_ENVELOPE_POWER for e in raw_env]
        phonemes = _text_fo4_phonemes(text)
        raw_43: list[list[float]] = []
        for f_idx in range(n):
            row43 = [0.0] * 43
            amp = env[f_idx]
            if amp > 0.045:
                p_idx = min(len(phonemes) - 1, int(progress[f_idx] * len(phonemes)))
                ph = phonemes[p_idx]
                w = min(MAX_WEIGHT, amp * FO4_LIP_GAIN)
                if ph == FO4_SHORTSIL:
                    row43[FO4_SHORTSIL] = min(0.75, w * 0.65)
                else:
                    row43[ph] = w
                    # Vanilla FO4 co-articulates open vowels with AA (jaw drop) so sum_p50 ~ 1.05
                    if ph in FO4_OPEN_VOWELS and ph != FO4_AA:
                        row43[FO4_AA] = max(row43[FO4_AA], min(0.85, amp * FO4_LIP_JAW_COARTIC))
                    elif ph in FO4_BILABIAL_CLOSURES:
                        row43[FO4_M] = max(row43[FO4_M], min(MAX_WEIGHT, w))
            else:
                row43[FO4_SIL] = 0.65
            raw_43.append(row43)

        smooth_side = FO4_LIP_SMOOTH_SIDE
        centre = 1.0 - 2.0 * smooth_side
        for f_idx in range(n):
            prev43 = raw_43[max(0, f_idx - 1)]
            cur43 = raw_43[f_idx]
            next43 = raw_43[min(n - 1, f_idx + 1)]
            full = [0.0] * tracks
            for k in range(43):
                full[k] = min(MAX_WEIGHT, smooth_side * prev43[k] + centre * cur43[k] + smooth_side * next43[k])
            if 0 <= (f_idx - blink_at) < 4:
                b_val = 0.85 if (f_idx - blink_at) in (1, 2) else 0.40
                full[FO4_BLINK_L] = b_val
                full[FO4_BLINK_R] = b_val
            if env[f_idx] > 0.50:
                brow = min(0.45, (env[f_idx] - 0.50) * 0.75)
                full[FO4_BROW_UP_L] = brow
                full[FO4_BROW_UP_R] = brow
                full[FO4_HEAD_PITCH] = min(0.08, (env[f_idx] - 0.50) * 0.14)
                full[FO4_LOOK_UP] = min(0.06, (env[f_idx] - 0.50) * 0.10)
            frames.append(full)
    else:
        env = [e ** SKYRIM_LIP_ENVELOPE_POWER for e in raw_env]
        visemes = _text_visemes(text)
        raw_16: list[list[float]] = []
        for f_idx in range(n):
            row16 = [0.0] * 16
            amp = env[f_idx]
            if amp > 0.035:
                v_pos = min(len(visemes) - 1, int(progress[f_idx] * len(visemes)))
                vis = visemes[v_pos]
                if vis >= 0:
                    row16[vis] = min(MAX_WEIGHT, amp * SKYRIM_LIP_GAIN)
                    if vis in SKYRIM_JAW_VOWELS:
                        row16[SK_AAH] = max(row16[SK_AAH], min(MAX_WEIGHT, amp * SKYRIM_LIP_JAW))
                else:
                    row16[SK_BMP] = min(0.45, amp * 0.40)
            raw_16.append(row16)

        smooth_side = SKYRIM_LIP_SMOOTH_SIDE
        centre = 1.0 - 2.0 * smooth_side
        for f_idx in range(n):
            prev16 = raw_16[max(0, f_idx - 1)]
            cur16 = raw_16[f_idx]
            next16 = raw_16[min(n - 1, f_idx + 1)]
            full = [0.0] * tracks
            for k in range(16):
                full[k] = min(MAX_WEIGHT, smooth_side * prev16[k] + centre * cur16[k] + smooth_side * next16[k])
            if 0 <= (f_idx - blink_at) < 4:
                b_val = 0.85 if (f_idx - blink_at) in (1, 2) else 0.40
                full[SK_BLINK_L] = b_val
                full[SK_BLINK_R] = b_val
            if env[f_idx] > 0.50:
                brow = min(0.40, (env[f_idx] - 0.50) * 0.70)
                full[SK_BROW_UP_L] = brow
                full[SK_BROW_UP_R] = brow
            frames.append(full)

    blob = encode_lip(frames, start_offset=-8 if is_fo4 else 0, profile=prof)
    tmp = dst.with_suffix(".tmp.lip")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(blob)
    tmp.replace(dst)
    return dst


def normalize_pcm_wav(src_wav: Path, dst_wav: Path, target_rate: int = 44100, delivery: str = "") -> Path:
    """Write a clean mono 16-bit RIFF PCM WAV at ``target_rate`` Hz for Creation Engine voice playback."""
    voice_shift = 1.0
    if "|" in str(delivery):
        delivery, _shift = str(delivery).split("|", 1)
        try:
            voice_shift = min(1.08, max(0.92, float(_shift)))
        except ValueError:
            voice_shift = 1.0
    with wave.open(str(src_wav), "rb") as wf:
        in_rate = max(1, int(wf.getframerate() * voice_shift))
        in_ch = max(1, wf.getnchannels())
        sw = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())

    if sw == 2 and len(raw) >= 2:
        cnt = len(raw) // 2
        samples = list(struct.unpack(f"<{cnt}h", raw[: cnt * 2]))
    elif sw == 4 and len(raw) >= 4:
        cnt = len(raw) // 4
        floats_or_ints = struct.unpack(f"<{cnt}i", raw[: cnt * 4])
        samples = [max(-32768, min(32767, v >> 16)) for v in floats_or_ints]
    else:
        samples = [0] * (target_rate // 20)

    if in_ch > 1:
        samples = samples[0::in_ch]

    # Smooth rate and level contours before resampling and generating the lip track.
    contour = {
        "anger": (1.012, 1.025, 1.29, 1.17),
        "urgent": (1.025, 1.055, 1.12, 1.24),
        "shock": (1.065, 0.99, 1.30, 0.92),
        "strain": (1.035, 0.97, 1.08, 0.81),
        "grief": (1.005, 0.955, 0.99, 0.72),
        "question": (0.995, 1.035, 1.0, 1.04),
        "joy": (1.03, 1.04, 1.10, 1.08),
        "fear": (1.04, 1.06, 0.95, 0.85),
    }.get(delivery)
    if contour and len(samples) > 1:
        rate0, rate1, gain0, gain1 = contour
        voiced = []
        pos = 0.0
        end = len(samples) - 1
        while pos < end:
            i = int(pos)
            t = pos / end
            if delivery == "question":
                t = t ** 4
            level = gain0 + (gain1 - gain0) * t
            v = (samples[i] + (samples[i+1] - samples[i]) * (pos - i)) * level
            # Round peaks smoothly instead of clipping stressed syllables.
            if abs(v) > 26000:
                excess = abs(v) - 26000
                v = (1 if v > 0 else -1) * (26000 + 6700 * excess / (6700 + excess))
            voiced.append(int(v))
            pos += rate0 + (rate1 - rate0) * t
        samples = voiced

    if in_rate != target_rate and len(samples) > 1:
        out_len = max(1, int(round(len(samples) * target_rate / in_rate)))
        ratio = (len(samples) - 1) / max(1, out_len - 1)
        resampled = [0] * out_len
        for i in range(out_len):
            pos = i * ratio
            idx = int(pos)
            frac = pos - idx
            s0 = samples[idx]
            s1 = samples[min(len(samples) - 1, idx + 1)]
            resampled[i] = int(round(s0 + (s1 - s0) * frac))
        samples = resampled

    tmp = dst_wav.with_suffix(".tmp.wav")
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(tmp), "wb") as out_wf:
        out_wf.setnchannels(1)
        out_wf.setsampwidth(2)
        out_wf.setframerate(target_rate)
        out_wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    tmp.replace(dst_wav)
    return dst_wav
