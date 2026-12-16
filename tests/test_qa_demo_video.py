"""Tests for skills/qa-demo-video/scripts/condense_video.py.

Pure logic runs everywhere. The end-to-end cases need an ffmpeg with freezedetect,
signalstats and libx264 and are skipped when none is found.
"""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "qa-demo-video" / "scripts" / "condense_video.py"
spec = importlib.util.spec_from_file_location("condense_video", SCRIPT)
cv = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = cv  # dataclasses look the module up
spec.loader.exec_module(cv)

FREEZE_LOG = """
[freezedetect @ 0x1] lavfi.freezedetect.freeze_start: 2.28
[freezedetect @ 0x1] lavfi.freezedetect.freeze_duration: 4.96
[freezedetect @ 0x1] lavfi.freezedetect.freeze_end: 7.24
[freezedetect @ 0x1] lavfi.freezedetect.freeze_start: 19.8
[freezedetect @ 0x1] lavfi.freezedetect.freeze_end: 24.32
[freezedetect @ 0x1] lavfi.freezedetect.freeze_start: 26.56
"""


class ParsingTests(unittest.TestCase):
    def test_freezes_pair_and_close_an_open_stretch_at_the_end(self):
        self.assertEqual(cv.parse_freezes(FREEZE_LOG, 31.48), [(2.28, 7.24), (19.8, 24.32), (26.56, 31.48)])

    def test_ydif_pairs_frame_time_with_value_including_exponents(self):
        log = ("[Parsed_metadata_3 @ 0x2] frame:0    pts:0       pts_time:0\n"
               "[Parsed_metadata_3 @ 0x2] lavfi.signalstats.YDIF=0\n"
               "[Parsed_metadata_3 @ 0x2] frame:1    pts:40      pts_time:0.04\n"
               "[Parsed_metadata_3 @ 0x2] lavfi.signalstats.YDIF=8.10547e-05\n")
        self.assertEqual(cv.parse_ydif(log), [(0.0, 0.0), (0.04, 8.10547e-05)])

    def test_duration_prefers_container_then_falls_back_to_progress_time(self):
        self.assertAlmostEqual(cv.parse_duration("  Duration: 00:01:31.48, start: 0.000000"), 91.48)
        self.assertAlmostEqual(cv.parse_duration("Duration: N/A\nframe= 787 time=00:00:31.44 bitrate"), 31.44)
        self.assertIsNone(cv.parse_duration("nothing here"))

    def test_video_duration_is_the_end_of_the_last_frame(self):
        samples = [(i * 0.04, 0.0) for i in range(225)]  # 25 fps, last frame at 8.96 s
        self.assertAlmostEqual(cv.video_duration(samples), 9.0)
        self.assertIsNone(cv.video_duration([(0.0, 0.0)]))

    def test_video_info(self):
        line = "  Stream #0:0(eng): Video: vp9 (Profile 0), yuv420p(tv, progressive), 1280x800, SAR 1:1 DAR 8:5, 25 fps"
        self.assertEqual(cv.parse_video_info(line), ("vp9", 1280, 800))

    def test_chapters_accept_seconds_and_clock_times(self):
        text = "# recording time, title\n0.02 Empty form\n\n01:02.5 Errors\n1:00:03 Late\n"
        self.assertEqual(cv.parse_chapters(text), [(0.02, "Empty form"), (62.5, "Errors"), (3603.0, "Late")])
        with self.assertRaisesRegex(ValueError, "line 1"):
            cv.parse_chapters("soon Title")


