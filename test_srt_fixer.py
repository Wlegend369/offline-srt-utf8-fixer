#!/usr/bin/env python3
"""Unit & end-to-end tests for offline-srt-utf8-fixer."""

import sys

sys.dont_write_bytecode = True

import codecs
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
SCRIPT_PATH = PROJECT_DIR / "srt_fixer.py"

sys.path.insert(0, str(PROJECT_DIR))
import srt_fixer  # noqa: E402


class TestSubtitleFixerCore(unittest.TestCase):
    def test_utf8_bom_stripped_and_clean_utf8(self) -> None:
        raw = codecs.BOM_UTF8 + (
            "1\r\n00:00:01,000 --> 00:00:03,500\r\nHello world!\r\n\r\n"
        ).encode("utf-8")
        fixed, report = srt_fixer.fix_subtitles_bytes(raw, input_name="bom.srt")
        self.assertEqual(report.encoding_detected, "utf-8-sig")
        self.assertTrue(report.bom_stripped)
        self.assertFalse(fixed.startswith("\ufeff"))
        self.assertNotIn("\r", fixed)
        self.assertEqual(report.cues_written, 1)

    def test_cp1252_mojibake_transcoded_to_utf8(self) -> None:
        # Windows-1252 smart quotes, em-dash, and accented French/Spanish characters
        text = "1\n00:00:01,000 --> 00:00:04,000\nIt\u2019s a caf\u00e9 \u2014 r\u00e9sum\u00e9 & pi\u00f1ata!\n"
        raw = text.encode("cp1252")
        fixed, report = srt_fixer.fix_subtitles_bytes(raw, input_name="win1252.srt")
        self.assertEqual(report.encoding_detected, "cp1252")
        self.assertIn("It\u2019s a caf\u00e9 \u2014 r\u00e9sum\u00e9 & pi\u00f1ata!", fixed)
        self.assertFalse(fixed.encode("utf-8").startswith(codecs.BOM_UTF8))

    def test_gbk_transcoded_to_utf8(self) -> None:
        text = "1\n00:00:00,500 --> 00:00:02,500\nPremiere 字幕乱码一键修复，中文正常显示！\n"
        raw = text.encode("gbk")
        fixed, report = srt_fixer.fix_subtitles_bytes(raw, input_name="gbk.srt")
        self.assertEqual(report.encoding_detected, "gbk")
        self.assertIn("Premiere 字幕乱码一键修复，中文正常显示！", fixed)

    def test_utf16_le_and_be_transcoded_to_utf8(self) -> None:
        text = "1\n00:00:01,000 --> 00:00:03,000\nUTF-16 subtitle check: 日本語 & café\n"
        for enc, expected in (("utf-16-le", "utf-16-le-bom"), ("utf-16-be", "utf-16-be-bom")):
            bom = codecs.BOM_UTF16_LE if enc == "utf-16-le" else codecs.BOM_UTF16_BE
            raw = bom + text.encode(enc)
            fixed, report = srt_fixer.fix_subtitles_bytes(raw, input_name=f"{enc}.srt")
            self.assertEqual(report.encoding_detected, expected)
            self.assertTrue(report.bom_stripped)
            self.assertIn("UTF-16 subtitle check: 日本語 & café", fixed)

    def test_overlap_truncation_and_renumbering_and_empty_removal(self) -> None:
        srt = (
            "10\n"
            "00:00:01,000 --> 00:00:05,000\n"
            "First line overlaps second.\n\n"
            "11\n"
            "00:00:04,000 --> 00:00:06,000\n"
            "   \n\n"
            "99\n"
            "00:00:04,200 --> 00:00:07,000\n"
            "Second surviving line.\n"
        ).encode("utf-8")
        fixed, report = srt_fixer.fix_subtitles_bytes(srt, input_name="overlap.srt")
        self.assertEqual(report.cues_read, 3)
        self.assertEqual(report.empty_cues_removed, 1)
        self.assertEqual(report.cues_written, 2)
        self.assertEqual(report.overlaps_fixed, 1)
        self.assertEqual(report.cues_renumbered, 2)
        self.assertIn("1\n00:00:01,000 --> 00:00:04,199\nFirst line overlaps second.", fixed)
        self.assertIn("2\n00:00:04,200 --> 00:00:07,000\nSecond surviving line.", fixed)

    def test_inverted_negative_duration_repaired_and_clamped(self) -> None:
        srt = (
            "1\n"
            "00:00:05,000 --> 00:00:02,000\n"
            "Inverted cue!\n\n"
            "2\n"
            "00:00:05,500 --> 00:00:08,000\n"
            "Next cue closely follows.\n"
        ).encode("utf-8")
        fixed, report = srt_fixer.fix_subtitles_bytes(
            srt, input_name="inverted.srt", min_duration_ms=1000, gap_ms=1
        )
        self.assertEqual(report.inverted_durations_fixed, 1)
        self.assertEqual(report.overlaps_fixed, 0)
        # Repaired end is clamped to next_start - gap_ms (00:00:05,499)
        self.assertIn("1\n00:00:05,000 --> 00:00:05,499\nInverted cue!", fixed)
        self.assertIn("2\n00:00:05,500 --> 00:00:08,000\nNext cue closely follows.", fixed)

    def test_out_of_order_and_same_start_overlap_invariants(self) -> None:
        srt = (
            "1\n"
            "00:00:10,000 --> 00:00:12,000\n"
            "Later cue placed first.\n\n"
            "2\n"
            "00:00:02,000 --> 00:00:05,000\n"
            "Earlier A.\n\n"
            "3\n"
            "00:00:02,000 --> 00:00:06,000\n"
            "Earlier B same start.\n"
        ).encode("utf-8")
        fixed, report = srt_fixer.fix_subtitles_bytes(srt, input_name="order.srt")
        self.assertGreaterEqual(report.out_of_order_cues_sorted, 1)
        self.assertGreaterEqual(report.overlaps_fixed, 1)
        _, cues_out, _ = srt_fixer.parse_subtitles(fixed, filename="out.srt")
        self.assertEqual(len(cues_out), 3)
        for i, cue in enumerate(cues_out):
            self.assertLess(cue.start_ms, cue.end_ms)
            if i > 0:
                self.assertGreater(cue.start_ms, cues_out[i - 1].end_ms)

    def test_srt_to_vtt_and_vtt_to_srt_roundtrip(self) -> None:
        srt = (
            "1\n"
            "00:00:01,250 --> 00:00:03,750\n"
            "Line one\nLine two\n\n"
            "2\n"
            "00:00:04,000 --> 00:00:06,500\n"
            "Final line\n"
        ).encode("utf-8")
        vtt_text, vtt_report = srt_fixer.fix_subtitles_bytes(
            srt, input_name="sample.srt", output_format="vtt"
        )
        self.assertTrue(vtt_text.startswith("WEBVTT\n\n"))
        self.assertTrue(vtt_report.format_converted)
        self.assertIn("00:00:01.250 --> 00:00:03.750\nLine one\nLine two", vtt_text)
        self.assertNotIn("00:00:01,250", vtt_text)

        # Add WebVTT NOTE block + cue settings + short MM:SS.mmm timestamp and convert back to SRT
        vtt_with_extras = (
            "WEBVTT\n\n"
            "NOTE editorial comment to ignore\n\n"
            "00:01.250 --> 00:03.750 align:start position:10%\n"
            "Line one\nLine two\n\n"
            "00:04.000 --> 00:06.500\n"
            "Final line\n"
        ).encode("utf-8")
        srt_text, srt_report = srt_fixer.fix_subtitles_bytes(
            vtt_with_extras, input_name="sample.vtt", output_format="srt"
        )
        self.assertEqual(srt_report.input_format, "vtt")
        self.assertEqual(srt_report.output_format, "srt")
        self.assertEqual(srt_report.cues_written, 2)
        self.assertIn("1\n00:00:01,250 --> 00:00:03,750\nLine one\nLine two", srt_text)
        self.assertNotIn("WEBVTT", srt_text)
        self.assertNotIn("align:start", srt_text)

    def test_negative_timestamps_and_glued_cues_and_utf16_no_bom(self) -> None:
        glued = (
            "1\n"
            "-00:00:01,500 --> 00:00:02,000\n"
            "Starts negative.\n"
            "2\n"
            "00:00:02,500 --> 00:00:04,000\n"
            "Glued without blank line.\n"
        )
        raw_utf16_no_bom = glued.encode("utf-16-le")
        fixed, report = srt_fixer.fix_subtitles_bytes(raw_utf16_no_bom, input_name="glued.srt")
        self.assertEqual(report.encoding_detected, "utf-16-le")
        self.assertEqual(report.negative_timestamps_clamped, 1)
        self.assertEqual(report.cues_written, 2)
        self.assertIn("1\n00:00:00,000 --> 00:00:02,000\nStarts negative.", fixed)
        self.assertIn("2\n00:00:02,500 --> 00:00:04,000\nGlued without blank line.", fixed)


