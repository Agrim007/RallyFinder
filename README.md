# Rallix

Every rally, none of the waiting. A local, BetterPlay-style table tennis video tool.

Upload match/training footage → it detects every rally, removes dead time, and builds:
- `rallies.mp4` — all rallies back-to-back
- `highlights.mp4` — rallies followed by a long break (default > 45 s = game/set points) inside a From/To window; falls back to the N longest
- **Reels/Shorts** (9:16, 1080x1920) from the highlights, split into parts of at most N s (default 60); blurred-background fit keeps the whole table in frame (or centre-crop)
- **Rotate** sideways phone footage: preview a frame and turn it ⟲ ⟳ before processing (also on each video's page for reprocessing)
- **Stop** any queued or running video (✕ on its card, or Stop on its page); it stays as *Stopped* so you can reprocess or delete it. Closing the app stops running jobs too — nothing resumes on its own
- **Always up to date**: videos made by an older version are rebuilt automatically on startup; detection is cached, so rebuilds and reprocessing (rotation, formats, padding, filters) skip the slow analysis
- optional: split outputs by max duration (`rallies_part1.mp4`…), per-rally clips zip, your logo overlaid in a chosen corner, 4K kept or capped at 1080p
- a rally list + timeline that jumps into the original video, plus stats (play %, dead time removed, longest rally)

Everything runs on your machine. Uploads/outputs/SQLite live in `data/`.

## Get it
```bash
git clone https://github.com/Agrim007/RallyFinder.git
cd RallyFinder
```

## Run (Windows)
1. Install Python 3.10+ (python.org, tick "Add to PATH") and ffmpeg: `winget install Gyan.FFmpeg`
2. Double-click `run.bat` (first run creates `.venv` and installs deps), browser opens http://127.0.0.1:8000

CLI, no UI: `.venv\Scripts\python cli.py match.mp4`
Tests: `.venv\Scripts\python tests\test_pipeline.py`

## Stack
| Tool | Role | Dependencies | Cost |
|---|---|---|---|
| Python 3.10–3.13 | runtime | — | free |
| FFmpeg ≥ 5.1 (system binary) | decode, cut, encode (H.264/AAC), concat | — | free (LGPL/GPL) |
| FastAPI | REST API + static UI | Starlette, Pydantic | free (MIT) |
| Uvicorn | ASGI server | h11/httptools, websockets | free (BSD) |
| python-multipart | file uploads | — | free (Apache-2.0) |
| NumPy | signal processing | — | free (BSD) |
| SQLite (stdlib) | job/video metadata | — | free |
| Vanilla HTML/CSS/JS | UI, no build step | — | free |
| Bricolage Grotesque (bundled in `app/static/fonts`) | typeface, works offline | — | free (SIL OFL 1.1) |

No GPU, Node, Redis or Docker needed. Chosen for stability and few moving parts.

## How detection works (`app/detectors/hybrid.py`)
1. **Audio** (primary): high-passed 10 ms energy → onset novelty → adaptive threshold (block median + k·MAD) → ball-contact times.
2. **Chains**: contacts separated by ≤ `max_hit_gap` form a chain; ≥ `min_hits` contacts = rally.
3. **Motion validation**: candidates whose scene motion is far below the typical rally (`motion_min_ratio`) are dropped — rejects hits heard from neighbouring tables.
4. **No-audio fallback**: motion hysteresis with an Otsu active/idle split (lower accuracy, flagged in the UI).
5. Pad, merge close segments, drop short ones; cut frame-accurately; concat losslessly.

All thresholds are editable per video in the UI ("Tune detection & reprocess"). Upload settings are remembered in the browser ("Reset saved settings" clears them).

## Upload options (mirrors BetterPlay's form)
| Option | Setting key | Default |
|---|---|---|
| Seconds before serve / after rally end | `pad_before` / `pad_after` | 2.0 / 1.0 |
| Keep rallies longer / shorter than | `keep_longer_than` / `keep_shorter_than` | 0 (off) |
| # longest / # shortest rallies | `longest_n` / `shortest_n` | 0 (all; union if both set) |
| Highlights From / To | `highlight_from` / `highlight_to` | 00:00:00 / 59:59:59 |
| Pick rallies before breaks longer than | `highlight_break_gap` | 45 s |
| Seconds after last rally | `highlight_last_pad` | 0 |
| Maximal clip duration | `max_clip_duration` | 0 (one file) |
| Keep rallies in separate clips | `separate_clips` | off |
| Keep 4K resolution | `keep_4k` | off (max 1080p) |
| Long-form 16:9 / Reels-Shorts 9:16 | `make_longform` / `make_shorts` | on / on |
| Max seconds per short, vertical framing | `shorts_max`, `shorts_fit` | 60, blur |
| Rotate output (° clockwise) | `rotate` | 0 |
| User logo + position | upload field + `logo_position` | none / left-top |

Not cloned: BetterPlay's own watermark, accounts and minute purchases.

## Extending: plug in a trained model
Implement `RallyDetector.detect()` (see `app/detectors/base.py`), register it in `app/detectors/__init__.py`, and pass `detector=<name>` on upload. Candidate data: OpenTTGames (bounce/net events, side view).

## Known limits (v1)
- Broadcast feeds with replays/close-ups/ads are not specially handled (replays may be kept as rallies).
- Very noisy halls with many tables and a static camera far away can confuse audio; raise `hit_sensitivity` or `min_hits`.
- The "Original" tab plays whatever your browser supports (HEVC `.mov` from iPhones may not play in Chrome); generated outputs are always H.264.
- One video processes at a time, in upload order.
