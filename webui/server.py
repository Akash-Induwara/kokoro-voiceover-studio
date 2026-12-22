#!/usr/bin/env python3
"""
Kokoro Voiceover Studio - a ComfyUI-style local web UI for Kokoro TTS.

Run with:
    .venv\\Scripts\\python.exe webui\\server.py

Uses only the Python standard library for the server; Kokoro provides the TTS.
Voiceovers are saved to  outputs/voice/  and timestamp files to outputs/timestamps/.
"""
from __future__ import annotations

import argparse
import copy
import functools
import hashlib
import importlib
import json
import mimetypes
import os
import queue
import re
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

# --------------------------------------------------------------------------- #
# Paths / constants
# --------------------------------------------------------------------------- #
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
WEB_DIR = HERE / "static"
OUT_DIR = ROOT / "outputs"
VOICE_DIR = OUT_DIR / "voice"
TS_DIR = OUT_DIR / "timestamps"
HISTORY_FILE = OUT_DIR / "history.json"

SAMPLE_RATE = 24000
DEFAULT_REPO = "hexgrad/Kokoro-82M"
HOST = "127.0.0.1"
DEFAULT_PORT = 7860

SUPPORTED_REPOS = [
    "hexgrad/Kokoro-82M",
    "hexgrad/Kokoro-82M-v1.1-zh",
]

# lang code -> (label, note)
LANG_CODES = {
    "a": ("American English", "misaki English G2P"),
    "b": ("British English", "misaki English G2P"),
    "e": ("Spanish", "espeak-ng G2P"),
    "f": ("French", "espeak-ng G2P"),
    "h": ("Hindi", "espeak-ng G2P"),
    "i": ("Italian", "espeak-ng G2P"),
    "j": ("Japanese", "misaki[ja] G2P"),
    "p": ("Portuguese (Brazil)", "espeak-ng G2P"),
    "z": ("Mandarin Chinese", "misaki[zh] G2P"),
}

# Some Kokoro languages need optional G2P packages that are not part of the
# base install. Check them once so the UI can disable what cannot run here.
OPTIONAL_G2P = {
    "j": ("misaki.ja", "misaki[ja]"),
    "z": ("misaki.zh", "misaki[zh]"),
}


@functools.lru_cache(maxsize=None)
def language_status(code: str) -> dict:
    extra = OPTIONAL_G2P.get(code)
    if extra is None:
        return {"available": True, "install": None, "reason": None}
    module, install = extra
    try:
        importlib.import_module(module)
        return {"available": True, "install": install, "reason": None}
    except Exception as exc:
        reason = str(exc) or exc.__class__.__name__
        return {"available": False, "install": install, "reason": reason}

# Voice catalog shipped with Kokoro-82M v1.0.
VOICE_GROUPS = [
    ("a", "American English", "US", [
        ("af_alloy", "F"), ("af_aoede", "F"), ("af_bella", "F"), ("af_heart", "F"),
        ("af_jessica", "F"), ("af_kore", "F"), ("af_nicole", "F"), ("af_nova", "F"),
        ("af_river", "F"), ("af_sarah", "F"), ("af_sky", "F"),
        ("am_adam", "M"), ("am_echo", "M"), ("am_eric", "M"), ("am_fenrir", "M"),
        ("am_liam", "M"), ("am_michael", "M"), ("am_onyx", "M"), ("am_puck", "M"),
        ("am_santa", "M"),
    ]),
    ("b", "British English", "GB", [
        ("bf_alice", "F"), ("bf_emma", "F"), ("bf_isabella", "F"), ("bf_lily", "F"),
        ("bm_daniel", "M"), ("bm_fable", "M"), ("bm_george", "M"), ("bm_lewis", "M"),
    ]),
    ("e", "Spanish", "ES", [
        ("ef_dora", "F"), ("em_alex", "M"), ("em_santa", "M"),
    ]),
    ("f", "French", "FR", [
        ("ff_siwis", "F"),
    ]),
    ("h", "Hindi", "HI", [
        ("hf_alpha", "F"), ("hf_beta", "F"), ("hm_omega", "M"), ("hm_psi", "M"),
    ]),
    ("i", "Italian", "IT", [
        ("if_sara", "F"), ("im_nicola", "M"),
    ]),
    ("j", "Japanese", "JA", [
        ("jf_alpha", "F"), ("jf_gongitsune", "F"), ("jf_nezumi", "F"),
        ("jf_tebukuro", "F"), ("jm_kumo", "M"),
    ]),
    ("p", "Portuguese (Brazil)", "PT", [
        ("pf_dora", "F"), ("pm_alex", "M"), ("pm_santa", "M"),
    ]),
    ("z", "Mandarin Chinese", "ZH", [
        ("zf_xiaobei", "F"), ("zf_xiaoni", "F"), ("zf_xiaoxiao", "F"),
        ("zf_xiaoyi", "F"), ("zm_yunjian", "M"), ("zm_yunxi", "M"),
        ("zm_yunxia", "M"), ("zm_yunyang", "M"),
    ]),
]

FORMAT_MAP = {
    "wav": ("WAV", {"PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE"}),
    "flac": ("FLAC", {"PCM_16", "PCM_24"}),
    "ogg": ("OGG", {"VORBIS"}),
    "mp3": ("MP3", {"MPEG_LAYER_III"}),
}
DEFAULT_SUBTYPE = {"wav": "PCM_16", "flac": "PCM_24", "ogg": "VORBIS", "mp3": "MPEG_LAYER_III"}
TIMESTAMP_FORMATS = ["srt", "vtt", "json", "txt"]

# --------------------------------------------------------------------------- #
# Delivery / emotion presets
# --------------------------------------------------------------------------- #
# Kokoro-82M has no native emotion tokens. Emotion is shaped in this app by a
# combination of delivery controls: sentence-level pacing variation, punctuation
# pauses, small clean pitch shifts (speed-compensated resampling) and a dry studio
# polish chain (gentle EQ + light compression, no reverb). Each preset fills in the
# sliders in the Voice Lab; the server applies the final values.
DELIVERY_PRESETS = [
    {
        "id": "natural",
        "label": "Natural — neutral baseline",
        "blurb": "Balanced, clear read with light human variation.",
        "speed": 1.0, "pause_ms": 140, "variation": 0.35, "pitch": 0.0,
        "humanize": True, "humanize_amount": 0.50,
    },
    {
        "id": "conversation",
        "label": "Conversational — relaxed & friendly",
        "blurb": "Looser pacing and lively sentence rhythm, like talking to a person.",
        "speed": 1.03, "pause_ms": 120, "variation": 0.55, "pitch": 0.10,
        "humanize": True, "humanize_amount": 0.55,
    },
    {
        "id": "upbeat",
        "label": "Happy — upbeat & bright",
        "blurb": "Brisk, brighter delivery for friendly and positive scripts.",
        "speed": 1.08, "pause_ms": 100, "variation": 0.70, "pitch": 0.50,
        "humanize": True, "humanize_amount": 0.50,
    },
    {
        "id": "excited",
        "label": "Excited — high energy",
        "blurb": "Fast, punchy, energetic delivery for promos and hype.",
        "speed": 1.15, "pause_ms": 80, "variation": 0.85, "pitch": 0.85,
        "humanize": True, "humanize_amount": 0.40,
    },
    {
        "id": "sad",
        "label": "Sad — slow & heavy",
        "blurb": "Slower pace, longer pauses and a lower, heavier tone.",
        "speed": 0.88, "pause_ms": 280, "variation": 0.45, "pitch": -0.55,
        "humanize": True, "humanize_amount": 0.60,
    },
    {
        "id": "calm",
        "label": "Calm — soothing & gentle",
        "blurb": "Slow, steady, soft delivery for meditation and relaxation.",
        "speed": 0.90, "pause_ms": 260, "variation": 0.30, "pitch": -0.15,
        "humanize": True, "humanize_amount": 0.60,
    },
    {
        "id": "serious",
        "label": "Serious — authoritative",
        "blurb": "Measured, grounded and confident for documentaries and reports.",
        "speed": 0.93, "pause_ms": 200, "variation": 0.30, "pitch": -0.30,
        "humanize": True, "humanize_amount": 0.55,
    },
    {
        "id": "dramatic",
        "label": "Dramatic — cinematic storytelling",
        "blurb": "Slow, weighty pacing with dramatic pauses and clean tone.",
        "speed": 0.86, "pause_ms": 340, "variation": 0.75, "pitch": -0.35,
        "humanize": True, "humanize_amount": 0.70,
    },
    {
        "id": "soft",
        "label": "Soft — intimate & close",
        "blurb": "Gentle, intimate feel with clean studio polish and soft pauses.",
        "speed": 0.92, "pause_ms": 230, "variation": 0.40, "pitch": 0.15,
        "humanize": True, "humanize_amount": 0.75,
    },
    {
        "id": "news",
        "label": "News — clear & brisk",
        "blurb": "Crisp, articulate and efficient for news and announcements.",
        "speed": 1.06, "pause_ms": 130, "variation": 0.25, "pitch": 0.0,
        "humanize": True, "humanize_amount": 0.45,
    },
]

