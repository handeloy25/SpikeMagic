# SpikeMagic
Internal AI video captioning tool for SpikeUp Creative (Submagic alternative).
ClickUp parent task: "SpikeMagic – AI Video Captioning Tool (Submagic Alternative)".

## Stack
- spike.py: command-line tool (transcribe -> ASS captions -> FFmpeg burn-in), a thin wrapper around
  backend/app/captions.py, which the API uses too. Keep caption logic there so CLI, preview and export match.
- backend/: Python 3.12, FastAPI, faster-whisper (word_timestamps=True, vad_filter=True), FFmpeg + libass
- Frontend: separate repo github.com/handeloy25/spikemagic-studio (local: ../spikemagic-studio), built in
  Lovable (React + TypeScript, TanStack Start, Vite) and synced both ways: pushing to its main updates Lovable.
  Its README lists rules Lovable manages; never rewrite its pushed history.
- Captions are rendered as ASS subtitles and burned in with FFmpeg. The editor preview must use the same
  ASS (JASSUB) so the preview matches the export.

## Rules
- Build in small steps; each step must work end-to-end on a real video in samples/ before moving on.
- Never commit videos, models or outputs: samples/ and out/ are gitignored.
- Transcript format: JSON list of {word, start, end, probability}.
- Caption styles are JSON templates in backend/app/templates/.
- MVP scope only. Do not add accounts, batch processing, B-roll, silence removal or integrations.

## Commands
- Prototype: python spike.py samples/clip.mov out/clip.mp4
- Re-render after editing the transcript: python spike.py samples/clip.mov out/clip.mp4 --transcript out/clip.json
- Backend API: python -m uvicorn backend.app.main:app --port 8000 (docs at http://localhost:8000/docs)
- Fonts for the templates: python scripts/get_fonts.py (fonts/ is gitignored)
