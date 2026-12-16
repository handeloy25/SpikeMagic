# SpikeMagic

AI video captioning prototype for the SpikeUp Creative team.

## Setup
1. Install Python 3.12+, FFmpeg and Git.
2. `python -m venv .venv`, then activate it (Mac: `source .venv/bin/activate`, Windows: `.venv\Scripts\activate`).
3. `pip install -r requirements.txt`
4. Put a few creator clips in `samples/` and the caption font (.ttf, e.g. Montserrat ExtraBold) in `fonts/`.

## Run
    python spike.py samples/clip.mov out/clip.mp4

The first run downloads the Whisper model (about 500 MB for `small`).
Edit `out/clip.json` to fix words, then re-render with `--transcript out/clip.json`.