# Scenario presets combine a ready-made voice blend with a delivery preset.
SCENARIO_PRESETS = [
    {
        "id": "documentary",
        "label": "Documentary Narrator",
        "blurb": "Deep, measured, cinematic voice for docs and long-form video.",
        "blend": [
            {"voice": "am_onyx", "weight": 0.40},
            {"voice": "am_michael", "weight": 0.35},
            {"voice": "bm_george", "weight": 0.25},
        ],
        "delivery": "serious",
    },
    {
        "id": "trailer",
        "label": "Cinematic Trailer",
        "blurb": "Big, slow, dramatic read for trailers, teasers and intros.",
        "blend": [
            {"voice": "am_onyx", "weight": 0.50},
            {"voice": "am_fenrir", "weight": 0.30},
            {"voice": "bm_george", "weight": 0.20},
        ],
        "delivery": "dramatic",
    },
    {
        "id": "audiobook_m",
        "label": "Audiobook — Warm Male",
        "blurb": "Easy-going storytelling voice for fiction and non-fiction.",
        "blend": [
            {"voice": "bm_george", "weight": 0.45},
            {"voice": "am_michael", "weight": 0.35},
            {"voice": "am_adam", "weight": 0.20},
        ],
        "delivery": "conversation",
    },
    {
        "id": "audiobook_f",
        "label": "Audiobook — Warm Female",
        "blurb": "Soft, expressive female storyteller for books and narration.",
        "blend": [
            {"voice": "af_bella", "weight": 0.60},
            {"voice": "af_heart", "weight": 0.25},
            {"voice": "af_sarah", "weight": 0.15},
        ],
        "delivery": "conversation",
    },
    {
        "id": "explainer",
        "label": "YouTube Explainer",
        "blurb": "Clear and upbeat for tutorials, reviews and explainers.",
        "blend": [
            {"voice": "am_michael", "weight": 0.55},
            {"voice": "am_adam", "weight": 0.25},
            {"voice": "am_fenrir", "weight": 0.20},
        ],
        "delivery": "upbeat",
    },
    {
        "id": "promo",
        "label": "Promo / Ad Read",
        "blurb": "High-energy commercial read with punch and drive.",
        "blend": [
            {"voice": "am_fenrir", "weight": 0.50},
            {"voice": "am_onyx", "weight": 0.25},
            {"voice": "am_adam", "weight": 0.25},
        ],
        "delivery": "excited",
    },
    {
        "id": "news",
        "label": "News Anchor",
        "blurb": "Crisp, authoritative delivery for news, reports and briefings.",
        "blend": [
            {"voice": "am_michael", "weight": 0.55},
            {"voice": "bm_george", "weight": 0.25},
            {"voice": "am_adam", "weight": 0.20},
        ],
        "delivery": "news",
    },
    {
        "id": "meditation",
        "label": "Calm Meditation",
        "blurb": "Slow, soothing female voice for meditation and sleep content.",
        "blend": [
            {"voice": "af_bella", "weight": 0.55},
            {"voice": "af_heart", "weight": 0.25},
            {"voice": "af_sarah", "weight": 0.20},
        ],
        "delivery": "calm",
    },
    {
        "id": "soft",
        "label": "Intimate / Soft Female",
        "blurb": "Close, gentle voice for personal stories and soft narration.",
        "blend": [
            {"voice": "af_bella", "weight": 0.70},
            {"voice": "af_heart", "weight": 0.30},
        ],
        "delivery": "soft",
    },
    {
        "id": "sad",
        "label": "Emotional / Sad Monologue",
        "blurb": "Slow, reflective female read for emotional storytelling.",
        "blend": [
            {"voice": "af_bella", "weight": 0.55},
            {"voice": "af_heart", "weight": 0.25},
            {"voice": "af_sarah", "weight": 0.20},
        ],
        "delivery": "sad",
    },
    {
        "id": "assistant",
        "label": "Friendly Assistant",
        "blurb": "Warm, approachable female voice for demos, IVR and assistants.",
        "blend": [
            {"voice": "af_bella", "weight": 0.60},
            {"voice": "af_heart", "weight": 0.40},
        ],
        "delivery": "conversation",
    },
    {
        "id": "corporate",
        "label": "Corporate / Training",
        "blurb": "Neutral professional narration for courses and e-learning.",
        "blend": [
            {"voice": "am_michael", "weight": 0.50},
            {"voice": "am_adam", "weight": 0.30},
            {"voice": "bm_george", "weight": 0.20},
        ],
        "delivery": "natural",
    },
]
DELIVERY_BY_ID = {p["id"]: p for p in DELIVERY_PRESETS}
SCENARIO_BY_ID = {p["id"]: p for p in SCENARIO_PRESETS}

VOICE_DIR.mkdir(parents=True, exist_ok=True)
TS_DIR.mkdir(parents=True, exist_ok=True)
OUT_DIR.mkdir(parents=True, exist_ok=True)


class CancelledError(Exception):
    pass


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def safe_console(text: str) -> None:
    try:
        print(text, flush=True)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Timestamp helpers
# --------------------------------------------------------------------------- #
def format_timestamp(seconds: float, sep: str = ",") -> str:
    ms_total = int(round(max(0.0, seconds) * 1000))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{sep}{ms:03d}"


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def extract_words(tokens, offset: float, chunk_duration: float, time_scale: float = 1.0) -> list[dict]:
    """Group Kokoro MTokens into word-level timestamps relative to full audio."""
    if not tokens:
        return []
    raw_words: list[dict] = []
    cur = None
    for tok in tokens:
        text = getattr(tok, "text", "") or ""
        start_ts = getattr(tok, "start_ts", None)
        end_ts = getattr(tok, "end_ts", None)
        if start_ts is not None and end_ts is not None:
            if cur is None:
                cur = {"text": "", "start": float(start_ts), "end": float(end_ts)}
            cur["text"] += text
            cur["start"] = min(cur["start"], float(start_ts))
            cur["end"] = max(cur["end"], float(end_ts))
        elif text:
            if cur is not None:
                cur["text"] += text
        if getattr(tok, "whitespace", ""):
            if cur is not None:
                raw_words.append(cur)
                cur = None
    if cur is not None:
        raw_words.append(cur)

    words = []
    for w in raw_words:
        text = clean_text(w["text"])
        if not text:
            continue
        start = offset + max(0.0, min(w["start"] * time_scale, chunk_duration))
        end = offset + max(0.0, min(w["end"] * time_scale, chunk_duration))
        if end <= start:
            end = start + 0.01
        words.append({"text": text, "start": round(start, 4), "end": round(end, 4)})
    return words


def split_sentences(text: str) -> list[str]:
    parts = re.findall(r"[^.!?\u3002\uff01\uff1f\u2026]+(?:[.!?\u3002\uff01\uff1f\u2026]+|$)", text or "")
    out = [clean_text(p) for p in parts if clean_text(p)]
    return out or ([clean_text(text)] if clean_text(text) else [])


_ABBREV_END_RE = re.compile(
    r"(?i)(?:^|[\s(\"'\[\u201c\u2018])(?:mr|mrs|ms|dr|prof|sr|jr|st|vs|etc|no|fig|inc|ltd|co|"
    r"gen|sen|rep|gov|sgt|capt|lt|col|mt|approx|dept|est|min|max|vol|e\.g|i\.e)\.$"
)
_INITIAL_RE = re.compile(r"(?:^|[.\s(\"'\[\u201c\u2018])[A-Za-z]\.$")


def _looks_like_abbrev(token: str) -> bool:
    return bool(_ABBREV_END_RE.search(token) or _INITIAL_RE.search(token))


def split_performance_pieces(text: str) -> list[dict]:
    """Split text into sentence pieces, marking whether a line break followed.

    Careful about decimals, initials and common abbreviations. Returns
    [{"text": ..., "line_break_after": bool}, ...].
    """
    text = (text or "").strip()
    if not text:
        return []
    out: list[dict] = []
    buf: list[str] = []
    i, n = 0, len(text)
    closing = "\"')]}\u201d\u2019\u00bb"

    def flush(line_break: bool):
        seg = clean_text("".join(buf))
        buf.clear()
        if seg:
            out.append({"text": seg, "line_break_after": bool(line_break)})

    while i < n:
        ch = text[i]
        if ch in "\r\n":
            flush(True)
            while i < n and text[i] in "\r\n":
                i += 1
            continue
        buf.append(ch)
        if ch in ".!?\u2026\u3002\uff01\uff1f":
            j = i + 1
            while j < n and text[j] in ".!?\u2026\u3002\uff01\uff1f":
                j += 1
            while j < n and text[j] in closing:
                j += 1
            # Decimals ("1.16"), URLs and abbreviations inside a token are not boundaries.
            if j < n and text[j] not in " \t\r\n":
                if j > i + 1:
                    buf.extend(text[i + 1:j])
                    i = j
                    continue
                i += 1
                continue
            k = j
            while k < n and text[k] in " \t":
                k += 1
            boundary = False
            if k >= n or text[k] in "\r\n":
                boundary = True
            elif text[k].islower() or text[k] in ",;:)":
                boundary = False
            elif ch == "." and j == i + 1 and _looks_like_abbrev("".join(buf)):
                boundary = False
            else:
                boundary = True
            if boundary:
                if j > i + 1:
                    buf.extend(text[i + 1:j])
                line_break = k < n and text[k] in "\r\n"
                flush(line_break)
                i = k if line_break else j
                continue
            if j > i + 1:
                buf.extend(text[i + 1:j])
                i = j
                continue
        i += 1
    flush(False)
    return out


def split_performance_segments(text: str) -> list[str]:
    """Split a script into sentence-sized synthesis segments."""
    return [p["text"] for p in split_performance_pieces(text)]


def build_performance_segments(text: str, split_pattern: str | None) -> list[dict]:
    """Respect the user's split pattern, then refine each part into sentences."""
    stripped = (text or "").strip()
    if not stripped:
        return []
    if split_pattern:
        try:
            parts = re.split(split_pattern, stripped)
        except re.error:
            parts = [stripped]
    else:
        parts = [stripped]
    segments: list[dict] = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        sents = split_performance_segments(part)
        for si, s in enumerate(sents):
            segments.append({"text": s, "part_end": si == len(sents) - 1})
    return segments


