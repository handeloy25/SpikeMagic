"""SpikeMagic prototype: video in -> word-level captions -> MP4 with burned-in captions.

Usage:
  python spike.py samples/clip.mov out/clip.mp4                  # transcribe + render
  python spike.py samples/clip.mov out/clip.mp4 --model medium   # bigger model, more accurate
  python spike.py samples/clip.mov out/clip.mp4 --language en    # skip language auto-detection
  python spike.py samples/clip.mov out/clip.mp4 --style default  # caption template from templates/
  python spike.py samples/clip.mov out/clip.mp4 --transcript out/clip.json  # re-render from an edited transcript
"""
import argparse, json, os, re, subprocess
from types import SimpleNamespace

TEMPLATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
STYLE_KEYS = {  # every caption template must define exactly these
    "name": str,
    "font": str,             # font family name of a .ttf in fonts/
    "size": (int, float),    # font size as a fraction of video height
    "color": str,            # "#RRGGBB" text color
    "highlight": str,        # "#RRGGBB" color of the word being spoken
    "outline_color": str,    # "#RRGGBB"
    "outline_width": (int, float),  # fraction of video height
    "words_per_line": int,
    "margin_bottom": (int, float),  # distance from bottom as a fraction of video height
    "margin_x": (int, float),       # left/right margin as a fraction of video width
    "uppercase": bool,
}


def load_style(name_or_path):
    """Load a caption template: a name from templates/ (e.g. "default") or a path to a .json file."""
    path = name_or_path if name_or_path.endswith(".json") else os.path.join(TEMPLATES, name_or_path + ".json")
    if not os.path.isfile(path):
        names = sorted(f[:-5] for f in os.listdir(TEMPLATES) if f.endswith(".json"))
        raise SystemExit(f"style not found: {path} (available: {', '.join(names)})")
    st = json.load(open(path, encoding="utf-8"))
    missing, unknown = STYLE_KEYS.keys() - st.keys(), st.keys() - STYLE_KEYS.keys()
    # JSON true/false are Python bools, which also count as ints, so reject them for number fields
    bad = [k for k, t in STYLE_KEYS.items()
           if k in st and (not isinstance(st[k], t) or isinstance(st[k], bool) and t is not bool)]
    bad += [k for k in ("color", "highlight", "outline_color")
            if isinstance(st.get(k), str) and not re.fullmatch(r"#[0-9A-Fa-f]{6}", st[k])]
    if missing or unknown or bad:
        raise SystemExit(f"invalid style {path}: missing={sorted(missing)} unknown={sorted(unknown)} "
                         f"wrong type/format={sorted(set(bad))}")
    return st


def ass_color(hex_rgb):
    """Convert "#RRGGBB" to ASS "&H00BBGGRR" (ASS stores colors as alpha, blue, green, red)."""
    r, g, b = hex_rgb[1:3], hex_rgb[3:5], hex_rgb[5:7]
    return f"&H00{b}{g}{r}".upper()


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
    fs, ol = int(h * st["size"]), max(1, int(h * st["outline_width"]))
    mx = int(w * st["margin_x"])  # side margins; long lines wrap inside them
    base, hl = ass_color(st["color"]), ass_color(st["highlight"])
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Cap,{st['font']},{fs},{base},{base},{ass_color(st['outline_color'])},&H80000000,"
        f"-1,0,0,0,100,100,0,0,1,{ol},0,2,{mx},{mx},{int(h * st['margin_bottom'])},1",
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
                f"{{\\c{hl}}}{t}{{\\c{base}}}" if j == i else t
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
    ap.add_argument("--style", default="default",
                    help="caption template: a name from templates/ or a path to a .json file")
    ap.add_argument("--fonts", default="fonts")
    ap.add_argument("--min-size", type=int, default=720,
                    help="upscale videos whose short side is below this (0 disables)")
    ap.add_argument("--transcript", help="use this transcript JSON instead of transcribing")
    a = ap.parse_args()
    style = load_style(a.style)  # fail fast on a bad template, before the slow transcription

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
    chunks = chunk_words([SimpleNamespace(**x) for x in words], style["words_per_line"])
    open(ass_path, "w", encoding="utf-8").write(build_ass(chunks, w, h, style))
    render(a.input, ass_path, a.fonts, a.output, size=(w, h) if (w, h) != (src_w, src_h) else None)
    print(f"done: {a.output}")


if __name__ == "__main__":
    main()
