#!/usr/bin/env python3
"""Condense a UI screen recording into a short demo video for a pull request.

Still stretches are found with ffmpeg freezedetect. Each stretch longer than
--min-dur keeps --margin seconds at normal speed at both ends; the middle is
sped up by at least --speed and shown for at most --max-middle seconds (0 drops
it). Everything else stays at normal speed. The result is H.264 MP4 with
faststart, scaled to at most --width with its aspect ratio kept, and re-encoded
at a higher CRF if it exceeds --max-mb.

The script also writes a cut map (JSON), maps chapter times from the recording
to the condensed video, checks that no real motion was sped up (per-frame luma
difference, signalstats YDIF) and extracts frames for a visual check.

Standard library only. It needs an ffmpeg binary with the freezedetect and
signalstats filters and the libx264 encoder: --ffmpeg, then ffmpeg on PATH,
then the imageio-ffmpeg package's binary when that package is importable.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# Mean per-frame luma change (0-255 scale) treated as real motion. Idle frames
# measure below 0.01 and a blinking caret stays well below 1.
MOTION_YDIF = 1.0
REQUIRED_FILTERS = ("freezedetect", "signalstats")
REQUIRED_ENCODERS = ("libx264",)
# Longer filter graphs go through a file to stay under command-line limits.
INLINE_GRAPH_LIMIT = 20000
CRF_STEPS = (0, 4, 8)
# A chapter frame is the last frame in this many seconds up to its target time.
FRAME_WINDOW = 1.0
# Plan times closer than this count as equal.
EPSILON = 1e-3
NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
FFMPEG_HELP = """No usable ffmpeg found. It needs the freezedetect and signalstats filters and the libx264 encoder.
Playwright's bundled ffmpeg lacks them. Options:
  - install ffmpeg from your package manager or https://ffmpeg.org/download.html and pass --ffmpeg if it is not on PATH;
  - or run this script through uv with a pinned imageio-ffmpeg, without touching the global Python:
    uv run --no-project --with imageio-ffmpeg==0.8.2 python condense_video.py <input> <output>"""


@dataclass
class Segment:
    start: float
    end: float
    speed: float


def parse_freezes(log: str, duration: float) -> List[Tuple[float, float]]:
    """Pair freezedetect start/end lines; a stretch still open at the end closes at duration."""
    freezes: List[Tuple[float, float]] = []
    start: Optional[float] = None
    for match in re.finditer(r"freeze_(start|end): (" + NUM + ")", log):
        value = float(match.group(2))
        if match.group(1) == "start":
            start = value
        elif start is not None:
            freezes.append((start, value))
            start = None
    if start is not None and duration > start:
        freezes.append((start, duration))
    return freezes


def parse_ydif(log: str) -> List[Tuple[float, float]]:
    """Read (time, YDIF) pairs printed by the metadata filter."""
    samples: List[Tuple[float, float]] = []
    current: Optional[float] = None
    for line in log.splitlines():
        match = re.search(r"pts_time:(" + NUM + ")", line)
        if match:
            current = float(match.group(1))
            continue
        match = re.search(r"lavfi\.signalstats\.YDIF=(" + NUM + ")", line)
        if match and current is not None:
            samples.append((current, float(match.group(1))))
            current = None
    return samples


def video_duration(samples: Sequence[Tuple[float, float]]) -> Optional[float]:
    """End of the last decoded video frame: its time plus the usual frame interval.

    The container duration can be longer, for example when an audio track outlasts the video.
    """
    times = sorted(t for t, _ in samples)
    steps = sorted(b - a for a, b in zip(times, times[1:]) if b > a)
    if not steps:
        return None
    return times[-1] + steps[len(steps) // 2]


def _hms(hours: str, minutes: str, seconds: str) -> float:
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def parse_duration(log: str) -> Optional[float]:
    """Container duration, or the last progress time when the container has none."""
    match = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", log)
    if match:
        return _hms(*match.groups())
    times = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", log)
    return _hms(*times[-1]) if times else None


def parse_video_info(log: str) -> Optional[Tuple[str, int, int]]:
    """Codec, width and height of the first video stream in ffmpeg's input listing."""
    match = re.search(r"Stream #\S+.*?: Video: (\w+).*?, (\d{2,5})x(\d{2,5})", log)
    if not match:
        return None
    return match.group(1), int(match.group(2)), int(match.group(3))