# ---- Inline script markers ------------------------------------------------- #
_MARKER_RE = re.compile(r"\[(/?)(pause|chapter|slow|fast|rate)(?=[\s\]:])([^\]]*)\]", re.IGNORECASE)
_DURATION_RE = re.compile(
    r"^(\d+(?:\.\d+)?|\.\d+)\s*(ms|msec|milliseconds?|s|sec|secs|seconds?)?$",
    re.IGNORECASE,
)
_RATE_RE = re.compile(r"^(\d+(?:\.\d+)?|\.\d+)\s*x?$", re.IGNORECASE)
_PUNCT_END_RE = re.compile(r"[.!?\u2026\u3002\uff01\uff1f][\"')\]\u201d\u2019\u00bb]*$")


def _parse_duration_seconds(arg: str, default: float | None, label: str) -> float:
    raw = (arg or "").strip().lstrip(":").strip()
    if not raw:
        if default is not None:
            return default
        raise ValueError(f"[{label}] needs a duration, e.g. [{label} 2s].")
    m = _DURATION_RE.match(raw)
    if not m:
        raise ValueError(
            f"Invalid duration '{raw}' in [{label} ...]. Use e.g. [{label} 2s] or [{label} 500ms]."
        )
    value = float(m.group(1))
    unit = (m.group(2) or "s").lower()
    if unit.startswith("m"):
        value /= 1000.0
    if value < 0.0 or value > 120.0:
        raise ValueError(f"Pause duration in [{label} ...] must be between 0 and 120 seconds.")
    return value


def _parse_rate_multiplier(arg: str) -> float:
    raw = (arg or "").strip().lstrip(":").strip().lower()
    m = _RATE_RE.match(raw)
    if not m:
        raise ValueError(
            "Use [rate 0.85]...[/rate] with a number between 0.5 and 2.0 (e.g. [rate 0.85])."
        )
    value = float(m.group(1))
    if value < 0.5 or value > 2.0:
        raise ValueError("Rate multiplier must be between 0.5 and 2.0 (e.g. [rate 0.85]).")
    return value


def parse_marked_script(text: str) -> tuple[list[dict], float, float, int]:
    """Parse [pause], [chapter], [slow]/[fast] and [rate X] markers.

    Returns (segments, leading_pause_s, trailing_pause_s, marker_count).
    """
    events: list[dict] = []
    buf: list[str] = []
    rate = 1.0
    stack: list[dict] = []
    marker_count = 0

    def flush_text():
        if not buf:
            return
        chunk = "".join(buf)
        buf.clear()
        if chunk.strip():
            events.append({"type": "speech", "text": chunk, "rate": rate})

    src = text or ""
    pos = 0
    for m in _MARKER_RE.finditer(src):
        if m.start() > pos:
            buf.append(src[pos:m.start()])
        closing = bool(m.group(1))
        kind = m.group(2).lower()
        arg = m.group(3) or ""
        token_text = m.group(0)
        marker_count += 1
        if closing:
            if kind not in ("slow", "fast", "rate"):
                raise ValueError(f"{token_text} is not a valid closing tag.")
            flush_text()
            if not stack:
                raise ValueError(f"Closing tag {token_text} has no matching opening tag.")
            if stack[-1]["kind"] != kind:
                raise ValueError(
                    f"Closing tag {token_text} does not match its opening [{stack[-1]['kind']} ...]."
                )
            entry = stack.pop()
            rate = entry["rate_before"]
        elif kind in ("slow", "fast"):
            if arg.strip():
                raise ValueError(f"[{kind}] does not take a value. Close it with [/{kind}].")
            flush_text()
            mult = 0.88 if kind == "slow" else 1.14
            new_rate = rate * mult
            if new_rate < 0.35 or new_rate > 2.5:
                raise ValueError(
                    f"Combined speed rate {new_rate:.2f}x is too extreme. Keep it between 0.35x and 2.5x."
                )
            stack.append({"kind": kind, "rate_before": rate})
            rate = new_rate
        elif kind == "rate":
            flush_text()
            mult = _parse_rate_multiplier(arg)
            new_rate = rate * mult
            if new_rate < 0.35 or new_rate > 2.5:
                raise ValueError(
                    f"Combined speed rate {new_rate:.2f}x is too extreme. Keep it between 0.35x and 2.5x."
                )
            stack.append({"kind": kind, "rate_before": rate})
            rate = new_rate
        else:  # pause / chapter
            flush_text()
            if kind == "pause":
                sec = _parse_duration_seconds(arg, default=None, label="pause")
            else:
                sec = _parse_duration_seconds(arg, default=2.0, label="chapter")
            events.append({"type": "pause", "seconds": sec})
        pos = m.end()
    if pos < len(src):
        buf.append(src[pos:])
    flush_text()
    if stack:
        top = stack[-1]
        raise ValueError(f"Unclosed [{top['kind']}] marker. Add [/{top['kind']}].")

    segments: list[dict] = []
    leading_pause_s = 0.0
    pending_pause_s = 0.0
    for ev in events:
        if ev["type"] == "pause":
            if segments:
                pending_pause_s += ev["seconds"]
            else:
                leading_pause_s += ev["seconds"]
            continue
        raw_text = ev["text"]
        ends_newline = bool(re.search(r"[\r\n]\s*$", raw_text))
        pieces = split_performance_pieces(raw_text)
        if not pieces:
            continue
        if ends_newline:
            pieces[-1]["line_break_after"] = True
        if pending_pause_s > 0 and segments:
            segments[-1]["explicit_pause_after"] = round(
                segments[-1]["explicit_pause_after"] + pending_pause_s, 4
            )
            pending_pause_s = 0.0
        for piece in pieces:
            piece_text = piece["text"]
            ends_punct = bool(_PUNCT_END_RE.search(piece_text))
            sentence_end = bool(piece["line_break_after"] or ends_punct)
            segments.append({
                "text": piece_text,
                "rate_mult": round(ev["rate"], 4),
                "explicit_pause_after": 0.0,
                "paragraph_after": bool(piece["line_break_after"]),
                "sentence_end": sentence_end,
            })
    trailing_pause_s = pending_pause_s if segments else 0.0
    return segments, leading_pause_s, trailing_pause_s, marker_count


def build_directed_script(text: str, split_pattern: str | None) -> dict:
    """Turn a script into directed segments (with or without inline markers)."""
    if _MARKER_RE.search(text or ""):
        segments, lead, trail, count = parse_marked_script(text)
        return {
            "segments": segments,
            "leading_pause_s": lead,
            "trailing_pause_s": trail,
            "marker_count": count,
        }
    paragraph_mode = bool(split_pattern) and (
        "\\n" in split_pattern or "\n" in split_pattern or "\\r" in split_pattern
    )
    plain = build_performance_segments(text, split_pattern)
    segments = []
    for seg in plain:
        segments.append({
            "text": seg["text"],
            "rate_mult": 1.0,
            "explicit_pause_after": 0.0,
            "paragraph_after": bool(paragraph_mode and seg["part_end"]),
            "sentence_end": True,
        })
    return {
        "segments": segments,
        "leading_pause_s": 0.0,
        "trailing_pause_s": 0.0,
        "marker_count": 0,
    }


def _deterministic_unit(text: str, idx: int) -> float:
    digest = hashlib.sha256(f"{idx}:{text}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") / 0xFFFFFFFF


def compute_segment_prosody(
    text: str,
    idx: int,
    paragraph_after: bool,
    has_next: bool,
    base_speed: float,
    base_pause_s: float,
    variation: float,
    sentence_end: bool = True,
) -> tuple[float, float]:
    """Return (speed, gap_after_seconds) for one segment.

    Small deterministic differences in pacing and pauses are what stop a TTS
    read from sounding metronomic. Punctuation guides the emphasis.
    """
    if not sentence_end:
        # Mid-sentence fragment created by an inline marker: keep it seamless.
        return max(0.25, min(3.0, base_speed)), 0.0
    t = (text or "").strip()
    speed_mul = 1.0
    extra_pause = 0.0
    pause_mul = 1.0
    if variation > 0.001 and t:
        stripped_tail = t.rstrip("\"')]}\u201d\u2019\u00bb")
        if stripped_tail.endswith("?"):
            speed_mul *= 1.0 - 0.035 * variation
            extra_pause += 0.030 * variation
        elif stripped_tail.endswith("!"):
            speed_mul *= 1.0 + 0.030 * variation
            extra_pause += 0.020 * variation
        elif stripped_tail.endswith("\u2026") or stripped_tail.endswith("..."):
            speed_mul *= 1.0 - 0.060 * variation
            extra_pause += 0.190 * variation
        else:
            extra_pause += 0.045 * variation
        punct_breaks = len(re.findall(r"[,;:\u2014\u2013]|\s-\s", t))
        if punct_breaks >= 2:
            speed_mul *= 1.0 - min(0.05, 0.015 * punct_breaks) * variation
        elif punct_breaks == 1 and len(t.split()) > 14:
            speed_mul *= 1.0 - 0.02 * variation
        words = len(t.split())
        if words <= 4:
            speed_mul *= 1.0 - 0.025 * variation
            extra_pause += 0.02 * variation
        rnd = _deterministic_unit(t, idx)
        rnd2 = _deterministic_unit("pause:" + t, idx)
        speed_mul *= 1.0 + (rnd - 0.5) * 0.06 * variation
        pause_mul = 1.0 + (rnd2 - 0.5) * 0.45 * variation
        if paragraph_after and has_next:
            extra_pause += 0.28 * variation
    speed = max(0.25, min(3.0, base_speed * speed_mul))
    gap = max(0.0, min(6.0, base_pause_s * pause_mul + extra_pause))
    return speed, gap