class CutMapTests(unittest.TestCase):
    def test_middle_is_sped_up_with_normal_speed_edges(self):
        segments = cv.build_segments([(2.0, 7.0)], 9.0, 1.5, 0.6, 12, 0.5)
        self.assertEqual([(s.start, s.end) for s in segments], [(0.0, 2.6), (2.6, 6.4), (6.4, 9.0)])
        self.assertEqual([s.speed for s in segments], [1.0, 12, 1.0])
        self.assertAlmostEqual(cv.expected_duration(segments), 2.6 + 3.8 / 12 + 2.6)

    def test_long_middle_is_capped_on_screen(self):
        segments = cv.build_segments([(0.0, 61.2)], 70.0, 1.5, 0.6, 12, 0.5)
        middle = segments[1]
        self.assertAlmostEqual((middle.end - middle.start) / middle.speed, 0.5)

    def test_zero_max_middle_drops_the_middle_and_time_maps_across_the_gap(self):
        segments = cv.build_segments([(2.0, 7.0)], 9.0, 1.5, 0.6, 12, 0)
        self.assertEqual([(s.start, s.end) for s in segments], [(0.0, 2.6), (6.4, 9.0)])
        self.assertEqual(cv.condensed_parts(segments, 9.0), [(2.6, 6.4, 0.0)])
        self.assertAlmostEqual(cv.output_time(4.0, segments), 2.6)
        self.assertAlmostEqual(cv.output_time(8.0, segments), 2.6 + 1.6)

    def test_short_and_adjacent_stretches(self):
        segments = cv.build_segments([(1.0, 2.0), (3.0, 6.0), (6.0, 9.0)], 10.0, 1.5, 0.6, 12, 0.5)
        normal = [(round(s.start, 3), round(s.end, 3)) for s in segments if s.speed == 1]
        self.assertEqual(normal, [(0.0, 3.6), (5.4, 6.6), (8.4, 10.0)])
        self.assertEqual(len(cv.condensed_parts(segments, 10.0)), 2)

    def test_no_stretches_keeps_one_normal_segment(self):
        segments = cv.build_segments([], 12.0, 1.5, 0.6, 12, 0.5)
        self.assertEqual([(s.start, s.end, s.speed) for s in segments], [(0.0, 12.0, 1.0)])
        self.assertEqual(cv.condensed_parts(segments, 12.0), [])

    def test_chapter_inside_a_sped_up_middle(self):
        segments = cv.build_segments([(2.0, 7.0)], 9.0, 1.5, 0.6, 12, 0.5)
        self.assertAlmostEqual(cv.output_time(1.0, segments), 1.0)
        self.assertAlmostEqual(cv.output_time(3.8, segments), 2.6 + 1.2 / 12)
        self.assertAlmostEqual(cv.output_time(8.0, segments), 2.6 + 3.8 / 12 + 1.6)

    def test_cut_check_flags_motion_only_inside_condensed_parts(self):
        segments = cv.build_segments([(2.0, 7.0)], 9.0, 1.5, 0.6, 12, 0.5)
        samples = [(1.0, 5.0), (3.0, 0.2), (4.0, 2.5), (8.0, 0.0), (9.02, 3.0)]
        check = cv.cut_check(samples, segments, 9.0)
        self.assertEqual(check["frames_condensed"], 2)
        self.assertEqual(check["max_ydif_condensed"], 2.5)
        self.assertEqual(check["condensed_frames_with_motion"], 1)
        # A frame after the reported duration still belongs to the last normal segment.
        self.assertEqual(check["kept_frames_with_motion"], 2)


    def test_cut_check_counts_a_dropped_tail_as_condensed(self):
        segments = cv.build_segments([(2.0, 7.0)], 7.0, 1.5, 0, 12, 0)
        self.assertEqual([(s.start, s.end) for s in segments], [(0.0, 2.0)])
        check = cv.cut_check([(1.0, 5.0), (5.0, 3.0)], segments, 7.0)
        self.assertEqual(check["condensed_frames_with_motion"], 1)
        self.assertEqual(check["kept_frames_with_motion"], 1)

    def test_cut_lines_give_each_cut_in_source_time(self):
        segments = cv.build_segments([(2.0, 7.0)], 9.0, 1.5, 0.6, 12, 0.5)
        self.assertEqual(cv.cut_lines(segments, 9.0),
                         ["cut 1: source 2.60-6.40 s (3.80 s), shown for 0.32 s at 2.60 s in the output"])
        dropped = cv.build_segments([(2.0, 7.0)], 7.0, 1.5, 0, 12, 0)
        self.assertEqual(cv.cut_lines(dropped, 7.0),
                         ["cut 1: source 2.00-7.00 s (5.00 s), dropped at 2.00 s in the output"])


