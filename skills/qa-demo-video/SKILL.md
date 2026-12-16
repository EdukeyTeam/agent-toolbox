---
name: qa-demo-video
description: Use when a pull request needs a short demo or QA video of a web app's UI because screenshots cannot show the behaviour - state changes over time, loading and error transitions, animations, or the full flow of a complex feature. Plans the chapters, records with playwright-cli, cuts idle waits with ffmpeg and attaches the condensed MP4 to the pull request with gh. Not for changes that one or two screenshots already show.
---

# QA demo video

A short, condensed video of the finished feature, attached to its pull request. Record the accepted version, not one still being fixed. Show the happy paths and the error states, and say what the video does not show.

`<skill>` below means this skill's folder.

## Requirements

- `playwright-cli` with its video commands. Read the playwright-cli skill's `references/video-recording.md` for `video-start`, `video-chapter`, `video-stop`, cursor options and hero scripts; this skill does not repeat them.
- Python 3.8 or later and an ffmpeg with the `freezedetect` and `signalstats` filters and the `libx264` encoder. Playwright's bundled ffmpeg lacks them. The script uses `ffmpeg` from PATH (or `--ffmpeg <path>`). Without one, run it through uv with a pinned imageio-ffmpeg, which leaves the global Python untouched: `uv run --no-project --with imageio-ffmpeg==0.8.2 python <skill>/scripts/condense_video.py raw.webm demo.mp4`. The script stops with a clear message when no candidate has the filters.
- `gh` 2.99 or later for `--attach`. Check with `gh pr comment --help`.

## 1. Plan the chapters

Write the chapter list before recording. Cover each flow the change touches and drop the rest:

1. Empty state.
2. Validation errors: an empty submit, invalid values, and entered values kept after an error.
3. The happy path from input to result.
4. A secondary path, for example another request type.
5. Persistence: reload and get the same state back.
6. Reset: cancel once, then confirm.
7. A real upstream failure without mocks, for example a second server started with an invalid key or a stopped dependency: the error message and the retry.
8. Mobile width, 360 px.

Also write down what the video will not show: states the app never produced during recording, flows outside the change, anything mocked. It goes into the pull request comment.

## 2. Record

- Use a running build of the change and test data only. Count real paid calls (model, payment sandbox) before recording and keep them few.
- Fix the viewport (for example 1280x800) and pass the same `--size` to `video-start`. Record WebM (`video-start raw.webm`): Chromium's `.mp4` is AV1, which older ffmpeg builds cannot decode.
- Open each chapter with `video-chapter "<title>"` so it can be checked in frames later. Before each one, append `<seconds since video-start> <title>` to `chapters.txt` (for example from `date +%s.%N` in Bash).
- Driving one command at a time is fine; step 3 removes the pauses. For a polished walkthrough, use a hero script with `run-code` as video-recording.md describes.
- Keep raw recordings and work files outside the repository. Close the browser session when done.

## 3. Condense the waits

```bash
python3 <skill>/scripts/condense_video.py raw.webm demo.mp4 --chapters chapters.txt
```

ffmpeg `freezedetect` finds still stretches longer than `--min-dur` (1.5 s). Each keeps `--margin` (0.6 s) at normal speed at both ends; its middle is sped up at least `--speed` (12x) and stays on screen at most `--max-middle` (0.5 s, 0 drops it). Typing, progress and streaming stay at normal speed. The output is H.264 MP4 with faststart, at most `--width` (1280) wide with the aspect ratio kept, re-encoded at a higher CRF until it is under `--max-mb` (10). The script prints a work folder with the cut map, the log and extracted frames, and exits 1 if the file stays over the limit. Use `--dry-run` to tune thresholds without encoding. Run `--help` for every option.

Check the cut before attaching it:

- **Threshold.** The report gives the largest per-frame luma difference (signalstats YDIF) inside the condensed parts. Idle frames measure below 0.01, a blinking caret sits in between, real motion is above 1. The default `--noise -55` (dB, about 0.45 mean difference) separates idle from motion. On a motion warning, look up its times in the cut map, then lower `--noise` (for example -60) or raise `--min-dur`.
- **Chapters.** The script maps each chapter to its condensed time and extracts one frame per chapter (three evenly spaced frames without chapters). Open every frame and confirm it shows the right chapter card or screen.
- **Spot checks.** In the cut map's `segments`, confirm that two or three moments with typing or streaming fall in segments with speed 1.
- **Format.** The report prints codec, resolution, duration and size. Expect `h264`, the recording's aspect ratio, a duration well below the raw one and a size under the limit.

Keep the raw recording until the owner accepts the result.

## 4. Attach it to the pull request

Never commit the video. Upload it with gh, which appends unreferenced attachments to the end of the body:

```bash
gh pr comment <number> --body-file demo-comment.md --attach ./demo.mp4
```

When opening the pull request, `gh pr create --title "<title>" --body-file body.md --attach ./demo.mp4` does the same. GitHub accepts MP4, MOV and WebM up to 10 MB on free plans and 100 MB on paid plans. Videos take no alt text. Uploads need push access and work on GitHub.com and GitHub Enterprise Cloud only. Everyone who can see the pull request can see the video, so check the frames for tokens and personal data first.

The comment body holds one line on what the video proves, a table of chapters with their condensed times from the script's output, what the video does not show, and screenshots for key states with alt text (`--attach './errors.png#Validation errors under the fields'`).