# --------------------------------------------------------------------------- #
# Clean voice polish (numpy only, keeps duration/timings intact)
# --------------------------------------------------------------------------- #
def _eq_gain_db(freqs, amount: float):
    import numpy as np

    f = np.maximum(freqs, 1.0)
    gain = np.zeros_like(f, dtype=np.float64)
    # Gentle rumble removal (~65 Hz, zero-phase).
    hp = np.clip(f / 65.0, 1e-4, None)
    gain += -10.0 * np.log10(1.0 + (1.0 / hp) ** 4) * (0.55 + 0.35 * amount)

    def bell(fc: float, db: float, width_oct: float):
        return db * np.exp(-0.5 * (np.log2(f / fc) / width_oct) ** 2)

    # Subtle, mostly corrective curve: keep Kokoro's dry clarity intact.
    gain += bell(190.0, 0.9 * (0.35 + 0.65 * amount), 1.0)    # slight warmth
    gain += bell(400.0, -0.5 * amount, 0.7)                   # trim boxiness
    gain += bell(3200.0, 1.1 * (0.30 + 0.70 * amount), 1.0)   # gentle presence
    gain += bell(6500.0, -0.4 * amount, 0.6)                  # tame harshness
    air = 0.5 * (1.0 + np.tanh(np.log2(f / 9000.0) * 1.3))
    gain += 0.8 * (0.30 + 0.70 * amount) * air                # a touch of air
    return gain


def eq_humanize(audio, sr: int, amount: float):
    import numpy as np

    x = audio.astype(np.float32, copy=False)
    n = x.size
    if n < 512:
        return x
    nfft = 1 << max(0, (n - 1).bit_length())
    if nfft > 1 << 26:
        nfft = 1 << 26  # memory guard; never reached by normal scripts
        x = x[:nfft]
        n = nfft
    spec = np.fft.rfft(x.astype(np.float64), n=nfft)
    freqs = np.fft.rfftfreq(nfft, 1.0 / sr)
    spec *= 10.0 ** (_eq_gain_db(freqs, amount) / 20.0)
    y = np.fft.irfft(spec, n=nfft)[:n]
    return y.astype(np.float32)


def compress_humanize(audio, sr: int, amount: float):
    import numpy as np

    x = audio.astype(np.float32, copy=False)
    n = x.size
    if n < sr * 0.1:
        return x
    orig_rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2))) + 1e-9
    rms_db = 20.0 * np.log10(orig_rms)
    thresh_db = rms_db - 2.5
    ratio = 1.0 + 1.0 * amount
    block = max(1, int(sr * 0.004))
    nblocks = (n + block - 1) // block
    padded = np.zeros(nblocks * block, dtype=np.float32)
    padded[:n] = x
    power = (padded.reshape(nblocks, block).astype(np.float64) ** 2).mean(axis=1)
    wlen = max(1, int(round(0.025 * sr / block)))
    if wlen > 1:
        w = np.hanning(wlen * 2 + 1)
        w /= w.sum()
        power = np.convolve(power, w, mode="same")
    env_db = 20.0 * np.log10(np.sqrt(np.maximum(power, 1e-16)) + 1e-9)
    over = np.maximum(0.0, env_db - thresh_db)
    gain = 10.0 ** ((-over * (1.0 - 1.0 / ratio)) / 20.0)
    centers = (np.arange(nblocks) + 0.5) * block
    sample_gain = np.interp(np.arange(n, dtype=np.float64), centers, gain).astype(np.float32)
    y = x * sample_gain
    new_rms = float(np.sqrt(np.mean(y.astype(np.float64) ** 2))) + 1e-9
    makeup = min(orig_rms / new_rms, 4.0)
    return (y * makeup).astype(np.float32)


def humanize_audio(audio, sr: int, amount: float):
    """Clean studio polish only: gentle EQ + light compression. No reverb."""
    if amount <= 0.001:
        return audio.astype("float32", copy=False)
    y = eq_humanize(audio, sr, amount)
    y = compress_humanize(y, sr, amount)
    return y


def resample_audio(audio, ratio: float):
    """Clean high-quality resampling (Catmull-Rom). ratio>1 speeds up & raises pitch."""
    import numpy as np

    x = audio.astype(np.float32, copy=False).reshape(-1)
    n = x.size
    if n < 4 or abs(ratio - 1.0) < 1e-6:
        return x
    out_len = max(2, int(round(n / ratio)))
    t = np.arange(out_len, dtype=np.float64) * float(ratio)
    i0 = np.floor(t).astype(np.int64)
    frac = t - i0
    im1 = np.clip(i0 - 1, 0, n - 1)
    i1 = np.clip(i0, 0, n - 1)
    i2 = np.clip(i0 + 1, 0, n - 1)
    i3 = np.clip(i0 + 2, 0, n - 1)
    y0, y1, y2, y3 = x[im1], x[i1], x[i2], x[i3]
    a = -0.5 * y0 + 1.5 * y1 - 1.5 * y2 + 0.5 * y3
    b = y0 - 2.5 * y1 + 2.0 * y2 - 0.5 * y3
    c = -0.5 * y0 + 0.5 * y2
    d = y1
    out = ((a * frac + b) * frac + c) * frac + d
    return out.astype(np.float32)


def soft_limit(audio):
    import numpy as np

    x = audio.astype(np.float32, copy=False)
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    if peak <= 0.95:
        return np.clip(x, -1.0, 1.0)
    mag = np.abs(x)
    knee = 0.95
    over = np.maximum(0.0, mag - knee)
    shaped = np.where(mag > knee, np.sign(x) * (knee + 0.045 * np.tanh(over / 0.045)), x)
    return np.clip(shaped, -0.995, 0.995).astype(np.float32)


def build_cues(chunks: list[dict], unit: str) -> tuple[list[dict], str | None]:
    """Return SRT-style cues in absolute seconds. May fall back for non-English."""
    cues: list[dict] = []
    warning = None

    def sentence_cues_from_words(words: list[dict]) -> list[dict]:
        result = []
        cur = None
        for w in words:
            if cur is None:
                cur = {"text": w["text"], "start": w["start"], "end": w["end"]}
            else:
                cur["text"] += " " + w["text"]
                cur["end"] = w["end"]
            if re.search(r"[.!?\u3002\uff01\uff1f\u2026][\"')\]\u201d\u2019]*$", w["text"]):
                result.append(cur)
                cur = None
        if cur is not None:
            result.append(cur)
        return result

    def proportional_sentences(chunk: dict) -> list[dict]:
        sents = split_sentences(chunk["text"])
        if not sents:
            return []
        weights = [max(1, len(re.sub(r"\s+", "", s))) for s in sents]
        total_w = sum(weights)
        dur = max(0.0, chunk["end"] - chunk["start"])
        cur_t = chunk["start"]
        result = []
        for s, w in zip(sents, weights):
            d = dur * w / total_w
            result.append({"text": s, "start": cur_t, "end": cur_t + d})
            cur_t += d
        return result

    if unit == "chunk":
        for ch in chunks:
            cues.append({"text": clean_text(ch["text"]), "start": ch["start"], "end": ch["end"]})
    elif unit == "sentence":
        for ch in chunks:
            if ch["words"]:
                cues.extend(sentence_cues_from_words(ch["words"]))
            else:
                cues.extend(proportional_sentences(ch))
    elif unit == "word":
        for ch in chunks:
            if ch["words"]:
                for w in ch["words"]:
                    cues.append({"text": w["text"], "start": w["start"], "end": w["end"]})
            else:
                # Non-English pipelines do not expose token timings.
                cues.extend(proportional_sentences(ch))
                warning = "Word-level timings are only available for English pipelines; used sentence-level cues instead."
    else:
        raise ValueError(f"Unknown cue unit: {unit}")

    # Normalise: keep ordering, guarantees valid non-overlapping-ish intervals.
    out = []
    for c in cues:
        text = clean_text(c["text"])
        if not text:
            continue
        start = max(0.0, float(c["start"]))
        end = max(start + 0.02, float(c["end"]))
        out.append({"text": text, "start": round(start, 4), "end": round(end, 4)})
    return out, warning


def make_srt(cues: list[dict]) -> str:
    blocks = []
    for i, c in enumerate(cues, 1):
        blocks.append(
            f"{i}\n{format_timestamp(c['start'])} --> {format_timestamp(c['end'])}\n{c['text']}\n"
        )
    return "\n".join(blocks)


def vtt_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def make_vtt(cues: list[dict]) -> str:
    lines = ["WEBVTT", ""]
    for i, c in enumerate(cues, 1):
        lines.append(str(i))
        lines.append(f"{format_timestamp(c['start'], '.')} --> {format_timestamp(c['end'], '.')}")
        lines.append(vtt_escape(c["text"]))
        lines.append("")
    return "\n".join(lines)


def make_txt(cues: list[dict]) -> str:
    return "\n".join(
        f"[{format_timestamp(c['start'], '.')} --> {format_timestamp(c['end'], '.')}] {c['text']}"
        for c in cues
    ) + "\n"


def make_json_timestamps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


# --------------------------------------------------------------------------- #
# Pipeline management
# --------------------------------------------------------------------------- #
PIPELINE_CACHE: dict[tuple, object] = {}
PIPELINE_LOCK = threading.Lock()
SYSTEM_INFO: dict = {}


