"""SpikeMagic API: upload a video, transcribe it, edit the transcript, preview and render captions.

Run from the repo root:  python -m uvicorn backend.app.main:app --port 8000
Interactive docs:        http://localhost:8000/docs

Each video lives in data/<id>/: source.<ext>, meta.json, transcript.json, captions.ass, output.mp4.
Transcription and rendering run in background threads; poll GET /videos/{id} for their status.
"""
import json, os, re, shutil, threading, time, uuid
from typing import Literal, Optional

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field, field_validator, model_validator

from . import captions as cap

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.abspath(os.environ.get("SPIKEMAGIC_DATA", os.path.join(ROOT, "data")))
FONTS = os.path.abspath(os.environ.get("SPIKEMAGIC_FONTS", os.path.join(ROOT, "fonts")))
DEVICE = os.environ.get("SPIKEMAGIC_DEVICE", "cpu")  # "cuda" on a machine with an NVIDIA GPU
MIN_SIZE = 720  # upscale videos whose short side is smaller, so captions stay readable
VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".mkv", ".webm")
FONT_EXTS = (".ttf", ".otf")
BUSY = ("queued", "running")

# Websites allowed to call this API from the browser, besides any localhost page (the UI dev server).
# Only list our own UI: any page listed here can upload, read and delete videos while the API runs.
# Add more without editing code: SPIKEMAGIC_ALLOWED_ORIGINS="https://a.example,https://b.example"
UI_ORIGINS = ["https://spike-caption-studio.lovable.app"] + [o.strip().rstrip("/") for o in os.environ.get("SPIKEMAGIC_ALLOWED_ORIGINS", "").split(",")
                   if o.strip()]

app = FastAPI(title="SpikeMagic API", version="0.1")
app.add_middleware(
    CORSMiddleware, allow_origins=UI_ORIGINS, allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    # A public website calling localhost needs Chrome's private-network opt-in on the preflight.
    allow_private_network=True,
    allow_methods=["*"], allow_headers=["*"], expose_headers=["Content-Disposition"])

_meta_lock = threading.Lock()      # meta.json read-modify-write
_whisper_lock = threading.Lock()   # one transcription at a time: Whisper uses every CPU core
_ffmpeg_lock = threading.Lock()    # one render at a time, for the same reason


# ---------- storage ----------

def _dir(vid):
    if not re.fullmatch(r"[0-9a-f]{12}", vid) or not os.path.isfile(os.path.join(DATA, vid, "meta.json")):
        raise HTTPException(404, "video not found")
    return os.path.join(DATA, vid)


def _write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)  # atomic, so readers never see a half-written file


def _meta(vid):
    with _meta_lock:
        return json.load(open(os.path.join(_dir(vid), "meta.json"), encoding="utf-8"))


def _update(vid, section, **fields):
    with _meta_lock:
        path = os.path.join(DATA, vid, "meta.json")
        m = json.load(open(path, encoding="utf-8"))
        m[section].update(fields)
        _write_json(path, m)
        return m


def _mark_render_outdated(vid):
    if _meta(vid)["render"]["status"] == "done":
        _update(vid, "render", outdated=True)


def _job(status="none"):
    return dict(status=status, progress=0.0, error=None)


def _recover_interrupted_jobs():
    """Jobs run in this process, so any still marked running after a restart were cut off."""
    if not os.path.isdir(DATA):
        return
    for vid in os.listdir(DATA):
        path = os.path.join(DATA, vid, "meta.json")
        if os.path.isfile(path):
            m = json.load(open(path, encoding="utf-8"))
            for section in ("transcription", "render"):
                if m[section]["status"] in BUSY:
                    m[section].update(status="error", error="interrupted: the server restarted")
            _write_json(path, m)


_recover_interrupted_jobs()


# ---------- request bodies ----------

class Word(BaseModel):
    word: str
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    probability: float = Field(default=1.0, ge=0, le=1)  # words added by hand count as certain

    @field_validator("word")
    @classmethod
    def not_blank(cls, v):
        if not v.strip():
            raise ValueError("word must not be empty")
        return v.strip()

    @model_validator(mode="after")
    def ordered(self):
        if self.end < self.start:
            raise ValueError("end must not be before start")
        return self


class TranscribeRequest(BaseModel):
    language: Optional[str] = Field(default=None, pattern=r"^[a-z]{2,3}$", description="e.g. en; omit to auto-detect")
    model: Literal[cap.MODELS] = "small"


