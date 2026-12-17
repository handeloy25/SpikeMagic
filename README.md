# SpikeMagic

AI video captioning prototype for the SpikeUp Creative team.

## Setup
1. Install Python 3.12+, FFmpeg and Git.
2. `python -m venv .venv`, then activate it (Mac: `source .venv/bin/activate`, Windows: `.venv\Scripts\activate`).
3. `pip install -r requirements.txt`
4. Put a few creator clips in `samples/` and Montserrat ExtraBold (.ttf, used by the default style) in `fonts/`.
5. `python scripts/get_fonts.py` downloads the free DejaVu and Liberation fonts the other styles use into `fonts/`.

## Run
    python spike.py samples/clip.mov out/clip.mp4

The first run downloads the Whisper model (about 500 MB for `small`).
Edit `out/clip.json` to fix words, then re-render with `--transcript out/clip.json`.

## Backend API
The web editor talks to a small API that does the same work as `spike.py`. Start it with:

    python -m uvicorn backend.app.main:app --port 8000

Then open http://localhost:8000/docs to see and try every endpoint. Uploaded videos, transcripts
and renders are stored in `data/` (gitignored). Typical flow:

1. `POST /videos` (upload) → `POST /videos/{id}/transcribe` → poll `GET /videos/{id}` until done
2. `GET` / `PUT /videos/{id}/transcript` to show and fix words
3. `GET /videos/{id}/ass?style=default` for the live preview (drawn with JASSUB, fonts from `GET /fonts`)
4. `POST /videos/{id}/render` → poll `GET /videos/{id}` → `GET /videos/{id}/download`

The editor UI lives in its own repo, `spikemagic-studio` (built with Lovable); its README explains
how to run it against this API.

## Caption styles
Caption styles are JSON templates in `backend/app/templates/`. Pick one with `--style <name>` (default: `default`),
or pass a path to your own file: `--style my_style.json`. Every template needs all of these keys:

| Key | Meaning |
| --- | --- |
| `name` | Display name |
| `font` | Font family name of a .ttf in `fonts/` |
| `size` | Font size as a fraction of video height (0.065 = 6.5%) |
| `color`, `highlight`, `outline_color` | `#RRGGBB` colors; `highlight` marks the word being spoken |
| `outline_width` | Outline width as a fraction of video height |
| `words_per_line` | Maximum words shown at once |
| `margin_bottom` | Distance from the bottom as a fraction of video height |
| `margin_x` | Left/right margin as a fraction of video width |
| `uppercase` | `true` to show captions in capitals |

Optional keys (defaults in brackets):

| Key | Meaning |
| --- | --- |
| `bold` | Bold text [`true`] |
| `italic` | Italic text [`false`] |
| `shadow` | Drop-shadow distance as a fraction of video height [`0`] |
| `box_color` | `#RRGGBB` solid box behind the text; `outline_width` becomes the box padding [none] |

Every font a template names must be in `fonts/` (the folder itself, not a subfolder); otherwise the export falls
back to a system font and stops matching the browser preview.
