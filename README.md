# Kokoro Voiceover Studio

A local, ComfyUI-style web UI for creating voiceovers and timestamp files with
[Kokoro TTS](https://huggingface.co/hexgrad/Kokoro-82M). It is a thin, dependency-free
web layer over the Kokoro Python package already installed in `.venv`.

## Requirements

- Python 3.10+ with the Kokoro package installed in `.venv`:
  `pip install kokoro soundfile numpy`
- PyTorch (CPU or CUDA build; MPS on Apple Silicon).
- Optional G2P extras for Japanese and Mandarin: `pip install "misaki[ja]"` / `pip install "misaki[zh]"`.

## Start

Double-click **`run_ui.bat`**, or run:

```bat
.venv\Scripts\python.exe webui\server.py
```

The browser opens at **http://127.0.0.1:7860/**. Press `Ctrl+C` in the console to stop.
Use `--port 8000` or `--no-browser` if needed.

## Output folders

The app keeps audio and captions separate, exactly as requested:

| What | Folder |
| --- | --- |
| Voiceovers (`.wav`, `.flac`, `.ogg`, `.mp3`) | `outputs/voice/` |
| Timestamps (`.srt`, `.vtt`, `.json`, `.txt`) | `outputs/timestamps/` |

Both files of one render share the same name, for example
`outputs/voice/voiceover_20261215-143022.wav` and
`outputs/timestamps/voiceover_20261215-143022.srt`.
A small `outputs/history.json` keeps the in-app history. Deleting a render from the
History panel deletes its files too.

## What you can control

- **Script** — multi-line editor, character/word counter, duration estimate, `.txt` import.
- **Voice Lab** — all 54 Kokoro voices grouped by language/gender, single voice or a
  weighted blend of any number of voices, speed (`0.5×`–`2×`), and a custom `.pt` voice file.
- **Synthesizer** — American/British English, Spanish, French, Hindi, Italian, Japanese,
  Portuguese and Mandarin; CPU/CUDA/MPS selection; model repo (including
  `hexgrad/Kokoro-82M-v1.1-zh`); transformer G2P (`trf`) toggle; chunk split regex.
- **Timestamps** — pause between chunks, cue length (chunk/sentence/word), and SRT, VTT,
  JSON and TXT formats. JSON includes chunk, sentence and word timings plus phonemes.
- **Export** — WAV/FLAC/OGG/MP3, encoding/bit depth, gain, peak normalization, filename prefix,
  and buttons that open the two output folders.
- **Run panel** — progress, stage messages, cancel, event log, audio player, downloads,
  copy-to-clipboard, and persistent history.

Settings and node positions are saved in browser `localStorage`. The **Reset** button restores
defaults without deleting any files.

## Notes

- The first render loads the Kokoro model and may download voices from Hugging Face.
  Voice dropdowns mark voices already in the local cache; the two voices used by the default
  blend (`am_adam`, `bm_george`) are cached in this project.
- This environment has the CPU-only PyTorch build, so CUDA is reported as unavailable.
- Kokoro always synthesizes at 24 kHz.
- English pipelines expose token timings, so word-level SRT/VTT/JSON cues are exact there.
  Other languages fall back to sentence/chunk-level timings.
- Japanese and Mandarin Chinese need the optional G2P packages `misaki[ja]` and
  `misaki[zh]`. This environment does not have them, so the UI disables those two
  languages and shows the install command instead of failing at render time.
- `make_voiceover.py`, `voiceover.wav` and `voiceover.srt` are left untouched.