class RenderRequest(BaseModel):
    style: str = "default"


def _style(name):
    if name not in cap.template_names():
        raise HTTPException(404, f"style not found: {name} (available: {', '.join(cap.template_names())})")
    try:
        return cap.load_style(name)
    except ValueError as e:
        raise HTTPException(500, str(e))


# ---------- general ----------

@app.get("/health")
def health():
    return dict(ok=True, ffmpeg=bool(shutil.which("ffmpeg")), ffprobe=bool(shutil.which("ffprobe")))


@app.get("/templates")
def templates():
    """Caption styles. Use the id as ?style= / {"style": ...}."""
    return [dict(id=n, **cap.load_style(n)) for n in cap.template_names()]


@app.get("/fonts")
def fonts():
    """Font files for the browser preview. Pass every url to JASSUB's `fonts` option."""
    files = sorted(f for f in os.listdir(FONTS) if f.lower().endswith(FONT_EXTS)) if os.path.isdir(FONTS) else []
    return [dict(file=f, url=f"/fonts/{f}") for f in files]


@app.get("/fonts/{name}")
def font_file(name: str):
    if name not in [f["file"] for f in fonts()]:
        raise HTTPException(404, "font not found")
    return FileResponse(os.path.join(FONTS, name))


# ---------- videos ----------

@app.post("/videos", status_code=201)
def upload(file: UploadFile = File(...)):
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(400, f"unsupported file type {ext or '(none)'}; use one of {', '.join(VIDEO_EXTS)}")
    vid = uuid.uuid4().hex[:12]
    d = os.path.join(DATA, vid)
    os.makedirs(d)
    src = os.path.join(d, "source" + ext)
    with open(src, "wb") as f:
        shutil.copyfileobj(file.file, f, 1 << 20)
    try:
        w, h, duration = cap.probe(src)
    except Exception:
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(400, "could not read this file as a video")
    ow, oh = cap.output_size(w, h, MIN_SIZE)
    meta = dict(id=vid, filename=file.filename, source="source" + ext, created=time.time(),
                width=w, height=h, duration=duration, output_width=ow, output_height=oh,
                transcription=_job(), render=_job())
    meta["transcription"].update(language=None, model=None)
    meta["render"].update(style=None, outdated=False)  # outdated: transcript changed since the last render
    _write_json(os.path.join(d, "meta.json"), meta)
    return meta


@app.get("/videos")
def list_videos():
    """All videos, newest first."""
    vids = [v for v in os.listdir(DATA) if os.path.isfile(os.path.join(DATA, v, "meta.json"))] \
        if os.path.isdir(DATA) else []
    return sorted((_meta(v) for v in vids), key=lambda m: m["created"], reverse=True)


@app.get("/videos/{vid}")
def get_video(vid: str):
    """Video info plus transcription and render status (none, queued, running, done, error) and progress 0-1."""
    return _meta(vid)


@app.delete("/videos/{vid}", status_code=204)
def delete_video(vid: str):
    m = _meta(vid)
    if m["transcription"]["status"] in BUSY or m["render"]["status"] in BUSY:
        raise HTTPException(409, "wait for transcription/rendering to finish")
    shutil.rmtree(_dir(vid))


@app.get("/videos/{vid}/source")
def source(vid: str):
    """The original video, for the editor's <video> element (supports seeking)."""
    m = _meta(vid)
    return FileResponse(os.path.join(_dir(vid), m["source"]))


# ---------- transcription ----------

def _transcribe_job(vid, model, language):
    d = os.path.join(DATA, vid)
    try:
        with _whisper_lock:
            _update(vid, "transcription", status="running")
            words, info = cap.transcribe(
                os.path.join(d, _meta(vid)["source"]), model, DEVICE, language,
                on_progress=lambda p: _update(vid, "transcription", progress=round(p, 3)))
        _write_json(os.path.join(d, "transcript.json"), words)
        _update(vid, "transcription", status="done", progress=1.0, language=info["language"])
        _mark_render_outdated(vid)
    except Exception as e:
        _update(vid, "transcription", status="error", error=f"{type(e).__name__}: {e}")