class FilterGraphTests(unittest.TestCase):
    def test_graph_keeps_aspect_ratio_and_runs_the_last_part_to_the_end(self):
        segments = cv.build_segments([(2.0, 7.0)], 9.0, 1.5, 0.6, 12, 0.5)
        graph = cv.build_filtergraph(segments, 800, 9.0)
        self.assertIn("split=3[s0][s1][s2]", graph)
        self.assertIn("[s1]trim=start=2.600:end=6.400,setpts=(PTS-STARTPTS)/12.0000[v1]", graph)
        self.assertIn("[s2]trim=start=6.400,setpts=PTS-STARTPTS[v2]", graph)
        self.assertIn("scale=w=trunc(min(iw\\,800)/2)*2:h=-2", graph)
        self.assertNotIn("scale=800:450", graph)

    def test_graph_trims_the_last_part_when_the_tail_is_dropped(self):
        segments = cv.build_segments([(2.0, 7.0)], 7.0, 1.5, 0, 12, 0)
        graph = cv.build_filtergraph(segments, 800, 7.0)
        self.assertIn("[s0]trim=start=0.000:end=2.000,setpts=PTS-STARTPTS[v0]", graph)


class ArgumentAndFfmpegTests(unittest.TestCase):
    def test_work_folder_is_not_hard_coded(self):
        self.assertIsNone(cv.parse_args(["in.webm", "out.mp4"]).workdir)
        self.assertNotIn("/home/", SCRIPT.read_text(encoding="utf-8"))

    def test_invalid_settings_are_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cv.parse_args(["in.webm", "out.mp4", "--speed", "0.5"])

    @staticmethod
    def fake_run(filters, encoders):
        def run(cmd, **_kwargs):
            listing = filters if "-filters" in cmd else encoders
            return subprocess.CompletedProcess(cmd, 0, stdout=listing.encode())
        return run

    def test_ffmpeg_without_required_filters_or_encoder_is_rejected(self):
        run = self.fake_run(" ... scale V->V\n ... trim V->V\n", " V....D libx264rgb   libx264 H.264 RGB (codec h264)\n")
        with mock.patch.object(cv.subprocess, "run", run):
            self.assertEqual(cv.ffmpeg_problems("ffmpeg"), ["missing freezedetect, signalstats, libx264"])

    def test_complete_ffmpeg_is_accepted(self):
        run = self.fake_run(" ... freezedetect V->V\n .S. signalstats V->V\n", " V....D libx264 H.264\n")
        with mock.patch.object(cv.subprocess, "run", run):
            self.assertEqual(cv.ffmpeg_problems("ffmpeg"), [])
            self.assertEqual(cv.find_ffmpeg("/opt/ffmpeg"), "/opt/ffmpeg")

    def test_no_usable_ffmpeg_explains_how_to_get_one(self):
        with mock.patch.object(cv, "ffmpeg_candidates", return_value=[]):
            with self.assertRaises(SystemExit) as raised:
                cv.find_ffmpeg(None)
        self.assertIn("imageio-ffmpeg==", str(raised.exception))
        self.assertIn("uv run --no-project", str(raised.exception))


