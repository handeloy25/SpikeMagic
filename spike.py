"""SpikeMagic prototype: video in -> word-level captions -> MP4 with burned-in captions.

Usage:
  python spike.py samples/clip.mov out/clip.mp4                  # transcribe + render
  python spike.py samples/clip.mov out/clip.mp4 --model medium   # bigger model, more accurate
  python spike.py samples/clip.mov out/clip.mp4 --language en    # skip language auto-detection
  python spike.py samples/clip.mov out/clip.mp4 --style default  # caption template (backend/app/templates/)
  python spike.py samples/clip.mov out/clip.mp4 --transcript out/clip.json  # re-render from an edited transcript
"""
import argparse, json, os

from backend.app.captions import MODELS, load_style, make_ass, merge_split_words, output_size, probe, render, transcribe


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--model", default="small", choices=MODELS, help="bigger is more accurate but slower")
    ap.add_argument("--device", default="cpu", help="cpu or cuda")
    ap.add_argument("--language", help="spoken language code, e.g. en (default: auto-detect)")
    ap.add_argument("--style", default="default",
                    help="caption template: a name from backend/app/templates/ or a path to a .json file")
    ap.add_argument("--fonts", default="fonts")
    ap.add_argument("--min-size", type=int, default=720,
                    help="upscale videos whose short side is below this (0 disables)")
    ap.add_argument("--transcript", help="use this transcript JSON instead of transcribing")
    a = ap.parse_args()
    try:
        style = load_style(a.style)  # fail fast on a bad template, before the slow transcription
    except ValueError as e:
        raise SystemExit(str(e))

    base = os.path.splitext(a.output)[0]
    if a.transcript:
        words = merge_split_words(json.load(open(a.transcript, encoding="utf-8")))
    else:
        words, info = transcribe(a.input, a.model, a.device, a.language)
        print(f"language={info['language']} ({info['language_probability']:.0%}) words={len(words)}")
        os.makedirs(os.path.dirname(os.path.abspath(base)), exist_ok=True)
        json.dump(words, open(base + ".json", "w", encoding="utf-8"), indent=1, ensure_ascii=False)
        print(f"transcript saved to {base}.json (edit it, then re-render with --transcript)")

    src_w, src_h, _ = probe(a.input)
    w, h = output_size(src_w, src_h, a.min_size)
    if (w, h) != (src_w, src_h):
        print(f"upscaling {src_w}x{src_h} -> {w}x{h} so captions stay readable")
    ass_path = base + ".ass"
    open(ass_path, "w", encoding="utf-8").write(make_ass(words, w, h, style))
    render(a.input, ass_path, a.fonts, a.output, size=(w, h) if (w, h) != (src_w, src_h) else None)
    print(f"done: {a.output}")


if __name__ == "__main__":
    main()