def parse_time(text: str) -> float:
    """Seconds from '12.5', '01:02' or '1:02:03.5'."""
    parts = text.split(":")
    if len(parts) > 3 or not all(re.fullmatch(r"\d+(?:\.\d+)?", part) for part in parts):
        raise ValueError("not a time: %r" % text)
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + float(part)
    return seconds


def parse_chapters(text: str) -> List[Tuple[float, str]]:
    """Lines of '<time> <title>' in recording time; blank lines and '#' comments are skipped."""
    chapters: List[Tuple[float, str]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        time_text, _, title = line.partition(" ")
        try:
            chapters.append((parse_time(time_text), title.strip() or "chapter %d" % len(chapters)))
        except ValueError as exc:
            raise ValueError("chapters line %d: %s" % (number, exc)) from None
    return chapters


def build_segments(freezes: Iterable[Tuple[float, float]], duration: float, min_dur: float,
                   margin: float, speed: float, max_middle: float) -> List[Segment]:
    """Split the recording into normal-speed parts and sped-up middles of still stretches.

    A dropped middle (max_middle == 0) leaves a gap between segments.
    """
    segments: List[Segment] = []
    position = 0.0
    for start, end in sorted(freezes):
        if end - start <= min_dur:
            continue
        middle_start = max(start + margin, position)
        middle_end = min(end - margin, duration)
        if middle_end - middle_start <= EPSILON:
            continue
        segments.append(Segment(position, middle_start, 1.0))
        if max_middle > 0:
            factor = max(speed, (middle_end - middle_start) / max_middle)
            segments.append(Segment(middle_start, middle_end, factor))
        position = middle_end
    segments.append(Segment(position, duration, 1.0))
    return [segment for segment in segments if segment.end - segment.start > EPSILON]


def reaches_end(segment: Segment, duration: float) -> bool:
    """Whether the plan keeps the recording's tail in this segment."""
    return segment.end >= duration - EPSILON


def output_time(t: float, segments: Sequence[Segment]) -> float:
    """Map a recording time to the condensed video's time."""
    elapsed = 0.0
    for segment in segments:
        if t < segment.start:
            return elapsed
        if t <= segment.end:
            return elapsed + (t - segment.start) / segment.speed
        elapsed += (segment.end - segment.start) / segment.speed
    return elapsed


def expected_duration(segments: Sequence[Segment]) -> float:
    return sum((segment.end - segment.start) / segment.speed for segment in segments)


def condensed_parts(segments: Sequence[Segment], duration: float) -> List[Tuple[float, float, float]]:
    """(start, end, seconds shown) of every sped-up or dropped middle."""
    parts = [(s.start, s.end, (s.end - s.start) / s.speed) for s in segments if s.speed != 1]
    edges = [0.0] + [edge for s in segments for edge in (s.start, s.end)] + [duration]
    for gap_start, gap_end in zip(edges[::2], edges[1::2]):
        if gap_end - gap_start > EPSILON:
            parts.append((gap_start, gap_end, 0.0))
    return sorted(parts)


def cut_lines(segments: Sequence[Segment], duration: float) -> List[str]:
    """One line per sped-up or dropped part, in recording time, to check against the raw recording."""
    lines = []
    for number, (start, end, shown) in enumerate(condensed_parts(segments, duration), 1):
        result = "dropped" if shown == 0 else "shown for %.2f s" % shown
        lines.append("cut %d: source %.2f-%.2f s (%.2f s), %s at %.2f s in the output" % (
            number, start, end, end - start, result, output_time(start, segments)))
    return lines


def build_filtergraph(segments: Sequence[Segment], width: int, duration: float) -> str:
    """Trim, retime and join the segments, then scale to at most width with even sides."""
    count = len(segments)
    parts = ["[0:v]setpts=PTS-STARTPTS,split=%d%s" % (count, "".join("[s%d]" % i for i in range(count)))]
    for i, segment in enumerate(segments):
        # A part that keeps the tail runs to the last frame even if the duration is slightly short;
        # every other part, including a last part before a dropped tail, stops at its planned end.
        end = "" if reaches_end(segment, duration) else ":end=%.3f" % segment.end
        retime = "PTS-STARTPTS" if segment.speed == 1 else "(PTS-STARTPTS)/%.4f" % segment.speed
        parts.append("[s%d]trim=start=%.3f%s,setpts=%s[v%d]" % (i, segment.start, end, retime, i))
    scale = "scale=w=trunc(min(iw\\,%d)/2)*2:h=-2" % width
    joined = "".join("[v%d]" % i for i in range(count))
    parts.append("%sconcat=n=%d:v=1:a=0,%s,format=yuv420p[out]" % (joined, count, scale))
    return ";".join(parts)


def cut_check(samples: Sequence[Tuple[float, float]], segments: Sequence[Segment], duration: float) -> dict:
    """Frame differences inside the condensed parts versus the parts kept at normal speed."""
    normal = [(s.start, float("inf") if reaches_end(s, duration) else s.end) for s in segments if s.speed == 1]
    cut: List[float] = []
    kept: List[float] = []
    for t, ydif in samples:
        (kept if any(a <= t < b for a, b in normal) else cut).append(ydif)
    return {
        "motion_ydif": MOTION_YDIF,
        "frames_condensed": len(cut),
        "max_ydif_condensed": round(max(cut, default=0.0), 4),
        "condensed_frames_with_motion": sum(1 for y in cut if y >= MOTION_YDIF),
        "kept_frames_with_motion": sum(1 for y in kept if y >= MOTION_YDIF),
    }


def ffmpeg_problems(ffmpeg: str) -> List[str]:
    """What the binary lacks for this script; empty when it is usable."""
    listings = []
    for flag in ("-filters", "-encoders"):
        try:
            result = subprocess.run([ffmpeg, "-hide_banner", flag], stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            return ["cannot run it (%s)" % exc]
        listings.append(result.stdout.decode("utf-8", "replace"))
    filters, encoders = listings
    # Match the name column only: libx264rgb's description also contains "libx264".
    missing = [name for name in REQUIRED_FILTERS if not re.search(r"^\s*\S+\s+%s\s" % name, filters, re.M)]
    missing += [name for name in REQUIRED_ENCODERS if not re.search(r"^\s*\S+\s+%s\s" % name, encoders, re.M)]
    return ["missing " + ", ".join(missing)] if missing else []


def ffmpeg_candidates() -> List[Tuple[str, str]]:
    candidates = []
    found = shutil.which("ffmpeg")
    if found:
        candidates.append(("ffmpeg on PATH", found))
    try:
        import imageio_ffmpeg  # optional, see FFMPEG_HELP

        candidates.append(("imageio-ffmpeg", imageio_ffmpeg.get_ffmpeg_exe()))
    except Exception:  # not installed, or its binary is missing
        pass
    return candidates


def find_ffmpeg(explicit: Optional[str]) -> str:
    candidates = [("--ffmpeg", explicit)] if explicit else ffmpeg_candidates()
    tried = []
    for label, path in candidates:
        problems = ffmpeg_problems(path)
        if not problems:
            return path
        tried.append("  %s %s: %s" % (label, path, "; ".join(problems)))
    detail = "\nTried:\n" + "\n".join(tried) if tried else "\nNo ffmpeg on PATH and imageio-ffmpeg is not importable."
    raise SystemExit(FFMPEG_HELP + detail)


def run_ffmpeg(cmd: List[str], log_path: str, timeout: float) -> str:
    """Run ffmpeg, append the command and its stderr to the log, and stop with the error tail on failure."""
    with open(log_path, "a", encoding="utf-8") as log:
        log.write("$ " + subprocess.list2cmdline(cmd) + "\n")
    try:
        result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit("ffmpeg did not finish within %d s; see %s" % (timeout, log_path)) from None
    stderr = result.stderr.decode("utf-8", "replace")
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(stderr + "\n")
    if result.returncode != 0:
        tail = "\n".join(stderr.strip().splitlines()[-15:])
        raise SystemExit("ffmpeg failed with exit code %d; full log: %s\n%s" % (result.returncode, log_path, tail))
    return stderr


def probe(ffmpeg: str, path: str) -> str:
    """ffmpeg's input listing; it exits non-zero without an output file, which is expected here."""
    result = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-i", path], stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, timeout=120)
    return result.stderr.decode("utf-8", "replace")


def graph_args(ffmpeg: str, graph: str, workdir: str) -> List[str]:
    path = os.path.join(workdir, "filter.txt")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(graph)
    if len(graph) <= INLINE_GRAPH_LIMIT:
        return ["-filter_complex", graph]
    help_text = subprocess.run([ffmpeg, "-hide_banner", "-h", "full"], stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=60).stdout.decode("utf-8", "replace")
    # ffmpeg 7 replaced -filter_complex_script with the -/option file syntax.
    if "-/filter_complex" in help_text or "filter_complex_script" not in help_text:
        return ["-/filter_complex", path]
    return ["-filter_complex_script", path]


def same_file(a: str, b: str) -> bool:
    """Whether two paths name one file: equal after resolving links and '..', or the same existing file."""
    if os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b)):
        return True
    try:
        return os.path.samefile(a, b)  # hard links, case-insensitive file systems
    except OSError:  # one of them does not exist yet
        return False


