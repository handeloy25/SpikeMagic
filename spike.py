"""SpikeMagic prototype: video in -> word-level captions -> MP4 with burned-in captions.

Usage:
  python spike.py samples/clip.mov out/clip.mp4                  # transcribe + render
  python spike.py samples/clip.mov out/clip.mp4 --model medium   # bigger model, more accurate
  python spike.py samples/clip.mov out/clip.mp4 --language en    # skip language auto-detection
  python spike.py samples/clip.mov out/clip.mp4 --transcript out/clip.json  # re-render from an edited transcript
"""
import argparse, json, os, subprocess
from types import SimpleNamespace

STYLE = dict(
    font="Montserrat ExtraBold",  # must match the font family name of a .ttf in fonts/
    size=0.065,                   # font size as a fraction of video height
    base="&H00FFFFFF",            # ASS colors are &HAABBGGRR: white
    highlight="&H0000E5FF",       # yellow-orange for the active word
    outline="&H00000000",         # black outline
    outline_w=0.006,              # outline width as a fraction of video height
    words_per_line=3,
    margin_v=0.22,                # distance from bottom as a fraction of video height
    margin_x=0.06,                # left/right margin as a fraction of video width
    uppercase=True,
)


def ass_time(t):
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def video_size(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:stream_side_data=rotation", "-of", "json", path],
        capture_output=True, text=True, check=True).stdout
    s = json.loads(out)["streams"][0]
    rot = next((abs(int(d.get("rotation", 0))) for d in s.get("side_data_list", []) if "rotation" in d), 0)
    w, h = s["width"], s["height"]
    return (h, w) if rot in (90, 270) else (w, h)  # phone MOVs are often stored rotated


def merge_split_words(words):
    """Whisper splits "speech-to-speech" into "speech", "-to", "-speech" (and "Spree.com" into "Spree", ".com");
    glue the pieces back together."""
    out = []
    for w in words:
        if out and (w["word"].startswith(("-", ".")) or out[-1]["word"].endswith("-")):
            prev = out[-1]
            prev.update(word=prev["word"] + w["word"], end=w["end"],
                        probability=min(prev["probability"], w["probability"]))
        else:
            out.append(dict(w))
    return out


def transcribe(path, model_name, device, language=None):
    from faster_whisper import WhisperModel  # imported here so re-rendering doesn't need it
    model = WhisperModel(model_name, device=device, compute_type="float16" if device == "cuda" else "int8")
    segments, info = model.transcribe(path, language=language, word_timestamps=True, vad_filter=True)
    words = [dict(word=w.word.strip(), start=w.start, end=w.end, probability=w.probability)
             for s in segments for w in s.words if w.word.strip()]
    words = merge_split_words(words)
    print(f"language={info.language} ({info.language_probability:.0%}) words={len(words)}")
    return words


def chunk_words(words, n):
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) >= n or w.start - cur[-1].end > 0.6 or cur[-1].word[-1:] in ".?!,"):
            chunks.append(cur)
            cur = []
        cur.append(w)
    return chunks + ([cur] if cur else [])


def build_ass(chunks, w, h, st):
    fs, ol = int(h * st["size"]), max(1, int(h * st["outline_w"]))
    mx = int(w * st["margin_x"])  # side margins; long lines wrap inside them
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Cap,{st['font']},{fs},{st['base']},{st['base']},{st['outline']},&H80000000,"
        f"-1,0,0,0,100,100,0,0,1,{ol},0,2,{mx},{mx},{int(h * st['margin_v'])},1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for k, c in enumerate(chunks):
        nxt = chunks[k + 1][0].start if k + 1 < len(chunks) else None
        toks = [x.word.replace("{", "(").replace("}", ")") for x in c]
        if st.get("uppercase"):
            toks = [t.upper() for t in toks]
        for i, wd in enumerate(c):  # one event per word, so the active word is highlighted
            if i + 1 < len(c):
                end = c[i + 1].start
            elif nxt is not None and nxt - wd.end < 0.5:
                end = nxt  # hold the line through short pauses so captions don't blink
            else:
                end = wd.end
            text = " ".join(
                f"{{\\c{st['highlight']}}}{t}{{\\c{st['base']}}}" if j == i else t
                for j, t in enumerate(toks))
            lines.append(f"Dialogue: 0,{ass_time(wd.start)},{ass_time(max(end, wd.start + 0.05))},"
                         f"Cap,,0,0,0,,{text}")
    return "\n".join(lines) + "\n"


def output_size(w, h, min_side):
    """Upscale tiny videos so the short side is at least min_side; captions are drawn at this size."""
    k = max(1.0, min_side / min(w, h))
    even = lambda x: int(round(x * k / 2)) * 2  # libx264 + yuv420p need even dimensions
    return (w, h) if k == 1.0 else (even(w), even(h))


def render(src, ass_path, fonts_dir, dst, size=None):
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    # FFmpeg filter paths: forward slashes, and escape the Windows drive colon
    esc = lambda p: os.path.abspath(p).replace("\\", "/").replace(":", "\\:")
    vf = f"ass='{esc(ass_path)}'" + (f":fontsdir='{esc(fonts_dir)}'" if os.path.isdir(fonts_dir) else "")
    if size:  # scale before drawing captions so the text is rendered sharp at the new size
        vf = f"scale={size[0]}:{size[1]}:flags=lanczos,setsar=1," + vf
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-stats", "-i", src, "-vf", vf,
                    "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", dst], check=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--model", default="small", help="tiny, base, small, medium, large-v3")
    ap.add_argument("--device", default="cpu", help="cpu or cuda")
    ap.add_argument("--language", help="spoken language code, e.g. en (default: auto-detect)")
    ap.add_argument("--fonts", default="fonts")
    ap.add_argument("--min-size", type=int, default=720,
                    help="upscale videos whose short side is below this (0 disables)")
    ap.add_argument("--transcript", help="use this transcript JSON instead of transcribing")
    a = ap.parse_args()

    base = os.path.splitext(a.output)[0]
    if a.transcript:
        words = merge_split_words(json.load(open(a.transcript, encoding="utf-8")))
    else:
        words = transcribe(a.input, a.model, a.device, a.language)
        os.makedirs(os.path.dirname(os.path.abspath(base)), exist_ok=True)
        json.dump(words, open(base + ".json", "w", encoding="utf-8"), indent=1, ensure_ascii=False)
        print(f"transcript saved to {base}.json (edit it, then re-render with --transcript)")

    src_w, src_h = video_size(a.input)
    w, h = output_size(src_w, src_h, a.min_size)
    if (w, h) != (src_w, src_h):
        print(f"upscaling {src_w}x{src_h} -> {w}x{h} so captions stay readable")
    ass_path = base + ".ass"
    chunks = chunk_words([SimpleNamespace(**x) for x in words], STYLE["words_per_line"])
    open(ass_path, "w", encoding="utf-8").write(build_ass(chunks, w, h, STYLE))
    render(a.input, ass_path, a.fonts, a.output, size=(w, h) if (w, h) != (src_w, src_h) else None)
    print(f"done: {a.output}")


if __name__ == "__main__":
    main()
