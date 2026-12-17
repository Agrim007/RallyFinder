# Rallix

**Every rally, none of the waiting.** Rallix turns long table tennis recordings into short, watchable videos and helps you get better. It runs entirely on your own computer: no account, no upload, no subscription.

Drop in a match or training video and Rallix:

- **finds every rally** and cuts out the dead time (picking up balls, towel breaks) → `rallies.mp4`;
- **picks highlights** (the rallies before long breaks: game and set points);
- makes **YouTube long-form (16:9)** and **Reels/Shorts (9:16)** versions;
- turns sideways phone footage upright;
- in **Playbook**: lets you tag who won each point, keeps the score, gives **coaching for both players**, draws a **ball tracer** and a **bounce map**, and cuts reels with names and score on screen.

## Quick start

You need three free tools: **Git**, **Python 3.10+** and **FFmpeg**. Install them once, then clone and run.

### Windows

Open **PowerShell** or **Command Prompt** and run:

```bat
winget install Git.Git
winget install Python.Python.3.12
winget install Gyan.FFmpeg
```

Close that window and open a **new** one (so it sees the new tools), then:

```bat
git clone https://github.com/Agrim007/RallyFinder.git
cd RallyFinder
run.bat
```

You can also double-click `run.bat` in the folder. In Git Bash, use `cmd //c run.bat`.

### macOS

```bash
brew install git python ffmpeg        # needs Homebrew: https://brew.sh
git clone https://github.com/Agrim007/RallyFinder.git
cd RallyFinder
bash run.sh
```

### Linux (Ubuntu/Debian)

```bash
sudo apt install git python3 python3-venv ffmpeg
git clone https://github.com/Agrim007/RallyFinder.git
cd RallyFinder
bash run.sh
```

The first start takes a minute or two: it creates a private Python environment (`.venv`) and installs what Rallix needs. Then open **http://127.0.0.1:8000** in your browser (Windows opens it for you). Leave the terminal open while you use Rallix; press **Ctrl+C** in it to stop.

> No Git? On the GitHub page click **Code → Download ZIP**, unzip it, and run `run.bat` / `bash run.sh` inside the folder. You'll still need Python and FFmpeg.

## Your first video

1. Click **Let's start** (or **New video**) and choose a video file.
2. If it was filmed sideways, turn it upright in the preview.
3. Leave the default settings and press **Process**. A 15-minute 1080p video usually takes a few minutes.
4. Open it from **My videos**: watch `rallies.mp4`, the highlights and the Shorts, and download what you want.
5. Optional: **Open Playbook** to tag points, get coaching, track the ball and make reels.

Your videos and results stay in the `data/` folder on your computer. Nothing is uploaded anywhere.

## Updating

```bash
cd RallyFinder
git pull
```

Then start it again (`run.bat` / `bash run.sh`). New requirements install automatically, and videos you processed before are upgraded to the new version on their own.

## Troubleshooting

| Problem | Fix |
|---|---|
| `ffmpeg not found` | Install it (see Quick start), then open a **new** terminal. On Windows, check with `ffmpeg -version`. |
| `python` / `py` not found | Reinstall Python and tick **Add python.exe to PATH**, or use `winget install Python.Python.3.12`. Open a new terminal. |
| Installing requirements fails | Use Python 3.12 (the most widely supported). Delete the `.venv` folder and run again. |
| Port 8000 already in use | Another Rallix is still running: close its terminal, or press Ctrl+C in it. |
| The original video won't play in the browser | Some iPhone files are HEVC, which Chrome can't play. Processing still works and all outputs are standard H.264. |
| Processing is slow | It uses the CPU only. Long 4K videos take a while; keep **Keep 4K** off for speed. |
| Rallies are cut too early or too late | Open the video → **Tune detection & reprocess** and raise the seconds before serve or after the rally. |

## Folder layout

```
app/            server (FastAPI), rally detection, Playbook, ball tracking
app/static/     the web interface (plain HTML/CSS/JS, no build step)
tests/          automated tests: python tests/test_pipeline.py, test_playbook.py, test_tracking.py
cli.py          process a video without the UI: python cli.py match.mp4
run.bat/run.sh  start Rallix
data/           your videos and results (created on first run, never committed)
```

## Stack
| Tool | Role | Dependencies | Cost |
|---|---|---|---|
| Python 3.10 or newer (tested on 3.12–3.14) | runtime | — | free |
| FFmpeg ≥ 5.1 (system binary) | decode, cut, encode (H.264/AAC), concat | — | free (LGPL/GPL) |
| FastAPI | REST API + static UI | Starlette, Pydantic | free (MIT) |
| Uvicorn | ASGI server | h11/httptools, websockets | free (BSD) |
| python-multipart | file uploads | — | free (Apache-2.0) |
| NumPy | signal processing | — | free (BSD) |
| SQLite (stdlib) | job/video metadata | — | free |
| Vanilla HTML/CSS/JS | UI, no build step | — | free |
| OpenCV (`opencv-python-headless`) | ball tracking, drawing the tracer and bounce map onto video | numpy | free (Apache 2.0) |
| Bricolage Grotesque (bundled in `app/static/fonts`, plus a static TTF in `app/assets` for the score bug) | typeface, works offline | — | free (SIL OFL 1.1) |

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