class PathCollisionTests(unittest.TestCase):
    """The cut map, log and output must never overwrite another file the run reads or writes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        self.workdir = os.path.join(self.dir, "work")
        os.makedirs(self.workdir)
        self.files = {}
        for name, body in (("raw.webm", b"raw video"), ("demo.mp4", b"old demo"), ("chapters.txt", b"0 Start\n"),
                           (os.path.join("work", "condense.log"), b"old log")):
            path = os.path.join(self.dir, name)
            Path(path).write_bytes(body)
            self.files[path] = body

    def run_main(self, *args):
        ffmpeg_ran = AssertionError("ffmpeg ran before the path check")
        with mock.patch.object(cv, "find_ffmpeg", return_value="ffmpeg"), \
                mock.patch.object(cv, "run_ffmpeg", side_effect=ffmpeg_ran), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
            cv.main(list(args))
        for path, body in self.files.items():
            self.assertEqual(Path(path).read_bytes(), body, "%s was changed" % path)
        return str(raised.exception)

    def base(self, src="raw.webm", dst="demo.mp4"):
        return [os.path.join(self.dir, src), os.path.join(self.dir, dst), "--workdir", self.workdir,
                "--chapters", os.path.join(self.dir, "chapters.txt")]

    def test_cut_map_may_not_overwrite_input_output_chapters_or_log(self):
        for target in ("raw.webm", "demo.mp4", "chapters.txt", os.path.join("work", "condense.log")):
            with self.subTest(target=target):
                message = self.run_main(*self.base(), "--map", os.path.join(self.dir, target))
                self.assertIn("same file", message)

    def test_aliases_of_the_same_file_are_caught(self):
        aliases = [os.path.join(self.dir, "work", "..", "raw.webm")]
        hard = os.path.join(self.dir, "hard.webm")
        os.link(os.path.join(self.dir, "raw.webm"), hard)
        aliases.append(hard)
        soft = os.path.join(self.dir, "soft.webm")
        try:
            os.symlink(os.path.join(self.dir, "raw.webm"), soft)
            aliases.append(soft)
        except OSError:  # symlinks need extra rights on Windows
            pass
        for alias in aliases:
            with self.subTest(alias=alias):
                self.assertIn("same file", self.run_main(*self.base(), "--map", alias))

    def test_output_may_not_overwrite_the_input(self):
        Path(os.path.join(self.dir, "raw.mp4")).write_bytes(b"raw video")
        self.files[os.path.join(self.dir, "raw.mp4")] = b"raw video"
        self.assertIn("same file", self.run_main(*self.base(src="raw.mp4", dst="raw.mp4")))

    def test_distinct_paths_pass(self):
        self.assertEqual(cv.path_conflicts({"input": "a.webm"}, {"output": "b.mp4", "cut map": "c.json"}), [])


class FrameExtractionTests(unittest.TestCase):
    def test_missing_frame_is_reported_and_a_stale_one_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            frame = os.path.join(tmp, "01-start.png")
            Path(frame).write_bytes(b"stale frame from an earlier run")
            with mock.patch.object(cv, "run_ffmpeg", return_value=""):
                self.assertFalse(cv.extract_frame("ffmpeg", "demo.mp4", 4.0, frame, os.path.join(tmp, "log"), 60))
            self.assertFalse(os.path.exists(frame))


def usable_ffmpeg():
    for _label, path in cv.ffmpeg_candidates():
        if not cv.ffmpeg_problems(path):
            return path
    return None


FFMPEG = usable_ffmpeg()


@unittest.skipUnless(FFMPEG, "needs ffmpeg with freezedetect, signalstats and libx264")
class EndToEndTests(unittest.TestCase):
    """Synthetic 16:10 clips built with lavfi sources."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        # 9 s: 2 s of motion, 5 s still, 2 s of motion.
        cls.raw = os.path.join(cls.tmp.name, "raw.mp4")
        cls.make(cls.raw, ["testsrc2=size=320x200:rate=25:duration=2", "color=c=gray:size=320x200:rate=25:duration=5",
                           "testsrc2=size=320x200:rate=25:duration=2"])
        # 2 s of motion, then 5 still seconds to the end.
        cls.still_end = os.path.join(cls.tmp.name, "still-end.mp4")
        cls.make(cls.still_end, ["testsrc2=size=320x200:rate=25:duration=2", "color=c=gray:size=320x200:rate=25:duration=5"])
        # The same picture with a 30 s audio track, so the container is longer than the video.
        cls.long_audio = os.path.join(cls.tmp.name, "long-audio.mp4")
        cls.make(cls.long_audio, ["testsrc2=size=320x200:rate=25:duration=2", "color=c=gray:size=320x200:rate=25:duration=5"],
                 audio="sine=frequency=440:duration=30")
        # 4 s of motion at 5 fps: the last frame starts at 3.8 s.
        cls.five_fps = os.path.join(cls.tmp.name, "five-fps.mp4")
        cls.make(cls.five_fps, ["testsrc2=size=320x200:rate=5:duration=4"])

    @staticmethod
    def make(path, sources, audio=None):
        cmd = [FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
        for source in sources + ([audio] if audio else []):
            cmd += ["-f", "lavfi", "-i", source]
        inputs = "".join("[%d:v]" % i for i in range(len(sources)))
        cmd += ["-filter_complex", "%sconcat=n=%d:v=1:a=0[v]" % (inputs, len(sources)), "-map", "[v]"]
        if audio:
            cmd += ["-map", "%d:a" % len(sources), "-c:a", "aac"]
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", path]
        subprocess.run(cmd, check=True, timeout=120)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def condense(self, name, *extra, src=None):
        workdir = os.path.join(self.tmp.name, name)
        dst = os.path.join(self.tmp.name, name + ".mp4")
        with contextlib.redirect_stdout(io.StringIO()):
            status = cv.main([src or self.raw, dst, "--ffmpeg", FFMPEG, "--workdir", workdir, *extra])
        with open(os.path.join(workdir, "cutmap.json"), encoding="utf-8") as handle:
            return status, dst, json.load(handle)

    def test_dropped_tail_is_not_encoded(self):
        status, _dst, report = self.condense("tail", "--margin", "0", "--max-middle", "0", src=self.still_end)
        self.assertEqual(status, 0)
        self.assertLess(report["expected_duration"], 2.5)
        self.assertAlmostEqual(report["output_duration"], report["expected_duration"], delta=0.2)

    def test_plan_follows_the_video_stream_not_a_longer_audio_track(self):
        status, _dst, report = self.condense("audio", "--dry-run", src=self.long_audio)
        self.assertEqual(status, 0)
        self.assertAlmostEqual(report["source_duration"], 7.0, delta=0.05)
        self.assertAlmostEqual(report["segments"][-1]["end"], 7.0, delta=0.05)
        self.assertAlmostEqual(report["segments"][-1]["end"] - report["segments"][-1]["start"], 0.6, delta=0.05)

    def test_chapter_frame_near_the_end_is_the_last_frame_not_missing(self):
        chapters = os.path.join(self.tmp.name, "five-chapters.txt")
        Path(chapters).write_text("0 Start\n3.9 Last frame\n", encoding="utf-8")
        status, _dst, report = self.condense("five", "--chapters", chapters, src=self.five_fps)
        self.assertEqual(status, 0)
        self.assertEqual(report["missing_frames"], [])
        for chapter in report["chapters"]:
            self.assertGreater(os.path.getsize(chapter["frame"]), 0)

    def test_extract_frame_takes_the_last_frame_at_or_before_the_target(self):
        log = os.path.join(self.tmp.name, "extract.log")

        def frame_number(n):
            path = os.path.join(self.tmp.name, "n%d.png" % n)
            subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", self.five_fps,
                            "-vf", "select=eq(n\\,%d)" % n, "-frames:v", "1", path], check=True, timeout=60)
            return Path(path).read_bytes()

        for target, number in ((3.9, 19), (2.5, 12), (0.0, 0)):
            with self.subTest(target=target):
                frame = os.path.join(self.tmp.name, "at-%g.png" % target)
                self.assertTrue(cv.extract_frame(FFMPEG, self.five_fps, target, frame, log, 60))
                self.assertEqual(Path(frame).read_bytes(), frame_number(number))

    def test_missing_frame_is_reported_instead_of_listed(self):
        with mock.patch.object(cv, "extract_frame", return_value=False):
            status, _dst, report = self.condense("missing")
        self.assertEqual(status, 0)
        self.assertEqual(report["frames"], [])
        self.assertEqual([item["title"] for item in report["missing_frames"]],
                         ["at-25-percent", "at-50-percent", "at-75-percent"])

    def test_condenses_the_still_stretch_and_keeps_the_aspect_ratio(self):
        chapters = os.path.join(self.tmp.name, "chapters.txt")
        Path(chapters).write_text("0 Start\n7.5 After the pause\n", encoding="utf-8")
        status, dst, report = self.condense("full", "--chapters", chapters)
        self.assertEqual(status, 0)
        self.assertEqual(len(report["condensed"]), 1)
        self.assertEqual(report["output_video"], ["h264", 320, 200])
        self.assertTrue(report["aspect_kept"])
        self.assertLess(report["output_duration"], 6.5)
        self.assertAlmostEqual(report["output_duration"], report["expected_duration"], delta=0.2)
        self.assertEqual(report["frame_check"]["condensed_frames_with_motion"], 0)
        removed = sum(end - start - shown for start, end, shown in report["condensed"])
        self.assertAlmostEqual(report["chapters"][1]["output_time"], 7.5 - removed, delta=0.01)
        self.assertTrue(all(os.path.getsize(frame) > 0 for frame in report["frames"]))
        with open(dst, "rb") as handle:
            head = handle.read(64)
        self.assertIn(b"moov", head, "faststart puts the index before the media data")

    def test_downscales_without_squashing_through_a_graph_file(self):
        with mock.patch.object(cv, "INLINE_GRAPH_LIMIT", 0):
            status, _dst, report = self.condense("small", "--width", "160")
        self.assertEqual(status, 0)
        self.assertEqual(report["output_video"], ["h264", 160, 100])

    def test_size_limit_retries_higher_crf_then_fails(self):
        status, _dst, report = self.condense("limit", "--max-mb", "0.0001")
        self.assertEqual(status, 1)
        self.assertEqual([attempt["crf"] for attempt in report["attempts"]], [23, 27, 31])


if __name__ == "__main__":
    unittest.main()