def get_system_info() -> dict:
    global SYSTEM_INFO
    if SYSTEM_INFO:
        return copy.deepcopy(SYSTEM_INFO)
    devices = {"cpu": True, "cuda": False, "mps": False}
    torch_version = None
    try:
        import torch
        torch_version = torch.__version__
        devices["cuda"] = bool(torch.cuda.is_available())
        mps = getattr(torch.backends, "mps", None)
        devices["mps"] = bool(mps and mps.is_available())
    except Exception:
        pass
    default_device = "cuda" if devices["cuda"] else ("mps" if devices["mps"] else "cpu")
    kokoro_version = None
    try:
        import kokoro
        kokoro_version = getattr(kokoro, "__version__", None)
    except Exception:
        pass
    SYSTEM_INFO = {
        "devices": devices,
        "default_device": default_device,
        "sample_rate": SAMPLE_RATE,
        "formats": {k: {"container": v[0], "subtypes": sorted(v[1])} for k, v in FORMAT_MAP.items()},
        "default_subtype": DEFAULT_SUBTYPE,
        "languages": [
            {"code": k, "label": v[0], "note": v[1], **language_status(k)}
            for k, v in LANG_CODES.items()
        ],
        "repos": SUPPORTED_REPOS,
        "timestamp_formats": TIMESTAMP_FORMATS,
        "presets": {
            "delivery": DELIVERY_PRESETS,
            "scenarios": SCENARIO_PRESETS,
            "note": "Kokoro has no native emotion tokens; delivery presets shape pacing, pauses, pitch and tone.",
        },
        "folders": {"voice": str(VOICE_DIR), "timestamps": str(TS_DIR)},
        "relative_folders": {"voice": "outputs/voice", "timestamps": "outputs/timestamps"},
        "kokoro_version": kokoro_version,
        "torch_version": torch_version,
        "platform": sys.platform,
    }
    return copy.deepcopy(SYSTEM_INFO)


def get_pipeline(lang_code: str, device: str, repo_id: str, trf: bool, job=None):
    with PIPELINE_LOCK:
        key = (lang_code, device, repo_id, bool(trf))
        if key in PIPELINE_CACHE:
            if job:
                job.log("Reusing loaded pipeline for language '%s' on %s" % (lang_code, device or "auto"))
            return PIPELINE_CACHE[key]
        from kokoro import KPipeline
        if device == "cuda":
            import torch
            if not torch.cuda.is_available():
                raise RuntimeError("CUDA was requested but is not available in this Python environment (CPU-only PyTorch build).")
        if device == "mps":
            import torch
            mps = getattr(torch.backends, "mps", None)
            if not (mps and mps.is_available()):
                raise RuntimeError("MPS was requested but is not available on this machine.")
        dev_arg = None if device in ("auto", "") else device
        if job:
            job.log(f"Loading Kokoro pipeline lang={lang_code} device={device or 'auto'} repo={repo_id} trf={bool(trf)} ...")
        pipe = KPipeline(
            lang_code=lang_code,
            repo_id=repo_id,
            trf=bool(trf),
            device=dev_arg,
        )
        PIPELINE_CACHE[key] = pipe
        return pipe


def _cache_status(repo_id: str, voice_id: str) -> bool:
    try:
        from huggingface_hub import try_to_load_from_cache
        res = try_to_load_from_cache(repo_id, f"voices/{voice_id}.pt")
        return isinstance(res, str)
    except Exception:
        return False


def get_voices_catalog() -> dict:
    groups = []
    flat = []
    for lang, label, flag, voices in VOICE_GROUPS:
        items = []
        for vid, gender in voices:
            item = {
                "id": vid,
                "gender": gender,
                "pipeline": vid[0],
                "lang": lang,
                "cached": _cache_status(DEFAULT_REPO, vid),
            }
            items.append(item)
            flat.append(item)
        groups.append({"lang": lang, "label": label, "flag": flag, "voices": items})
    return {"groups": groups, "voices": flat, "cached_repo": DEFAULT_REPO}


# --------------------------------------------------------------------------- #
# Job manager
# --------------------------------------------------------------------------- #
class Job:
    def __init__(self, config: dict):
        self.id = uuid.uuid4().hex[:12]
        self.config = config
        self.status = "queued"  # queued | running | done | error | cancelled
        self.stage = "Queued"
        self.message = "Waiting in queue"
        self.progress = 0
        self.error = None
        self.result = None
        self.created_at = time.time()
        self.started_at = None
        self.finished_at = None
        self.cancel_event = threading.Event()
        self.logs: list[dict] = []
        self._lock = threading.Lock()
        self.log("Job queued")

    def log(self, message: str):
        entry = {"t": round(time.time() - self.created_at, 2), "msg": str(message)}
        with self._lock:
            self.logs.append(entry)
            if len(self.logs) > 200:
                self.logs = self.logs[-200:]
        safe_console(f"[job {self.id}] {message}")

    def set(self, **kwargs):
        with self._lock:
            for k, v in kwargs.items():
                setattr(self, k, v)

    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def check_cancel(self):
        if self.cancel_event.is_set():
            raise CancelledError()

    def to_dict(self, include_result: bool = True) -> dict:
        with self._lock:
            data = {
                "id": self.id,
                "status": self.status,
                "stage": self.stage,
                "message": self.message,
                "progress": self.progress,
                "error": self.error,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "logs": list(self.logs),
                "config": {
                    "text_preview": _preview(self.config.get("text", "")),
                    "voice_label": self.config.get("_voice_label") or _voice_label_from_config(self.config),
                    "filename_prefix": self.config.get("filename_prefix"),
                },
            }
            if include_result:
                data["result"] = copy.deepcopy(self.result)
            return data


JOBS: dict[str, Job] = {}
JOBS_LOCK = threading.Lock()
JOB_QUEUE: "queue.Queue[Job | None]" = queue.Queue()
HISTORY_LOCK = threading.Lock()
BASE_NAME_LOCK = threading.Lock()


def _preview(text: str, limit: int = 140) -> str:
    t = clean_text(text)
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "\u2026"


def _voice_label_from_config(cfg: dict) -> str:
    if cfg.get("custom_voice_path"):
        return "custom: " + Path(cfg["custom_voice_path"]).name
    if cfg.get("voice_mode") == "blend":
        items = [b for b in cfg.get("blend", []) if float(b.get("weight", 0)) > 0]
        total = sum(float(b["weight"]) for b in items) or 1.0
        return "blend: " + " + ".join(
            f"{b['voice']} {round(100 * float(b['weight']) / total)}%" for b in items
        )
    return cfg.get("voice", "")


def sanitize_prefix(prefix: str) -> str:
    p = re.sub(r"[^A-Za-z0-9_-]+", "_", str(prefix or "").strip()).strip("_")
    return (p or "voiceover")[:60]


def clean_config(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Invalid request body.")
    text = str(raw.get("text") or "").strip()
    if not text:
        raise ValueError("The script is empty. Write some text to synthesize.")
    if len(text) > 200_000:
        raise ValueError("Script is too long (200,000 character limit).")

    lang = str(raw.get("lang_code") or "a").lower()
    if lang not in LANG_CODES:
        raise ValueError(f"Unsupported language code: {lang}")
    lang_state = language_status(lang)
    if not lang_state["available"]:
        raise ValueError(
            f"{LANG_CODES[lang][0]} needs an optional G2P package. "
            f"Install it with: {lang_state['install']} ({lang_state['reason']})."
        )

    device = str(raw.get("device") or "auto").lower()
    if device not in ("auto", "cpu", "cuda", "mps"):
        raise ValueError(f"Unsupported device: {device}")

    voice_mode = str(raw.get("voice_mode") or "single").lower()
    if voice_mode not in ("single", "blend"):
        voice_mode = "single"

    custom_path = str(raw.get("custom_voice_path") or "").strip().strip('"')
    if custom_path:
        cp = Path(custom_path).expanduser()
        if not cp.is_file():
            raise ValueError(f"Custom voice file not found: {custom_path}")
        custom_path = str(cp)

    voice = str(raw.get("voice") or "af_heart").strip()
    blend = []
    for item in raw.get("blend") or []:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("voice") or "").strip()
        if not vid:
            continue
        try:
            weight = float(item.get("weight", 1.0))
        except (TypeError, ValueError):
            weight = 1.0
        weight = max(0.0, min(10.0, weight))
        blend.append({"voice": vid, "weight": round(weight, 4)})
    if not custom_path:
        if voice_mode == "blend":
            positive = [b for b in blend if b["weight"] > 0]
            if len(positive) < 1:
                raise ValueError("Blend mode needs at least one voice with a weight greater than 0.")
        elif not voice:
            raise ValueError("Choose a voice.")

    try:
        speed = float(raw.get("speed", 1.0))
    except (TypeError, ValueError):
        speed = 1.0
    speed = max(0.25, min(3.0, speed))

    repo_id = str(raw.get("repo_id") or DEFAULT_REPO).strip() or DEFAULT_REPO
    if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo_id):
        raise ValueError("Model repo must look like 'owner/model-name' (for example hexgrad/Kokoro-82M).")

    trf = bool(raw.get("trf", False))

    split_raw = raw.get("split_pattern")
    if split_raw is None or str(split_raw) == "":
        split_pattern = None
    else:
        split_pattern = str(split_raw)
        try:
            re.compile(split_pattern)
        except re.error as exc:
            raise ValueError(f"Invalid split pattern regex: {exc}") from exc

    try:
        pause_ms = float(raw.get("pause_ms", 100))
    except (TypeError, ValueError):
        pause_ms = 100.0
    pause_ms = max(0.0, min(10_000.0, pause_ms))

    cue_unit = str(raw.get("cue_unit") or "chunk").lower()
    if cue_unit not in ("chunk", "sentence", "word"):
        cue_unit = "chunk"

    raw_formats = raw.get("timestamp_formats")
    if raw_formats is None:
        timestamp_formats = ["srt"]
    else:
        timestamp_formats = [str(f).lower() for f in raw_formats if str(f).lower() in TIMESTAMP_FORMATS]
        timestamp_formats = [f for f in TIMESTAMP_FORMATS if f in timestamp_formats]
    if not timestamp_formats:
        raise ValueError("Select at least one timestamp format (SRT, VTT, JSON or TXT).")

    audio_format = str(raw.get("audio_format") or "wav").lower()
    if audio_format not in FORMAT_MAP:
        raise ValueError(f"Unsupported audio format: {audio_format}")
    subtype = str(raw.get("subtype") or DEFAULT_SUBTYPE[audio_format]).upper()
    if subtype not in FORMAT_MAP[audio_format][1]:
        subtype = DEFAULT_SUBTYPE[audio_format]

    try:
        gain_db = float(raw.get("gain_db", 0.0))
    except (TypeError, ValueError):
        gain_db = 0.0
    gain_db = max(-24.0, min(24.0, gain_db))

    normalize = bool(raw.get("normalize", False))
    try:
        target_db = float(raw.get("target_db", -1.0))
    except (TypeError, ValueError):
        target_db = -1.0
    target_db = max(-30.0, min(0.0, target_db))

    delivery_preset = str(raw.get("delivery_preset") or "natural").strip().lower()
    if delivery_preset not in DELIVERY_BY_ID:
        delivery_preset = "natural"
    scenario = str(raw.get("scenario") or "custom").strip().lower()
    if scenario not in SCENARIO_BY_ID:
        scenario = "custom"
    try:
        variation = float(raw.get("variation", 0.35))
    except (TypeError, ValueError):
        variation = 0.35
    variation = max(0.0, min(1.0, variation))
    try:
        pitch_semitones = float(raw.get("pitch_semitones", 0.0))
    except (TypeError, ValueError):
        pitch_semitones = 0.0
    pitch_semitones = max(-4.0, min(4.0, pitch_semitones))
    humanize_raw = raw.get("humanize", True)
    if isinstance(humanize_raw, str):
        humanize = humanize_raw.strip().lower() not in ("0", "false", "no", "off", "")
    else:
        humanize = bool(humanize_raw)
    try:
        humanize_amount = float(raw.get("humanize_amount", 0.5))
    except (TypeError, ValueError):
        humanize_amount = 0.5
    humanize_amount = max(0.0, min(1.0, humanize_amount))

    try:
        directed = build_directed_script(text, split_pattern)
    except ValueError as exc:
        raise ValueError(f"Script marker error: {exc}") from exc

    return {
        "text": text,
        "_directed": directed,
        "lang_code": lang,
        "device": device,
        "voice_mode": voice_mode,
        "voice": voice,
        "blend": blend,
        "custom_voice_path": custom_path,
        "speed": round(speed, 4),
        "delivery_preset": delivery_preset,
        "scenario": scenario,
        "variation": round(variation, 4),
        "pitch_semitones": round(pitch_semitones, 3),
        "humanize": humanize,
        "humanize_amount": round(humanize_amount, 4),
        "repo_id": repo_id,
        "trf": trf,
        "split_pattern": split_pattern,
        "pause_ms": pause_ms,
        "cue_unit": cue_unit,
        "timestamp_formats": timestamp_formats,
        "audio_format": audio_format,
        "subtype": subtype,
        "gain_db": gain_db,
        "normalize": normalize,
        "target_db": target_db,
        "filename_prefix": sanitize_prefix(raw.get("filename_prefix", "voiceover")),
    }


