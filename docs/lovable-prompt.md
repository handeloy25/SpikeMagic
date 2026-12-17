# Lovable prompt for the SpikeMagic editor

Paste everything below the line into Lovable as the first message. Afterwards, change one thing
per message ("make the transcript panel wider") rather than re-pasting this.

---

Build **SpikeMagic**, an internal web app for our video team that adds animated word-by-word captions
to short videos (like Submagic). Use React + TypeScript + Vite + Tailwind + shadcn/ui.

## Hard rules
- **Frontend only.** Do NOT add Supabase, a database, authentication, user accounts, edge functions or any
  backend of your own. All data and processing comes from our existing REST API described below.
- No batch processing, B-roll, silence removal or third-party integrations. Keep to the screens below.
- The API base URL comes from `import.meta.env.VITE_API_URL`, defaulting to `http://localhost:8000`.
- Put every API call in one file, `src/api.ts`, with the TypeScript types below.
- **Mock mode:** our API runs on a local machine that your preview cannot reach. Add a mock implementation
  of `src/api.ts` (fake transcript, fake progress that advances over a few seconds, fake template) used when
  `VITE_USE_MOCKS=true` **or** when `GET /health` fails. In mock mode, play the video the user picked
  locally with `URL.createObjectURL`. Show a small "Demo data" badge when mocks are active.

## Screens

### 1. Home
- Big drag-and-drop upload area (accepts .mp4 .mov .m4v .mkv .webm), with an upload progress bar.
- Language select next to it: "Auto-detect" (default) or English (`en`). Optional: model select
  (`small` default, `medium` = "more accurate, slower").
- After upload, immediately start transcription and open the editor.
- Below: list of recent videos (`GET /videos`) with filename, duration, created date, status chips for
  transcription and render, and a delete button with a confirm dialog.

### 2. Editor (`/videos/:id`)
Two columns on desktop: video on the left, transcript on the right. Header with filename, style picker
and an **Export** button.

**While transcribing:** show the video and a progress bar ("Transcribing… 40%"), polling
`GET /videos/:id` every second. On `error`, show the message and a Retry button.

**Video + live caption preview:**
- A `<video controls>` element playing `GET /videos/:id/source`.
- Draw captions on top of it with **JASSUB** (`npm install jassub`), the browser build of the same
  subtitle renderer we use for the export, so the preview matches the final video exactly:
  - Fetch the subtitle text from `GET /videos/:id/ass?style=<style>` and pass it as `subContent`.
  - Pass every font URL from `GET /fonts` (prefixed with the API base URL) as `fonts`.
  - JASSUB needs its worker and wasm files: copy them from `node_modules/jassub/dist/` to `public/`
    and pass `workerUrl` / `wasmUrl` (follow the README of the installed jassub version).
  - After every transcript save or style change, refetch the ASS text and call `setTrack(newText)`.
    Destroy the instance on unmount.
  - Never draw captions with HTML/CSS. If JASSUB fails to load, show the video without captions and a
    small warning; do not fake it.

**Transcript editor:**
- Show words as inline chips in reading order, grouped into paragraphs where there is a pause > 1s.
- The chip whose time range contains the video's current time is highlighted and kept scrolled into view.
- Clicking a word seeks the video to its `start`.
- Double-click (or Enter on a focused chip) edits the word text inline; Enter saves, Escape cancels.
- Words with `probability < 0.5` get a subtle orange underline ("Whisper was unsure") and a counter
  at the top: "7 words to check" that jumps to the next one.
- Small actions on a selected word: delete; add a word after it (new word takes the time between the
  two words, or 0.3s after this one).
- Save edits with `PUT /videos/:id/transcript` (debounced 600 ms, whole list), show "Saving… / Saved".

**Style picker:** a select filled from `GET /templates` (show `name`, use `id`). Changing it refreshes the
preview.

**Export:**
- `POST /videos/:id/render` with `{ "style": "<id>" }`, then poll `GET /videos/:id` and show
  "Rendering… 63%".
- When `render.status === "done"`, show a Download button linking to `GET /videos/:id/download`.
- If `render.outdated` is true, show "Transcript changed since the last export. Export again."

## API

All JSON. Errors come back as `{ "detail": string }` (or a list for invalid bodies) with status 4xx;
show `detail` in a toast. `409` means "not possible right now" (e.g. already rendering).

```ts
type JobStatus = "none" | "queued" | "running" | "done" | "error";

interface Video {
  id: string;
  filename: string;
  created: number;          // unix seconds
  width: number; height: number; duration: number;   // seconds
  transcription: { status: JobStatus; progress: number; error: string | null;
                   language: string | null; model: string | null };   // progress 0..1
  render: { status: JobStatus; progress: number; error: string | null;
            style: string | null; outdated: boolean };
}

interface Word { word: string; start: number; end: number; probability: number } // seconds; probability 0..1

interface Template {
  id: string; name: string; font: string;
  color: string; highlight: string; outline_color: string;   // "#RRGGBB"
  size: number; outline_width: number; words_per_line: number;
  margin_bottom: number; margin_x: number; uppercase: boolean;
}

interface FontFile { file: string; url: string }   // url is relative to the API base URL
```

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/health` | | `{ ok: true, ffmpeg: boolean, ffprobe: boolean }` |
| GET | `/templates` | | `Template[]` |
| GET | `/fonts` | | `FontFile[]` |
| POST | `/videos` | multipart form, field `file` | `Video` (201) |
| GET | `/videos` | | `Video[]`, newest first |
| GET | `/videos/:id` | | `Video` |
| DELETE | `/videos/:id` | | 204 |
| GET | `/videos/:id/source` | | the original video file (supports seeking) |
| POST | `/videos/:id/transcribe` | `{ language?: "en", model?: "small" \| "medium" }` | `Video` (202), runs in background |
| GET | `/videos/:id/transcript` | | `Word[]` (409 if not transcribed yet) |
| PUT | `/videos/:id/transcript` | `Word[]` | saved `Word[]` |
| GET | `/videos/:id/ass?style=default` | | subtitle file as plain text |
| POST | `/videos/:id/render` | `{ style: string }` | `Video` (202), runs in background |
| GET | `/videos/:id/download` | | the captioned MP4 (409 until rendered) |

## Look and feel
Clean, dark UI suited to video work; our brand accent is a warm yellow (#FFE500). Desktop first, but
usable on a laptop screen. Empty states and loading skeletons everywhere data loads.