## Playbook: analysis, coaching and reels
Open any finished video's **Playbook** (button on the video page, or *Playbook* in the top bar). Your rally cut is untouched; Playbook keeps its own data in `data/outputs/<id>/playbook.json` and `playbook/`.

- **Name both players**, choose *A match* or *Practice*, and who served first.
- **Tag each point** while it plays: who won (`A`/`B`), and optionally how it ended. The tags are a grid of phase (serve, return, 3rd ball, rally) × winner/error (`1`–`4`, `Q`–`R`). Also `S` to star, `X` for not a point, `J`/`K` for previous/next, `P` to replay. It jumps to the next point by itself.
- **Score and serve are replayed by the rules**: games to 11, win by 2, serve changes every 2 points and every point from 10-10. Tags that don't fit the serve order are flagged.
- **Coach's corner**, per player: *Keep doing*, *Work on* (with a drill), and *How the opponent can beat them*. Plus a *Match read* from rally timings alone, *Where points were won*, *Who won by rally length*, and *Momentum*.
- **What to take from it**: a one-line lesson for every point in the list.
- **Make a reel** from any set of points (each player's points, winners, errors to fix, longest rallies, pressure points, starred) as 16:9 long-form and/or 9:16 Shorts, with an optional score bug in the Rallix colours. Name each reel as you like.
- Tags are matched to rallies by time, so they survive reprocessing with different padding or settings.

### Ball tracking: tracer and bounce map
- In Playbook, **Ball tracking → Mark table corners**: click the 2 corners at player A's end, then the 2 at player B's end (drag to fine-tune). Then **Track the ball**. It reads every frame of every point on your CPU, so it takes a few minutes.
- The Playbook player shows the video upright, with live:
  - a **ball tracer** (a glowing trail behind the ball, in a colour and length you choose);
  - **bounce marks** on the table;
  - a **mini bounce map** for the current point.
- **Where the ball landed**: one map per player with all their shots turned to land on the far half, zone percentages (short / mid / deep, wide / middle), and filters for all shots, serves or rally shots.
- Coaching gains placement advice (aim for the corners, play deeper, mix serve length) when enough bounces are tracked.
- **Reels** can have the tracer, bounce marks and/or the bounce map drawn in, alongside names and score.
- **Find the table for me** suggests the corners; corners you click are snapped onto the table edges (Undo snap if you prefer yours). A corner hidden behind the net has to be placed by hand.
- **Fix bounces** (under the video): click a marker to remove a wrong bounce, or click the ball on the frame where it touches the table to add one. Your fixes are applied everywhere: maps, coaching and reels. They also measure accuracy, shown as "x% of tracked bounces were right, y% of real bounces found".
- Existing videos are re-tracked automatically on start-up whenever the tracker improves.
- How it works (`app/tracking.py`): classic computer vision, no GPU.
  - **Finding the ball:** small, bright, moving blobs near the table, plus a fainter pass that can only extend a path already found. Frames where the camera knocked are skipped.
  - **Following it:** keeps the paths that fly like a ball.
  - **Bounces:** each flight between two hits is fitted as two connected arcs under the same gravity, so a bounce is found even inside a short gap. The same fit fills small gaps in the tracer.
  - **Sound:** it is lined up with the picture automatically (phones often record it ~0.1 to 0.2 s late), which times hits and bounces the camera missed.
  - **Limits:** one phone camera, so positions are approximate. Recording at 120 fps, from higher up and more to the side, helps the most.

The coaching is rule-based and written for Rallix from principles shared on the Table Tennis Daily forum, Larry Hodges' tips and Rowden Fullen's articles (links are on the Playbook page). Rallix can't yet tell the players apart on its own, so the per-player advice comes from your tags.

## Extending: plug in a trained model
Implement `RallyDetector.detect()` (see `app/detectors/base.py`), register it in `app/detectors/__init__.py`, and pass `detector=<name>` on upload. Candidate data: OpenTTGames (bounce/net events, side view).

## Known limits (v1)
- Broadcast feeds with replays/close-ups/ads are not specially handled (replays may be kept as rallies).
- Very noisy halls with many tables and a static camera far away can confuse audio; raise `hit_sensitivity` or `min_hits`.
- The "Original" tab plays whatever your browser supports (HEVC `.mov` from iPhones may not play in Chrome); generated outputs are always H.264.
- One video processes at a time, in upload order. Playbook reels share the same queue.
- The Playbook score bug needs an ffmpeg build with `drawtext` (libfreetype), which the usual Windows builds include; without it, reels are made without the score.