def resolve_device(device: str) -> str:
    info = get_system_info()
    if device == "auto":
        return info["default_device"]
    if not info["devices"].get(device, False):
        raise RuntimeError(
            f"Device '{device}' is not available. Available: "
            + ", ".join(k for k, v in info["devices"].items() if v)
        )
    return device


def reserve_base_name(prefix: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    with BASE_NAME_LOCK:
        n = 1
        while True:
            base = f"{prefix}_{stamp}" if n == 1 else f"{prefix}_{stamp}-{n}"
            if not any(VOICE_DIR.glob(base + ".*")) and not any(TS_DIR.glob(base + ".*")):
                return base
            n += 1


def encode_timestamp_file(fmt: str, payload: dict, cues: list[dict]) -> str:
    if fmt == "srt":
        return make_srt(cues)
    if fmt == "vtt":
        return make_vtt(cues)
    if fmt == "txt":
        return make_txt(cues)
    if fmt == "json":
        return make_json_timestamps(payload)
    raise ValueError(fmt)


def run_job(job: Job) -> dict:
    import numpy as np
    import soundfile as sf

    cfg = job.config
    job.set(stage="Preparing", message="Resolving engine settings", progress=3)
    device = resolve_device(cfg["device"])
    job.check_cancel()

    job.set(stage="Loading model", message=f"Loading Kokoro model on {device} (first load can take a while)", progress=6)
    pipeline = get_pipeline(cfg["lang_code"], device, cfg["repo_id"], cfg["trf"], job)
    job.check_cancel()
    job.log(f"Pipeline ready (device={device}, lang={cfg['lang_code']})")

    # ---- Voice / blend -----------------------------------------------------
    job.set(stage="Preparing voice", message="Loading voice weights", progress=12)
    import torch
    label = None
    if cfg["custom_voice_path"]:
        label = "custom: " + Path(cfg["custom_voice_path"]).name
        job.log(f"Loading custom voice file: {cfg['custom_voice_path']}")
        voice_tensor = pipeline.load_voice(cfg["custom_voice_path"])
    elif cfg["voice_mode"] == "blend":
        items = [b for b in cfg["blend"] if b["weight"] > 0]
        total = sum(b["weight"] for b in items)
        voice_tensor = None
        parts_label = []
        for b in items:
            w = b["weight"] / total
            job.log(f"Loading voice '{b['voice']}' (weight {w:.3f})")
            pack = pipeline.load_voice(b["voice"])
            part = pack * float(w)
            voice_tensor = part if voice_tensor is None else voice_tensor + part
            parts_label.append(f"{b['voice']} {round(w * 100)}%")
        label = "blend: " + " + ".join(parts_label)
    else:
        label = cfg["voice"]
        job.log(f"Loading voice '{cfg['voice']}'")
        voice_tensor = pipeline.load_voice(cfg["voice"])
    job.config["_voice_label"] = label
    job.check_cancel()

    # ---- Synthesis ---------------------------------------------------------
    job.set(stage="Synthesizing", message="Generating speech...", progress=16)
    warnings: list[str] = []
    voice_lang = None
    if cfg["voice_mode"] != "blend" and not cfg["custom_voice_path"]:
        voice_lang = cfg["voice"][:1]
    elif cfg["voice_mode"] == "blend":
        langs = {b["voice"][:1] for b in cfg["blend"] if b["weight"] > 0 and len(b["voice"]) > 1}
        if len(langs) == 1:
            voice_lang = next(iter(langs))
    if voice_lang and voice_lang != cfg["lang_code"]:
        warnings.append(
            f"Voice language prefix '{voice_lang}' differs from pipeline language '{cfg['lang_code']}'. "
            "Kokoro will still try, but pronunciation may be off."
        )
        job.log("Warning: " + warnings[-1])

    total_chars = max(1, len(re.sub(r"\s+", "", cfg["text"])))
    processed_chars = 0
    cursor = 0.0
    chunks: list[dict] = []
    audio_parts = []
    gaps: list[int] = []

    delivery_meta = DELIVERY_BY_ID.get(cfg["delivery_preset"], DELIVERY_PRESETS[0])
    scenario_meta = SCENARIO_BY_ID.get(cfg["scenario"])
    directed = cfg.get("_directed")
    if not directed:
        directed = build_directed_script(cfg["text"], cfg["split_pattern"])
    segments = directed["segments"]
    leading_pause_s = float(directed.get("leading_pause_s", 0.0))
    trailing_pause_s = float(directed.get("trailing_pause_s", 0.0))
    marker_count = int(directed.get("marker_count", 0))
    pending_gap_s = leading_pause_s
    if not segments:
        raise RuntimeError("The script has no speakable text.")
    humanize_active = bool(cfg["humanize"]) and cfg["humanize_amount"] > 0.001
    job.log(
        f"Delivery '{delivery_meta['label']}' | expressiveness {cfg['variation']:.2f} | "
        f"pitch {cfg['pitch_semitones']:+.2f} st | polish "
        + (f"{cfg['humanize_amount']:.2f}" if humanize_active else "off")
    )
    if marker_count:
        job.log(
            f"Parsed {marker_count} script marker(s) | leading pause {leading_pause_s * 1000:.0f}ms | "
            f"trailing pause {trailing_pause_s * 1000:.0f}ms"
        )
    job.log(f"Split script into {len(segments)} segment(s) for expressive pacing")
    pitch_ratio = 2.0 ** (cfg["pitch_semitones"] / 12.0)
    if abs(cfg["pitch_semitones"]) > 0.01:
        job.log(
            f"Pitch {cfg['pitch_semitones']:+.2f} semitones via clean speed-compensated resampling"
        )

    try:
        for seg_i, seg in enumerate(segments):
            job.check_cancel()
            seg_text = seg["text"]
            rate_mult = float(seg.get("rate_mult", 1.0))
            seg_speed_base, natural_gap = compute_segment_prosody(
                seg_text,
                seg_i,
                bool(seg.get("paragraph_after", False)),
                seg_i < len(segments) - 1,
                cfg["speed"],
                cfg["pause_ms"] / 1000.0,
                cfg["variation"],
                bool(seg.get("sentence_end", True)),
            )
            seg_speed = max(0.25, min(3.0, seg_speed_base * rate_mult))
            explicit_gap = max(0.0, float(seg.get("explicit_pause_after", 0.0)))
            gap_after = max(natural_gap, explicit_gap)
            # Speed-compensated pitch: synthesize at adjusted speed, then resample
            # cleanly back to the intended duration (no phase vocoder artifacts).
            synth_speed = max(0.2, min(4.0, seg_speed / pitch_ratio))
            results = list(
                pipeline(
                    seg_text,
                    voice=voice_tensor,
                    speed=synth_speed,
                    split_pattern=None,
                )
            )
            got_result = False
            for r in results:
                job.check_cancel()
                audio = r.audio
                if audio is None:
                    continue
                if hasattr(audio, "detach"):
                    arr = audio.detach().cpu().float().numpy()
                else:
                    arr = np.asarray(audio, dtype=np.float32)
                arr = np.asarray(arr, dtype=np.float32).reshape(-1)
                if arr.size == 0:
                    continue
                raw_duration = arr.size / SAMPLE_RATE
                if abs(pitch_ratio - 1.0) > 1e-6:
                    arr = resample_audio(arr, pitch_ratio)
                idx = len(chunks) + 1
                duration = arr.size / SAMPLE_RATE
                token_scale = duration / raw_duration if raw_duration > 1e-9 else 1.0
                gap_before_s = pending_gap_s
                pending_gap_s = 0.0
                gap_before_samples = int(round(gap_before_s * SAMPLE_RATE))
                start = cursor + gap_before_s
                end = start + duration
                graphemes = clean_text(r.graphemes or seg_text)
                phonemes = r.phonemes or ""
                words = extract_words(r.tokens, start, duration, time_scale=token_scale)
                chunk = {
                    "index": idx,
                    "start": round(start, 4),
                    "end": round(end, 4),
                    "text": graphemes,
                    "phonemes": phonemes,
                    "words": words,
                    "speed": round(seg_speed, 4),
                    "rate_mult": round(rate_mult, 4),
                    "gap_before_ms": round(gap_before_s * 1000.0, 1),
                    "gap_after_ms": round(gap_after * 1000.0, 1),
                }
                chunks.append(chunk)
                audio_parts.append(arr)
                gaps.append(gap_before_samples)
                got_result = True
                cursor = end
                processed_chars += len(re.sub(r"\s+", "", graphemes))
                pct = 18 + 72 * min(1.0, processed_chars / total_chars)
                job.set(
                    progress=round(min(90.0, pct), 1),
                    message=f"Generated chunk {idx} ({len(chunks)} total, {end:.1f}s of audio)",
                )
                job.log(
                    f"Chunk {idx}: {len(graphemes)} chars, {duration:.2f}s @ {seg_speed:.2f}x"
                    + (f" (rate {rate_mult:.2f}x)" if abs(rate_mult - 1.0) > 1e-6 else "")
                    + f", {len(words)} words, gap after {gap_after * 1000:.0f}ms"
                )
            if got_result:
                pending_gap_s = gap_after
    except CancelledError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Synthesis failed: {exc}") from exc

    if not chunks or not audio_parts:
        raise RuntimeError(
            "No speech was generated. Check the script, language and split pattern "
            "(a split pattern that removes all text will produce no audio)."
        )
    job.check_cancel()

    # ---- Concatenate + audio post-processing -------------------------------
    job.set(stage="Post-processing", message="Concatenating audio", progress=92)
    parts = []
    for i, arr in enumerate(audio_parts):
        gap = gaps[i] if i < len(gaps) else 0
        if gap > 0:
            parts.append(np.zeros(gap, dtype=np.float32))
        parts.append(arr)
    if trailing_pause_s > 0:
        parts.append(np.zeros(int(round(trailing_pause_s * SAMPLE_RATE)), dtype=np.float32))
    audio = np.concatenate(parts).astype(np.float32)

    if humanize_active:
        job.set(stage="Post-processing", message="Applying clean studio polish", progress=94)
        job.log(f"Applying clean studio polish: gentle EQ + light compression at amount {cfg['humanize_amount']:.2f} (no reverb)")
        audio = humanize_audio(audio, SAMPLE_RATE, cfg["humanize_amount"])

    if abs(cfg["gain_db"]) > 1e-9:
        audio = audio * np.float32(10.0 ** (cfg["gain_db"] / 20.0))
    if cfg["normalize"]:
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if peak > 1e-9:
            audio = audio * np.float32((10.0 ** (cfg["target_db"] / 20.0)) / peak)
    audio = soft_limit(audio)
    total_duration = audio.size / SAMPLE_RATE

    # ---- Timestamps --------------------------------------------------------
    cues, cue_warning = build_cues(chunks, cfg["cue_unit"])
    if cue_warning:
        warnings.append(cue_warning)
        job.log("Warning: " + cue_warning)
    if not cues:
        raise RuntimeError("No timestamp cues could be built. Check the script text.")

    all_words = []
    for ch in chunks:
        for w in ch["words"]:
            all_words.append({**w, "chunk": ch["index"]})

    delivery_payload = {
        "preset": delivery_meta["id"],
        "label": delivery_meta["label"],
        "variation": cfg["variation"],
        "pitch_semitones": cfg["pitch_semitones"],
        "humanize": bool(cfg["humanize"]),
        "humanize_amount": cfg["humanize_amount"],
        "scenario": scenario_meta["id"] if scenario_meta else "custom",
        "scenario_label": scenario_meta["label"] if scenario_meta else "Custom",
        "script_markers": marker_count,
    }

    payload = {
        "text": cfg["text"],
        "duration": round(total_duration, 4),
        "sample_rate": SAMPLE_RATE,
        "generated_at": now_iso(),
        "language": {"code": cfg["lang_code"], "label": LANG_CODES[cfg["lang_code"]][0]},
        "voice": {"label": label, "mode": "custom" if cfg["custom_voice_path"] else cfg["voice_mode"]},
        "speed": cfg["speed"],
        "pause_ms": cfg["pause_ms"],
        "delivery": delivery_payload,
        "cue_unit": cfg["cue_unit"],
        "cues": [{"id": i, **c} for i, c in enumerate(cues, 1)],
        "words": all_words,
        "chunks": chunks,
        "warnings": warnings,
    }

    # ---- Write files -------------------------------------------------------
    job.set(stage="Saving files", message="Writing audio and timestamp files", progress=96)
    base = reserve_base_name(cfg["filename_prefix"])
    ext = cfg["audio_format"]
    audio_name = f"{base}.{ext}"
    audio_path = VOICE_DIR / audio_name
    container = FORMAT_MAP[ext][0]
    try:
        sf.write(str(audio_path), audio, SAMPLE_RATE, format=container, subtype=cfg["subtype"])
    except Exception as exc:
        raise RuntimeError(f"Could not write {ext.upper()} audio: {exc}") from exc
    job.log(f"Saved audio: outputs/voice/{audio_name}")

    timestamps = []
    for fmt in cfg["timestamp_formats"]:
        content = encode_timestamp_file(fmt, payload, cues)
        ts_name = f"{base}.{fmt}"
        ts_path = TS_DIR / ts_name
        ts_path.write_text(content, encoding="utf-8")
        timestamps.append({
            "format": fmt,
            "filename": ts_name,
            "url": f"/files/timestamps/{ts_name}",
            "bytes": ts_path.stat().st_size,
        })
        job.log(f"Saved timestamps: outputs/timestamps/{ts_name}")

    result = {
        "id": job.id,
        "base": base,
        "created_at": now_iso(),
        "duration": round(total_duration, 4),
        "sample_rate": SAMPLE_RATE,
        "elapsed": round((time.time() - (job.started_at or time.time())), 2),
        "audio": {
            "filename": audio_name,
            "url": f"/files/voice/{audio_name}",
            "format": ext,
            "subtype": cfg["subtype"],
            "bytes": audio_path.stat().st_size,
        },
        "timestamps": timestamps,
        "voice_label": label,
        "voice_mode": "custom" if cfg["custom_voice_path"] else cfg["voice_mode"],
        "language": {"code": cfg["lang_code"], "label": LANG_CODES[cfg["lang_code"]][0]},
        "delivery": delivery_payload,
        "chunks": len(chunks),
        "cues": len(cues),
        "words": len(all_words),
        "speed": cfg["speed"],
        "pause_ms": cfg["pause_ms"],
        "cue_unit": cfg["cue_unit"],
        "warnings": warnings,
        "text_preview": _preview(cfg["text"], 220),
        "settings": {
            "lang_code": cfg["lang_code"],
            "device": device,
            "repo_id": cfg["repo_id"],
            "trf": cfg["trf"],
            "split_pattern": cfg["split_pattern"],
            "audio_format": ext,
            "subtype": cfg["subtype"],
            "gain_db": cfg["gain_db"],
            "normalize": cfg["normalize"],
            "target_db": cfg["target_db"],
            "timestamp_formats": cfg["timestamp_formats"],
            "voice": cfg["voice"],
            "blend": cfg["blend"],
            "custom_voice_path": cfg["custom_voice_path"],
            "delivery_preset": cfg["delivery_preset"],
            "scenario": cfg["scenario"],
            "variation": cfg["variation"],
            "pitch_semitones": cfg["pitch_semitones"],
            "humanize": cfg["humanize"],
            "humanize_amount": cfg["humanize_amount"],
        },
    }
    return result


def read_history_unlocked() -> list[dict]:
    if not HISTORY_FILE.exists():
        return []
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def read_history() -> list[dict]:
    with HISTORY_LOCK:
        return read_history_unlocked()


def append_history(entry: dict) -> None:
    with HISTORY_LOCK:
        items = read_history_unlocked()
        items.insert(0, entry)
        items = items[:300]
        tmp = HISTORY_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(HISTORY_FILE)


def delete_history_entry(entry_id: str) -> bool:
    removed = None
    with HISTORY_LOCK:
        items = read_history_unlocked()
        keep = []
        for item in items:
            if item.get("id") == entry_id and removed is None:
                removed = item
            else:
                keep.append(item)
        if removed is None:
            return False
        tmp = HISTORY_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(keep, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(HISTORY_FILE)
    # Delete associated files (best effort, basename only for safety).
    try:
        audio = removed.get("audio") or {}
        if audio.get("filename"):
            p = VOICE_DIR / Path(audio["filename"]).name
            if p.is_file():
                p.unlink()
        for ts in removed.get("timestamps") or []:
            if ts.get("filename"):
                p = TS_DIR / Path(ts["filename"]).name
                if p.is_file():
                    p.unlink()
    except Exception as exc:
        safe_console(f"Warning: could not delete files for {entry_id}: {exc}")
    return True


def worker_loop():
    while True:
        job = JOB_QUEUE.get()
        if job is None:
            break
        if job.cancelled():
            job.set(status="cancelled", stage="Cancelled", message="Cancelled before starting", finished_at=time.time())
            continue
        job.set(status="running", stage="Starting", message="Starting job", started_at=time.time(), progress=2)
        try:
            result = run_job(job)
            if job.cancelled():
                raise CancelledError()
            history_entry = {**result, "status": "done"}
            append_history(history_entry)
            job.set(
                status="done",
                stage="Complete",
                message=f"Saved {result['audio']['filename']} ({result['duration']:.2f}s)",
                progress=100,
                result=result,
                finished_at=time.time(),
            )
            job.log("Job complete")
        except CancelledError:
            job.set(status="cancelled", stage="Cancelled", message="Generation cancelled", finished_at=time.time())
            job.log("Job cancelled")
        except Exception as exc:
            msg = str(exc)
            job.set(status="error", stage="Error", message=msg, error=msg, finished_at=time.time())
            job.log("ERROR: " + msg)
            safe_console(traceback.format_exc())


WORKER = threading.Thread(target=worker_loop, name="kokoro-worker", daemon=True)
WORKER.start()


# --------------------------------------------------------------------------- #
# HTTP server
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "KokoroStudio/1.0"

    # ---- helpers -----------------------------------------------------------
    def log_message(self, fmt, *args):
        # Keep the console quiet for static asset noise; errors are still shown.
        if self.path.startswith("/api/"):
            safe_console(f"{self.command} {self.path} -> {args[1] if len(args) > 1 else ''}")

    def _send_bytes(self, status: int, body: bytes, content_type: str, extra_headers: dict | None = None, head_only: bool = False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def send_json(self, data, status: int = 200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def send_error_json(self, status: int, message: str):
        self.send_json({"ok": False, "error": message}, status)

    def read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > 8 * 1024 * 1024:
            raise ValueError("Request body too large.")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"Invalid JSON body: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def serve_static(self, rel: str, head_only: bool = False):
        rel = rel.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        try:
            target.relative_to(WEB_DIR.resolve())
        except ValueError:
            self.send_error_json(403, "Forbidden")
            return
        if not target.is_file():
            self.send_error_json(404, "Not found")
            return
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if target.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif target.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif target.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        elif target.suffix == ".svg":
            ctype = "image/svg+xml"
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def serve_output_file(self, kind: str, filename: str, head_only: bool = False, download: bool = False):
        folder = VOICE_DIR if kind == "voice" else TS_DIR if kind == "timestamps" else None
        if folder is None:
            self.send_error_json(404, "Unknown file kind")
            return
        name = Path(unquote(filename)).name
        target = (folder / name).resolve()
        try:
            target.relative_to(folder.resolve())
        except ValueError:
            self.send_error_json(403, "Forbidden")
            return
        if not target.is_file():
            self.send_error_json(404, "File not found")
            return
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        ext = target.suffix.lower()
        if ext == ".wav":
            ctype = "audio/wav"
        elif ext == ".mp3":
            ctype = "audio/mpeg"
        elif ext == ".flac":
            ctype = "audio/flac"
        elif ext == ".ogg":
            ctype = "audio/ogg"
        elif ext == ".srt":
            ctype = "application/x-subrip; charset=utf-8"
        elif ext == ".vtt":
            ctype = "text/vtt; charset=utf-8"
        elif ext == ".json":
            ctype = "application/json; charset=utf-8"
        elif ext == ".txt":
            ctype = "text/plain; charset=utf-8"

        size = target.stat().st_size
        range_header = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if range_header:
            m = re.match(r"bytes=(\d*)-(\d*)$", range_header.strip())
            if m:
                if m.group(1) == "" and m.group(2) != "":
                    length = int(m.group(2))
                    start = max(0, size - length)
                    end = size - 1
                else:
                    start = int(m.group(1) or 0)
                    end = int(m.group(2)) if m.group(2) else size - 1
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.end_headers()
        if head_only:
            return
        try:
            with target.open("rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    # ---- GET ---------------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if path == "/" or path == "/index.html":
                self.serve_static("index.html")
            elif path.startswith("/static/"):
                self.serve_static(path[len("/static/"):])
            elif path == "/api/system":
                self.send_json({"ok": True, **get_system_info()})
            elif path == "/api/voices":
                self.send_json({"ok": True, **get_voices_catalog()})
            elif path == "/api/history":
                self.send_json({"ok": True, "entries": read_history()})
            elif path == "/api/jobs":
                with JOBS_LOCK:
                    jobs = sorted(JOBS.values(), key=lambda j: j.created_at, reverse=True)[:30]
                self.send_json({"ok": True, "jobs": [j.to_dict(include_result=False) for j in jobs]})
            elif path.startswith("/api/jobs/"):
                job_id = path[len("/api/jobs/"):].strip("/")
                with JOBS_LOCK:
                    job = JOBS.get(job_id)
                if not job:
                    self.send_error_json(404, "Job not found")
                else:
                    self.send_json({"ok": True, "job": job.to_dict()})
            elif path.startswith("/files/voice/"):
                self.serve_output_file("voice", path[len("/files/voice/"):], download=qs.get("download", ["0"])[0] == "1")
            elif path.startswith("/files/timestamps/"):
                self.serve_output_file("timestamps", path[len("/files/timestamps/"):], download=qs.get("download", ["0"])[0] == "1")
            elif path == "/favicon.ico":
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_error_json(404, "Not found")
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass
        except Exception as exc:
            safe_console(traceback.format_exc())
            try:
                self.send_error_json(500, f"Server error: {exc}")
            except Exception:
                pass

    def do_HEAD(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/" or path == "/index.html":
                self.serve_static("index.html", head_only=True)
            elif path.startswith("/files/voice/"):
                self.serve_output_file("voice", path[len("/files/voice/"):], head_only=True)
            elif path.startswith("/files/timestamps/"):
                self.serve_output_file("timestamps", path[len("/files/timestamps/"):], head_only=True)
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
        except Exception:
            pass

    # ---- POST --------------------------------------------------------------
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            data = self.read_json()
            if path == "/api/generate":
                cfg = clean_config(data)
                job = Job(cfg)
                with JOBS_LOCK:
                    JOBS[job.id] = job
                    # Trim finished jobs to keep the in-memory list bounded.
                    if len(JOBS) > 60:
                        finished = sorted(
                            (j for j in JOBS.values() if j.status in ("done", "error", "cancelled")),
                            key=lambda j: j.created_at,
                        )
                        for old in finished[: max(0, len(JOBS) - 60)]:
                            JOBS.pop(old.id, None)
                JOB_QUEUE.put(job)
                self.send_json({"ok": True, "job_id": job.id, "job": job.to_dict(include_result=False)})
            elif path.startswith("/api/jobs/") and path.endswith("/cancel"):
                job_id = path[len("/api/jobs/"):-len("/cancel")].strip("/")
                with JOBS_LOCK:
                    job = JOBS.get(job_id)
                if not job:
                    self.send_error_json(404, "Job not found")
                else:
                    job.cancel_event.set()
                    if job.status == "queued":
                        job.set(status="cancelled", stage="Cancelled", message="Cancelled before starting", finished_at=time.time())
                    self.send_json({"ok": True, "job": job.to_dict(include_result=False)})
            elif path.startswith("/api/history/") and path.endswith("/delete"):
                entry_id = path[len("/api/history/"):-len("/delete")].strip("/")
                ok = delete_history_entry(entry_id)
                if not ok:
                    self.send_error_json(404, "History entry not found")
                else:
                    self.send_json({"ok": True})
            elif path == "/api/open-folder":
                kind = str(data.get("kind") or "voice")
                folder = VOICE_DIR if kind == "voice" else TS_DIR if kind == "timestamps" else None
                if folder is None:
                    self.send_error_json(400, "Unknown folder")
                    return
                folder.mkdir(parents=True, exist_ok=True)
                try:
                    if sys.platform.startswith("win"):
                        os.startfile(str(folder))  # type: ignore[attr-defined]
                    elif sys.platform == "darwin":
                        import subprocess
                        subprocess.Popen(["open", str(folder)])
                    else:
                        import subprocess
                        subprocess.Popen(["xdg-open", str(folder)])
                except Exception as exc:
                    self.send_error_json(500, f"Could not open folder: {exc}")
                    return
                self.send_json({"ok": True, "path": str(folder)})
            else:
                self.send_error_json(404, "Not found")
        except ValueError as exc:
            self.send_error_json(400, str(exc))
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass
        except Exception as exc:
            safe_console(traceback.format_exc())
            try:
                self.send_error_json(500, f"Server error: {exc}")
            except Exception:
                pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        # Browsers routinely drop keep-alive connections during reloads; those
        # are not worth a full traceback in the console.
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def main():
    parser = argparse.ArgumentParser(description="Kokoro Voiceover Studio web UI")
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    port = args.port
    httpd = None
    last_err = None
    for candidate in range(port, port + 20):
        try:
            httpd = Server((args.host, candidate), Handler)
            port = candidate
            break
        except OSError as exc:
            last_err = exc
    if httpd is None:
        safe_console(f"Could not bind to a port starting at {args.port}: {last_err}")
        sys.exit(1)

    url = f"http://{args.host}:{port}/"
    safe_console("")
    safe_console("  Kokoro Voiceover Studio is running")
    safe_console(f"  -> {url}")
    safe_console(f"  Voiceovers : {VOICE_DIR}")
    safe_console(f"  Timestamps : {TS_DIR}")
    safe_console("  Press Ctrl+C to stop.")
    safe_console("")

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        safe_console("\nShutting down...")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
