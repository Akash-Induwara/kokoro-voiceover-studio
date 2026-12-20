import numpy as np
import soundfile as sf
from kokoro import KPipeline

# 1. Initialize Kokoro on CPU ('a' = American English)
pipeline = KPipeline(lang_code="a", device="cpu")

# 2. Blend two voices (change weights or voice IDs to test)
v1 = pipeline.load_voice("am_adam")
v2 = pipeline.load_voice("bm_george")
blended_voice = (0.6 * v1) + (0.4 * v2)

script = """
In 2008, a single hidden bet nearly collapsed the global banking system.
Most investors never saw it coming until it was already too late.
"""

def format_srt_time(seconds):
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    ms = int((seconds - int(seconds)) * 1000)
    return f"{hrs:02}:{mins:02}:{secs:02},{ms:03}"

audio_chunks = []
srt_lines = []
current_time = 0.0
sample_rate = 24000

for idx, (graphemes, phonemes, audio) in enumerate(
    pipeline(script.strip(), voice=blended_voice, speed=1.0), start=1
):
    duration = len(audio) / sample_rate
    start_str = format_srt_time(current_time)
    end_str = format_srt_time(current_time + duration)

    srt_lines.append(f"{idx}\n{start_str} --> {end_str}\n{graphemes.strip()}\n")
    audio_chunks.append(audio)
    current_time += duration

sf.write("voiceover.wav", np.concatenate(audio_chunks), sample_rate)
with open("voiceover.srt", "w", encoding="utf-8") as f:
    f.write("\n".join(srt_lines))

print("Saved voiceover.wav and voiceover.srt!")