class TestCliEndToEndAndZeroPyc(unittest.TestCase):
    def test_cli_end_to_end_json_report_and_conversion(self) -> None:
        with tempfile.TemporaryDirectory(dir=str(PROJECT_DIR)) as tmpdir:
            tmp = Path(tmpdir)
            in_srt = tmp / "broken.srt"
            out_vtt = tmp / "clean.vtt"
            report_file = tmp / "report.json"

            broken_payload = codecs.BOM_UTF8 + (
                "5\r\n"
                "00:00:01,000 --> 00:00:04,500\r\n"
                "Hello Premiere!\r\n\r\n"
                "6\r\n"
                "00:00:03,000 --> 00:00:02,000\r\n"
                "Overlap and inverted!\r\n"
            ).encode("utf-8")
            in_srt.write_bytes(broken_payload)

            proc = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-B",
                    str(SCRIPT_PATH),
                    str(in_srt),
                    "-o",
                    str(out_vtt),
                    "--to-vtt",
                    "--report-json",
                    str(report_file),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertIn("[FIXED]", proc.stdout)
            self.assertTrue(out_vtt.is_file())
            self.assertTrue(report_file.is_file())

            out_bytes = out_vtt.read_bytes()
            self.assertFalse(out_bytes.startswith(codecs.BOM_UTF8))
            out_text = out_bytes.decode("utf-8")
            self.assertTrue(out_text.startswith("WEBVTT\n\n"))
            self.assertIn("00:00:01.000 --> 00:00:02.999", out_text)
            self.assertIn("00:00:03.000 --> 00:00:04.000", out_text)

            data = json.loads(report_file.read_text(encoding="utf-8"))
            self.assertEqual(data["encoding_detected"], "utf-8-sig")
            self.assertTrue(data["bom_stripped"])
            self.assertEqual(data["overlaps_fixed"], 1)
            self.assertEqual(data["inverted_durations_fixed"], 1)
            self.assertEqual(data["output_format"], "vtt")

            # Also verify stdout JSON mode (--report-json without path) and --check exit code 2
            proc_check = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-B",
                    str(SCRIPT_PATH),
                    str(in_srt),
                    "--check",
                    "--report-json",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc_check.returncode, 2)
            stdout_json = json.loads(proc_check.stdout)
            self.assertTrue(stdout_json["needs_fix"])

            # Verify --to-srt CLI conversion and --in-place execution
            back_srt = tmp / "back.srt"
            proc_srt = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-B",
                    str(SCRIPT_PATH),
                    str(out_vtt),
                    "-o",
                    str(back_srt),
                    "--to-srt",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc_srt.returncode, 0, msg=proc_srt.stderr)
            self.assertIn("1\n00:00:01,000 --> 00:00:02,999", back_srt.read_text(encoding="utf-8"))

            proc_inplace = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-B",
                    str(SCRIPT_PATH),
                    str(in_srt),
                    "--in-place",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc_inplace.returncode, 0, msg=proc_inplace.stderr)
            self.assertFalse(in_srt.read_bytes().startswith(codecs.BOM_UTF8))

    def test_zero_pyc_and_pycache_created(self) -> None:
        pyc_files = list(PROJECT_DIR.rglob("*.pyc"))
        pycache_dirs = [p for p in PROJECT_DIR.rglob("__pycache__") if p.is_dir()]
        self.assertEqual(pyc_files, [], msg=f"Unexpected .pyc files found: {pyc_files}")
        self.assertEqual(pycache_dirs, [], msg=f"Unexpected __pycache__ dirs found: {pycache_dirs}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
