"""Caption pipeline shared by spike.py and the backend API:
transcribe -> rejoin split words -> group into lines -> ASS subtitles -> burn in with FFmpeg."""
import json, os, re, subprocess
from types import SimpleNamespace

TEMPLATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
MODELS = ("tiny", "base", "small", "medium", "large-v3")
STYLE_KEYS = {  # every caption template must define these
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
OPTIONAL_KEYS = {  # may be left out; these defaults keep older templates looking the same
    "bold": (bool, True),
    "italic": (bool, False),
    "shadow": ((int, float), 0),     # drop-shadow distance as a fraction of video height
    "box_color": (str, None),        # "#RRGGBB" solid box behind the text; outline_width becomes its padding
}
COLOR_KEYS = ("color", "highlight", "outline_color", "box_color")


def template_names():
    names = sorted(f[:-5] for f in os.listdir(TEMPLATES) if f.endswith(".json"))
    return sorted(names, key=lambda n: n != "default")  # default first, then alphabetical


def load_style(name_or_path):
    """Load a caption template: a name from templates/ (e.g. "default") or a path to a .json file.
    Raises ValueError if it is missing or invalid."""
    path = name_or_path if name_or_path.endswith(".json") else os.path.join(TEMPLATES, name_or_path + ".json")
    if not os.path.isfile(path):
        raise ValueError(f"style not found: {path} (available: {', '.join(template_names())})")
    st = json.load(open(path, encoding="utf-8"))
    types = dict(STYLE_KEYS, **{k: t for k, (t, _) in OPTIONAL_KEYS.items()})
    missing, unknown = STYLE_KEYS.keys() - st.keys(), st.keys() - types.keys()
    st = {k: v for k, v in st.items() if not (k in OPTIONAL_KEYS and v is None)}  # null = use the default
    # JSON true/false are Python bools, which also count as ints, so reject them for number fields
    bad = [k for k, t in types.items()
           if k in st and (not isinstance(st[k], t) or isinstance(st[k], bool) and t is not bool)]
    bad += [k for k in COLOR_KEYS
            if isinstance(st.get(k), str) and not re.fullmatch(r"#[0-9A-Fa-f]{6}", st[k])]
    if missing or unknown or bad:
        raise ValueError(f"invalid style {path}: missing={sorted(missing)} unknown={sorted(unknown)} "
                         f"wrong type/format={sorted(set(bad))}")
    return dict({k: d for k, (_, d) in OPTIONAL_KEYS.items()}, **st)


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


def probe(path):
    """Return (width, height, duration in seconds) of a video file."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:stream_side_data=rotation:format=duration", "-of", "json", path],
        capture_output=True, text=True, check=True).stdout
    info = json.loads(out)
    if not info.get("streams"):
        raise ValueError("no video stream")
    s = info["streams"][0]
    rot = next((abs(int(d.get("rotation", 0))) for d in s.get("side_data_list", []) if "rotation" in d), 0)
    w, h = s["width"], s["height"]
    duration = float(info.get("format", {}).get("duration") or 0)
    return ((h, w) if rot in (90, 270) else (w, h)) + (duration,)  # phone MOVs are often stored rotated


_models = {}


def transcribe(path, model_name="small", device="cpu", language=None, on_progress=None):
    """Return (words, info). words is a list of {word, start, end, probability};
    on_progress(fraction) is called as transcription advances."""
    if (model_name, device) not in _models:  # loading a model is slow, so keep it for the next video
        from faster_whisper import WhisperModel  # imported here so re-rendering doesn't need it
        _models[model_name, device] = WhisperModel(
            model_name, device=device, compute_type="float16" if device == "cuda" else "int8")
    segments, info = _models[model_name, device].transcribe(
        path, language=language, word_timestamps=True, vad_filter=True)
    words = []
    for s in segments:  # segments is a generator: the audio is transcribed as we iterate
        words += [dict(word=w.word.strip(), start=w.start, end=w.end, probability=w.probability)
                  for w in s.words if w.word.strip()]
        if on_progress and info.duration:
            on_progress(min(1.0, s.end / info.duration))
    return merge_split_words(words), dict(language=info.language,
                                          language_probability=info.language_probability)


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
    boxed = st["box_color"] is not None
    border = ass_color(st["box_color"] if boxed else st["outline_color"])  # BorderStyle 3 fills the box with it
    bold, italic = -1 if st["bold"] else 0, -1 if st["italic"] else 0
    shadow = f"{round(h * st['shadow'], 1):g}"
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Cap,{st['font']},{fs},{base},{base},{border},&H80000000,"
        f"{bold},{italic},0,0,100,100,0,0,{3 if boxed else 1},{ol},{shadow},2,{mx},{mx},"
        f"{int(h * st['margin_bottom'])},1",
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


def make_ass(words, w, h, st):
    """Transcript words -> complete .ass file text for a w x h video in style st."""
    words = merge_split_words(words)
    return build_ass(chunk_words([SimpleNamespace(**x) for x in words], st["words_per_line"]), w, h, st)


def output_size(w, h, min_side):
    """Upscale tiny videos so the short side is at least min_side; captions are drawn at this size."""
    k = max(1.0, min_side / min(w, h))
    even = lambda x: int(round(x * k / 2)) * 2  # libx264 + yuv420p need even dimensions
    return (w, h) if k == 1.0 else (even(w), even(h))


def render(src, ass_path, fonts_dir, dst, size=None, duration=None, on_progress=None):
    """Burn ass_path into src and write dst. size=(w, h) scales the video first.
    With on_progress and duration, reports progress as a fraction instead of printing FFmpeg stats."""
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    # FFmpeg filter paths: forward slashes, and escape the Windows drive colon
    esc = lambda p: os.path.abspath(p).replace("\\", "/").replace(":", "\\:")
    vf = f"ass='{esc(ass_path)}'" + (f":fontsdir='{esc(fonts_dir)}'" if os.path.isdir(fonts_dir) else "")
    if size:  # scale before drawing captions so the text is rendered sharp at the new size
        vf = f"scale={size[0]}:{size[1]}:flags=lanczos,setsar=1," + vf
    args = ["-i", src, "-vf", vf,
            "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", dst]
    if not (on_progress and duration):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-stats"] + args, check=True)
        return
    p = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-nostats", "-progress", "pipe:1"] + args,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for line in p.stdout:  # FFmpeg writes key=value lines, e.g. out_time_us=1234567
        key, _, val = line.strip().partition("=")
        if key == "out_time_us" and val.isdigit():
            on_progress(min(1.0, int(val) / 1e6 / duration))
    err = p.stderr.read()
    if p.wait():
        raise RuntimeError(f"ffmpeg failed: {err.strip()[-500:]}")