@app.post("/videos/{vid}/transcribe", status_code=202)
def start_transcription(vid: str, req: Optional[TranscribeRequest] = None):
    """Start transcribing in the background. Replaces any existing transcript when it finishes."""
    req = req or TranscribeRequest()
    with _meta_lock:  # check-and-set in one step, so two clicks can't start two jobs
        path = os.path.join(_dir(vid), "meta.json")
        m = json.load(open(path, encoding="utf-8"))
        if m["transcription"]["status"] in BUSY:
            raise HTTPException(409, "already transcribing")
        m["transcription"] = dict(_job("queued"), language=req.language, model=req.model)
        _write_json(path, m)
    threading.Thread(target=_transcribe_job, args=(vid, req.model, req.language), daemon=True).start()
    return m


def _transcript_path(vid):
    path = os.path.join(_dir(vid), "transcript.json")
    if not os.path.isfile(path):
        raise HTTPException(409, "no transcript yet: POST /videos/{id}/transcribe first")
    return path


@app.get("/videos/{vid}/transcript")
def get_transcript(vid: str):
    """List of {word, start, end, probability}; times in seconds. Low probability = Whisper was unsure."""
    return json.load(open(_transcript_path(vid), encoding="utf-8"))


@app.put("/videos/{vid}/transcript")
def put_transcript(vid: str, words: list[Word]):
    """Replace the transcript with an edited one (fix words, adjust timings, add or remove words)."""
    if _meta(vid)["transcription"]["status"] in BUSY:
        raise HTTPException(409, "transcription in progress")
    _transcript_path(vid)
    saved = [w.model_dump() for w in sorted(words, key=lambda w: w.start)]
    _write_json(os.path.join(_dir(vid), "transcript.json"), saved)
    _mark_render_outdated(vid)
    return saved


# ---------- captions ----------

def _ass(vid, style):
    m = _meta(vid)
    words = json.load(open(_transcript_path(vid), encoding="utf-8"))
    return cap.make_ass(words, m["output_width"], m["output_height"], style)


@app.get("/videos/{vid}/ass", response_class=PlainTextResponse)
def get_ass(vid: str, style: str = "default"):
    """The exact ASS subtitles the export burns in. Draw them over the video with JASSUB for the preview."""
    return _ass(vid, _style(style))


def _render_job(vid, style):
    d = os.path.join(DATA, vid)
    try:
        with _ffmpeg_lock:
            _update(vid, "render", status="running")
            m = _meta(vid)
            ass_path = os.path.join(d, "captions.ass")
            with open(ass_path, "w", encoding="utf-8") as f:
                f.write(_ass(vid, style))
            size = (m["output_width"], m["output_height"])
            tmp = os.path.join(d, "output.tmp.mp4")
            cap.render(os.path.join(d, m["source"]), ass_path, FONTS, tmp,
                       size=size if size != (m["width"], m["height"]) else None, duration=m["duration"],
                       on_progress=lambda p: _update(vid, "render", progress=round(p, 3)))
            os.replace(tmp, os.path.join(d, "output.mp4"))  # never serve a half-written file
        _update(vid, "render", status="done", progress=1.0)
    except Exception as e:
        _update(vid, "render", status="error", error=f"{type(e).__name__}: {getattr(e, 'detail', e)}")


@app.post("/videos/{vid}/render", status_code=202)
def start_render(vid: str, req: Optional[RenderRequest] = None):
    """Burn the current transcript into the video in the background, using a caption style."""
    req = req or RenderRequest()
    style = _style(req.style)
    _transcript_path(vid)
    with _meta_lock:
        path = os.path.join(_dir(vid), "meta.json")
        m = json.load(open(path, encoding="utf-8"))
        if m["render"]["status"] in BUSY:
            raise HTTPException(409, "already rendering")
        if m["transcription"]["status"] in BUSY:
            raise HTTPException(409, "transcription in progress")
        m["render"] = dict(_job("queued"), style=req.style, outdated=False)
        _write_json(path, m)
    threading.Thread(target=_render_job, args=(vid, style), daemon=True).start()
    return m


@app.get("/videos/{vid}/download")
def download(vid: str):
    """The captioned MP4 from the last finished render."""
    m = _meta(vid)
    path = os.path.join(_dir(vid), "output.mp4")
    if m["render"]["status"] != "done" or not os.path.isfile(path):
        raise HTTPException(409, "not rendered yet: POST /videos/{id}/render first")
    name = os.path.splitext(m["filename"] or "video")[0] + "_captioned.mp4"
    return FileResponse(path, media_type="video/mp4", filename=name)