def path_conflicts(reads: Dict[str, str], writes: Dict[str, str]) -> List[str]:
    """Each file this run would write that is also another file it reads or writes."""
    problems = []
    seen = list(reads.items())
    for role, path in writes.items():
        for other_role, other in seen:
            if same_file(path, other):
                problems.append("%s and %s are the same file: %s" % (other_role, role, path))
        seen.append((role, path))
    return problems


def extract_frame(ffmpeg: str, video: str, t: float, path: str, log_path: str, timeout: float) -> bool:
    """Write the last frame at or before t as a PNG; False when there is none.

    Seeking straight to t would return the first frame at or after t, which does not exist past the last frame.
    """
    if os.path.exists(path):
        os.remove(path)  # a frame left by an earlier run in the same work folder must not count
    t = round(max(t, 0.0), 3)
    start = round(max(t - FRAME_WINDOW, 0.0), 3)
    run_ffmpeg([ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-y", "-ss", "%.3f" % start, "-i", video,
                "-t", "%.3f" % (t - start + 0.001), "-update", "1", path], log_path, timeout)
    return os.path.isfile(path) and os.path.getsize(path) > 0


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "frame"


def fmt(seconds: float) -> str:
    minutes, rest = divmod(max(seconds, 0.0), 60)
    return "%d:%04.1f" % (minutes, rest)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Condense still stretches of a UI screen recording into a short H.264 MP4 for a pull request.")
    parser.add_argument("src", help="raw recording (WebM, MP4 or MOV)")
    parser.add_argument("dst", help="condensed .mp4 to write")
    parser.add_argument("--ffmpeg", help="ffmpeg binary with freezedetect, signalstats and libx264 "
                        "(default: ffmpeg on PATH, then imageio-ffmpeg)")
    parser.add_argument("--noise", type=float, default=-55, help="freezedetect noise floor in dB (default: %(default)s)")
    parser.add_argument("--min-dur", type=float, default=1.5, help="shortest still stretch to condense, seconds (default: %(default)s)")
    parser.add_argument("--margin", type=float, default=0.6, help="seconds kept at normal speed at both ends of a stretch (default: %(default)s)")
    parser.add_argument("--speed", type=float, default=12, help="minimum speed-up of a stretch's middle (default: %(default)s)")
    parser.add_argument("--max-middle", type=float, default=0.5,
                        help="most seconds a sped-up middle stays on screen; 0 drops middles (default: %(default)s)")
    parser.add_argument("--width", type=int, default=1280, help="maximum output width; aspect ratio kept, never upscaled (default: %(default)s)")
    parser.add_argument("--crf", type=int, default=23, help="x264 quality; raised by 4 and 8 if the file is too large (default: %(default)s)")
    parser.add_argument("--max-mb", type=float, default=10, help="size limit in MB (GitHub: 10 on free plans, 100 on paid) (default: %(default)s)")
    parser.add_argument("--chapters", help="text file of '<time> <title>' lines in recording time")
    parser.add_argument("--frame-offset", type=float, default=0.5, help="seconds after each chapter start to extract its frame (default: %(default)s)")
    parser.add_argument("--workdir", help="folder for the log, filter graph, cut map and frames (default: a new temp folder)")
    parser.add_argument("--map", help="cut map JSON path (default: cutmap.json in the work folder)")
    parser.add_argument("--timeout", type=float, default=1800, help="seconds allowed per ffmpeg run (default: %(default)s)")
    parser.add_argument("--dry-run", action="store_true", help="detect and report the plan without encoding")
    args = parser.parse_args(argv)
    if args.margin < 0 or args.min_dur <= 0 or args.speed < 1 or args.max_middle < 0:
        parser.error("--margin and --max-middle must be >= 0, --min-dur > 0 and --speed >= 1")
    if args.width < 2 or args.max_mb <= 0 or not 0 <= args.crf <= 51:
        parser.error("--width must be >= 2, --max-mb > 0 and --crf between 0 and 51")
    return args


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if not os.path.isfile(args.src):
        raise SystemExit("input not found: %s" % args.src)
    if not args.dry_run and not args.dst.lower().endswith(".mp4"):
        raise SystemExit("output must be an .mp4 file: %s" % args.dst)
    chapters = []
    if args.chapters:
        with open(args.chapters, encoding="utf-8") as handle:
            try:
                chapters = parse_chapters(handle.read())
            except ValueError as exc:
                raise SystemExit(str(exc)) from None
    ffmpeg = find_ffmpeg(args.ffmpeg)
    workdir = args.workdir or tempfile.mkdtemp(prefix="qa-demo-video-")
    log_path = os.path.join(workdir, "condense.log")
    map_path = args.map or os.path.join(workdir, "cutmap.json")
    reads = {"input": args.src}
    if args.chapters:
        reads["chapters"] = args.chapters
    writes = {"output": args.dst, "log": log_path, "cut map": map_path}
    if not args.dry_run:
        writes["filter graph"] = os.path.join(workdir, "filter.txt")
    conflicts = path_conflicts(reads, writes)
    if conflicts:
        raise SystemExit("Nothing was written. Choose different paths:\n  " + "\n  ".join(conflicts))
    os.makedirs(workdir, exist_ok=True)
    open(log_path, "w", encoding="utf-8").close()

    detect = "setpts=PTS-STARTPTS,freezedetect=n=%gdB:d=%g,signalstats,metadata=mode=print:key=lavfi.signalstats.YDIF" % (
        args.noise, args.min_dur)
    log = run_ffmpeg([ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-i", args.src, "-map", "0:v:0",
                      "-vf", detect, "-f", "null", "-"], log_path, args.timeout)
    samples = parse_ydif(log)
    # Plan on the video stream that was analysed; the container may run longer, for example with audio.
    container_duration = parse_duration(log)
    duration = video_duration(samples) or container_duration
    if not duration:
        raise SystemExit("could not read the recording's duration; see %s" % log_path)
    source_info = parse_video_info(log)
    freezes = parse_freezes(log, duration)
    segments = build_segments(freezes, duration, args.min_dur, args.margin, args.speed, args.max_middle)
    check = cut_check(samples, segments, duration)
    report = {
        "source": os.path.abspath(args.src), "output": os.path.abspath(args.dst), "ffmpeg": ffmpeg,
        "settings": {key: getattr(args, key) for key in ("noise", "min_dur", "margin", "speed", "max_middle", "width")},
        "source_duration": round(duration, 3), "source_video": source_info,
        "expected_duration": round(expected_duration(segments), 3),
        "freezes": [[round(a, 3), round(b, 3)] for a, b in freezes],
        "segments": [dict(asdict(s), out_start=round(output_time(s.start, segments), 3)) for s in segments],
        "condensed": [[round(a, 3), round(b, 3), round(shown, 3)] for a, b, shown in condensed_parts(segments, duration)],
        "frame_check": check,
        "chapters": [{"title": title, "source_time": t, "output_time": round(output_time(t, segments), 3)}
                     for t, title in chapters],
    }
    print("ffmpeg: %s" % ffmpeg)
    print("input: %s, %.1f s%s" % (args.src, duration, ", %s %dx%d" % source_info if source_info else ""))
    if container_duration and container_duration - duration > 0.5:
        print("note: the file runs %.1f s, but its video ends at %.1f s; only the video is used" % (
            container_duration, duration))
    print("still stretches: %d found, %d condensed" % (len(freezes), len(report["condensed"])))
    for line in cut_lines(segments, duration):
        print(line)
    print("expected output: %.1f s" % report["expected_duration"])

    status = 0
    if not args.dry_run:
        graph = graph_args(ffmpeg, build_filtergraph(segments, args.width, duration), workdir)
        limit = args.max_mb * 1_000_000
        attempts = []
        for step in CRF_STEPS:
            crf = min(args.crf + step, 51)
            run_ffmpeg([ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-y", "-i", args.src] + graph +
                       ["-map", "[out]", "-an", "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", args.dst], log_path, args.timeout)
            size = os.path.getsize(args.dst)
            attempts.append({"crf": crf, "bytes": size})
            if size <= limit:
                break
        output_log = probe(ffmpeg, args.dst)
        output_info = parse_video_info(output_log)
        report.update(attempts=attempts, output_duration=parse_duration(output_log), output_video=output_info,
                      output_bytes=attempts[-1]["bytes"])
        print("output: %s, %s s, %.2f MB, crf %d%s" % (
            args.dst, report["output_duration"], attempts[-1]["bytes"] / 1_000_000, attempts[-1]["crf"],
            ", %s %dx%d" % output_info if output_info else ""))
        if source_info and output_info:
            source_ratio = source_info[1] / source_info[2]
            output_ratio = output_info[1] / output_info[2]
            report["aspect_kept"] = abs(source_ratio - output_ratio) / source_ratio < 0.01
            if not report["aspect_kept"]:
                print("WARNING: aspect ratio changed from %.3f to %.3f" % (source_ratio, output_ratio))
        if attempts[-1]["bytes"] > limit:
            print("FAILED: %.2f MB is over the %g MB limit even at crf %d. Lower --width, use --max-middle 0, "
                  "or record a shorter flow." % (attempts[-1]["bytes"] / 1_000_000, args.max_mb, attempts[-1]["crf"]))
            status = 1

        frames_dir = os.path.join(workdir, "frames")
        os.makedirs(frames_dir, exist_ok=True)
        out_duration = report["output_duration"] or report["expected_duration"]
        if report["chapters"]:
            targets = [(c["output_time"] + args.frame_offset, c["title"]) for c in report["chapters"]]
        else:
            targets = [(out_duration * share, "at-%d-percent" % (share * 100)) for share in (0.25, 0.5, 0.75)]
        frames, missing = [], []
        for index, (t, title) in enumerate(targets, 1):
            t = min(max(t, 0.0), out_duration)
            frame = os.path.join(frames_dir, "%02d-%s.png" % (index, slug(title)))
            if extract_frame(ffmpeg, args.dst, t, frame, log_path, args.timeout):
                frames.append(frame)
                if index <= len(report["chapters"]):
                    report["chapters"][index - 1]["frame"] = frame
            else:
                missing.append({"title": title, "output_time": round(t, 3)})
        report.update(frames=frames, missing_frames=missing)

    for chapter in report["chapters"]:
        print("chapter %s -> %s  %s" % (fmt(chapter["source_time"]), fmt(chapter["output_time"]), chapter["title"]))
    for item in report.get("missing_frames", []):
        print("WARNING: no frame at or before %s in the output for %s; check that moment by hand" % (
            fmt(item["output_time"]), item["title"]))
    print("frame check: max luma difference in condensed parts %.3f (motion >= %.1f), %d condensed frames with motion" % (
        check["max_ydif_condensed"], MOTION_YDIF, check["condensed_frames_with_motion"]))
    if not samples:
        print("WARNING: no frame differences were read, so the threshold is unchecked; see %s" % log_path)
    if check["condensed_frames_with_motion"]:
        print("WARNING: real motion was sped up. Inspect those times in the cut map, then lower --noise "
              "(for example -60) or raise --min-dur.")
    with open(map_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=1)
    print("cut map: %s" % map_path)
    if report.get("frames"):
        print("frames to inspect: %s" % os.path.dirname(report["frames"][0]))
    print("log: %s" % log_path)
    return status


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # chapter titles on a non-UTF-8 console
    sys.exit(main())
