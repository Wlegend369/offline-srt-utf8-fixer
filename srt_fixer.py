#!/usr/bin/env python3
"""Offline SRT/VTT UTF-8 & Timeline Fixer (zero-dependency Python stdlib CLI).

Fixes broken subtitle encodings (UTF-8 BOM, UTF-16 LE/BE, Windows-1252, GBK)
and timeline defects (overlapping cues, negative/zero durations, out-of-order
timestamps, empty blocks, broken numbering) for Premiere Pro, CapCut, DaVinci
Resolve, YouTube Studio, and FFmpeg.
"""

import sys

sys.dont_write_bytecode = True

import argparse
import codecs
import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

__version__ = "1.0.0"

TIMESTAMP_ARROW_RE = re.compile(
    r"^\s*(?P<start>-?\d{1,3}:\d{1,2}(?::\d{1,2})?(?:[.,]\d{1,6})?)"
    r"\s*-->\s*"
    r"(?P<end>-?\d{1,3}:\d{1,2}(?::\d{1,2})?(?:[.,]\d{1,6})?)"
    r"(?:\s+(?P<settings>.*))?$"
)

TIME_PART_RE = re.compile(
    r"^(?P<neg>-)?(?:(?P<h>\d{1,3}):)?(?P<m>\d{1,2}):(?P<s>\d{1,2})(?:[.,](?P<ms>\d{1,6}))?$"
)

INTEGER_LINE_RE = re.compile(r"^\d+$")


@dataclass
class Cue:
    start_ms: int
    end_ms: int
    lines: List[str]
    original_index: Optional[str] = None
    settings: str = ""
    parse_order: int = 0


@dataclass
class IssueRecord:
    cue: int
    issue_type: str
    detail: str


@dataclass
class FixReport:
    tool: str = "offline-srt-utf8-fixer"
    version: str = __version__
    input_path: str = ""
    output_path: str = ""
    input_format: str = "srt"
    output_format: str = "srt"
    encoding_detected: str = "utf-8"
    output_encoding: str = "utf-8"
    bom_stripped: bool = False
    inline_bom_removed: int = 0
    cues_read: int = 0
    cues_written: int = 0
    empty_cues_removed: int = 0
    negative_timestamps_clamped: int = 0
    inverted_durations_fixed: int = 0
    out_of_order_cues_sorted: int = 0
    overlaps_fixed: int = 0
    cues_renumbered: int = 0
    format_converted: bool = False
    needs_fix: bool = False
    issues: List[Dict[str, object]] = field(default_factory=list)


def _score_gbk_vs_cp1252(raw: bytes) -> str:
    """Deterministically distinguish GBK (Simplified Chinese) from Windows-1252."""
    gbk_ok = True
    try:
        raw.decode("gbk")
    except UnicodeDecodeError:
        gbk_ok = False

    cp1252_ok = True
    try:
        raw.decode("cp1252")
    except UnicodeDecodeError:
        cp1252_ok = False

    if not gbk_ok:
        if cp1252_ok:
            return "cp1252"
        try:
            raw.decode("gb18030")
            return "gb18030"
        except UnicodeDecodeError:
            return "latin-1"

    # Both GBK and possibly CP1252 decoded without throwing.
    # Inspect byte sequences to see whether high bytes form GB2312/CJK pairs
    # or swallow ASCII characters (which strongly signals Windows-1252).
    gb2312_pairs = 0
    ascii_swallowed_pairs = 0
    other_gbk_pairs = 0
    i = 0
    n = len(raw)
    while i < n:
        b1 = raw[i]
        if b1 < 0x80:
            i += 1
            continue
        if i + 1 < n:
            b2 = raw[i + 1]
            if 0xA1 <= b1 <= 0xF7 and 0xA1 <= b2 <= 0xFE:
                gb2312_pairs += 1
            elif b2 <= 0x7E:
                ascii_swallowed_pairs += 1
            else:
                other_gbk_pairs += 1
            i += 2
        else:
            i += 1

    if not cp1252_ok:
        return "gbk" if (gb2312_pairs > 0 or other_gbk_pairs > 0) else "latin-1"

    if gb2312_pairs > 0:
        if ascii_swallowed_pairs == 0:
            return "gbk"
        if gb2312_pairs >= ascii_swallowed_pairs * 2:
            return "gbk"

    return "cp1252"


def _looks_like_utf16_no_bom(raw: bytes) -> Optional[str]:
    """Detect BOM-less UTF-16 LE/BE using NUL-byte cadence."""
    sample = raw[:4096]
    if len(sample) < 4 or len(sample) % 2 != 0:
        return None
    even_zeros = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
    odd_zeros = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
    pairs = len(sample) // 2
    if odd_zeros / pairs >= 0.30 and even_zeros / pairs < 0.05:
        try:
            raw.decode("utf-16-le")
            return "utf-16-le"
        except UnicodeDecodeError:
            return None
    if even_zeros / pairs >= 0.30 and odd_zeros / pairs < 0.05:
        try:
            raw.decode("utf-16-be")
            return "utf-16-be"
        except UnicodeDecodeError:
            return None
    return None


def decode_bytes(raw: bytes, encoding: str = "auto") -> Tuple[str, str, bool]:
    """Decode raw subtitle bytes to str.

    Returns (text, detected_encoding, bom_stripped).
    """
    if encoding and encoding.lower() != "auto":
        enc = encoding.lower()
        bom_stripped = False
        if raw.startswith(codecs.BOM_UTF8) and enc in ("utf-8", "utf8", "utf-8-sig"):
            raw = raw[len(codecs.BOM_UTF8) :]
            bom_stripped = True
            return raw.decode("utf-8"), "utf-8-sig", bom_stripped
        if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) and enc.startswith("utf-16"):
            bom_stripped = True
            return raw.decode("utf-16"), enc, bom_stripped
        return raw.decode(enc), enc, bom_stripped

    # 1. Explicit BOM detection
    if raw.startswith(codecs.BOM_UTF32_LE):
        return raw[4:].decode("utf-32-le"), "utf-32-le-bom", True
    if raw.startswith(codecs.BOM_UTF32_BE):
        return raw[4:].decode("utf-32-be"), "utf-32-be-bom", True
    if raw.startswith(codecs.BOM_UTF8):
        return raw[3:].decode("utf-8"), "utf-8-sig", True
    if raw.startswith(codecs.BOM_UTF16_LE):
        return raw[2:].decode("utf-16-le"), "utf-16-le-bom", True
    if raw.startswith(codecs.BOM_UTF16_BE):
        return raw[2:].decode("utf-16-be"), "utf-16-be-bom", True

    # 2. BOM-less UTF-16 heuristic
    utf16_enc = _looks_like_utf16_no_bom(raw)
    if utf16_enc is not None:
        return raw.decode(utf16_enc), utf16_enc, False

    # 3. Strict UTF-8
    try:
        return raw.decode("utf-8"), "utf-8", False
    except UnicodeDecodeError:
        pass

    # 4. GBK vs Windows-1252 deterministic scoring
    best_enc = _score_gbk_vs_cp1252(raw)
    return raw.decode(best_enc), best_enc, False


def parse_timestamp_ms(token: str) -> Tuple[int, bool]:
    """Parse SRT/VTT timestamp into milliseconds.

    Returns (milliseconds, was_negative).
    """
    match = TIME_PART_RE.match(token.strip())
    if not match:
        raise ValueError(f"Invalid timestamp: {token!r}")
    neg = bool(match.group("neg"))
    hours = int(match.group("h")) if match.group("h") is not None else 0
    minutes = int(match.group("m"))
    seconds = int(match.group("s"))
    ms_raw = match.group("ms") or "0"
    if len(ms_raw) < 3:
        ms_val = int(ms_raw.ljust(3, "0"))
    else:
        ms_val = int(ms_raw[:3])
    total = ((hours * 3600) + (minutes * 60) + seconds) * 1000 + ms_val
    if neg:
        return -total, True
    return total, False


def format_timestamp_ms(ms: int, fmt: str = "srt") -> str:
    """Format milliseconds into canonical HH:MM:SS,mmm (SRT) or HH:MM:SS.mmm (VTT)."""
    if ms < 0:
        ms = 0
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1_000)
    sep = "." if fmt == "vtt" else ","
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{sep}{millis:03d}"


def detect_format(text: str, filename: str = "") -> str:
    """Detect whether subtitle text is WebVTT or SRT."""
    stripped = text.lstrip()
    if stripped.startswith("WEBVTT"):
        return "vtt"
    if filename.lower().endswith(".vtt"):
        return "vtt"
    return "srt"


def _split_glued_cues(block_lines: List[str]) -> List[List[str]]:
    """Split a block if multiple timestamp lines were glued without blank lines."""
    ts_indices = [i for i, line in enumerate(block_lines) if TIMESTAMP_ARROW_RE.match(line)]
    if len(ts_indices) <= 1:
        return [block_lines]

    sub_blocks: List[List[str]] = []
    start = 0
    for idx_pos in range(1, len(ts_indices)):
        ts_line_idx = ts_indices[idx_pos]
        split_at = ts_line_idx
        if ts_line_idx - 1 > start and INTEGER_LINE_RE.match(block_lines[ts_line_idx - 1].strip()):
            split_at = ts_line_idx - 1
        sub_blocks.append(block_lines[start:split_at])
        start = split_at
    sub_blocks.append(block_lines[start:])
    return sub_blocks


def parse_subtitles(text: str, filename: str = "") -> Tuple[str, List[Cue], int]:
    """Parse SRT or VTT text into Cue objects.

    Returns (input_format, cues, negative_timestamps_clamped).
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    input_fmt = detect_format(normalized, filename)

    raw_blocks = re.split(r"\n[ \t]*\n+", normalized.strip()) if normalized.strip() else []
    cues: List[Cue] = []
    negative_clamped = 0
    parse_order = 0

    for block in raw_blocks:
        lines = [ln.rstrip() for ln in block.split("\n")]
        if not any(ln.strip() for ln in lines):
            continue
        first_non_empty = next(ln.strip() for ln in lines if ln.strip())

        # Skip WebVTT metadata blocks
        if first_non_empty.startswith("WEBVTT"):
            continue
        if input_fmt == "vtt" and (
            first_non_empty.startswith("NOTE")
            or first_non_empty == "STYLE"
            or first_non_empty.startswith("STYLE ")
            or first_non_empty == "REGION"
            or first_non_empty.startswith("REGION ")
        ):
            continue

        for sub_lines in _split_glued_cues(lines):
            ts_idx = None
            ts_match = None
            for i, ln in enumerate(sub_lines):
                m = TIMESTAMP_ARROW_RE.match(ln)
                if m:
                    ts_idx = i
                    ts_match = m
                    break
            if ts_idx is None or ts_match is None:
                continue

            orig_index: Optional[str] = None
            if ts_idx > 0:
                candidate = sub_lines[ts_idx - 1].strip()
                if candidate:
                    orig_index = candidate

            start_ms, start_neg = parse_timestamp_ms(ts_match.group("start"))
            end_ms, end_neg = parse_timestamp_ms(ts_match.group("end"))
            if start_neg or start_ms < 0:
                start_ms = 0
                negative_clamped += 1
            if end_neg or end_ms < 0:
                end_ms = 0
                negative_clamped += 1

            settings = (ts_match.group("settings") or "").strip()
            body_lines = sub_lines[ts_idx + 1 :]
            # Trim blank lines at top/bottom of cue text
            while body_lines and not body_lines[0].strip():
                body_lines.pop(0)
            while body_lines and not body_lines[-1].strip():
                body_lines.pop()

            parse_order += 1
            cues.append(
                Cue(
                    start_ms=start_ms,
                    end_ms=end_ms,
                    lines=body_lines,
                    original_index=orig_index,
                    settings=settings,
                    parse_order=parse_order,
                )
            )

    return input_fmt, cues, negative_clamped


def fix_subtitles_bytes(
    raw: bytes,
    *,
    input_name: str = "",
    output_format: Optional[str] = None,
    encoding: str = "auto",
    min_duration_ms: int = 1000,
    gap_ms: int = 1,
) -> Tuple[str, FixReport]:
    """Decode, repair, and render subtitle content from raw bytes."""
    if min_duration_ms < 1:
        raise ValueError("min_duration_ms must be >= 1")
    if gap_ms < 0:
        raise ValueError("gap_ms must be >= 0")

    text, detected_enc, bom_stripped = decode_bytes(raw, encoding=encoding)

    # Strip any stray inline BOM characters (e.g., from concatenated files)
    inline_bom_count = text.count("\ufeff")
    if inline_bom_count:
        text = text.replace("\ufeff", "")

    input_fmt, parsed_cues, neg_clamped = parse_subtitles(text, filename=input_name)
    target_fmt = output_format if output_format in ("srt", "vtt") else input_fmt

    issues: List[IssueRecord] = []
    report = FixReport(
        input_path=input_name,
        input_format=input_fmt,
        output_format=target_fmt,
        encoding_detected=detected_enc,
        output_encoding="utf-8",
        bom_stripped=bom_stripped,
        inline_bom_removed=inline_bom_count,
        cues_read=len(parsed_cues),
        negative_timestamps_clamped=neg_clamped,
        format_converted=(target_fmt != input_fmt),
    )

    # 1. Remove empty subtitle cues
    kept_cues: List[Cue] = []
    for cue in parsed_cues:
        cleaned_lines = [ln.rstrip() for ln in cue.lines]
        if not any(ln.strip() for ln in cleaned_lines):
            report.empty_cues_removed += 1
            issues.append(
                IssueRecord(
                    cue=cue.parse_order,
                    issue_type="empty_cue_removed",
                    detail=f"Removed empty cue at {format_timestamp_ms(cue.start_ms, target_fmt)}",
                )
            )
            continue
        cue.lines = cleaned_lines
        kept_cues.append(cue)

    # 2. Sort out-of-order cues stably by start_ms
    for idx in range(1, len(kept_cues)):
        if kept_cues[idx].start_ms < kept_cues[idx - 1].start_ms:
            report.out_of_order_cues_sorted += 1
    if report.out_of_order_cues_sorted > 0:
        kept_cues.sort(key=lambda c: (c.start_ms, c.parse_order))
        issues.append(
            IssueRecord(
                cue=0,
                issue_type="cues_sorted",
                detail=f"Sorted {report.out_of_order_cues_sorted} out-of-order cue transition(s) by start time",
            )
        )

    # 3. Fix inverted or zero-duration cues (end_ms <= start_ms)
    for idx, cue in enumerate(kept_cues):
        if cue.end_ms <= cue.start_ms:
            old_end = cue.end_ms
            proposed_end = cue.start_ms + min_duration_ms
            if idx + 1 < len(kept_cues):
                next_start = kept_cues[idx + 1].start_ms
                if next_start > cue.start_ms + gap_ms:
                    proposed_end = min(proposed_end, next_start - gap_ms)
                elif next_start > cue.start_ms:
                    proposed_end = min(proposed_end, next_start)
            cue.end_ms = max(cue.start_ms + 1, proposed_end)
            report.inverted_durations_fixed += 1
            issues.append(
                IssueRecord(
                    cue=idx + 1,
                    issue_type="inverted_duration_fixed",
                    detail=(
                        f"Repaired duration {format_timestamp_ms(cue.start_ms, target_fmt)} --> "
                        f"{format_timestamp_ms(old_end, target_fmt)} to "
                        f"{format_timestamp_ms(cue.end_ms, target_fmt)}"
                    ),
                )
            )

    # 4. Fix overlapping timestamps between consecutive cues
    for idx in range(1, len(kept_cues)):
        prev = kept_cues[idx - 1]
        curr = kept_cues[idx]
        min_allowed_start = prev.end_ms + gap_ms
        if curr.start_ms < min_allowed_start:
            old_prev_end = prev.end_ms
            old_curr_start = curr.start_ms
            # Preferred strategy: truncate previous cue end to curr.start_ms - gap_ms
            candidate_prev_end = curr.start_ms - gap_ms
            if candidate_prev_end > prev.start_ms:
                prev.end_ms = candidate_prev_end
                detail = (
                    f"Truncated previous cue #{idx} end from "
                    f"{format_timestamp_ms(old_prev_end, target_fmt)} to "
                    f"{format_timestamp_ms(prev.end_ms, target_fmt)}"
                )
            else:
                # Identical or nearly identical start times: split cleanly without negative duration
                span = max(curr.end_ms - prev.start_ms, min_duration_ms)
                half = max(1, min(prev.end_ms - prev.start_ms, span // 2))
                prev.end_ms = prev.start_ms + half
                curr.start_ms = prev.end_ms + gap_ms
                if curr.end_ms <= curr.start_ms:
                    curr.end_ms = curr.start_ms + max(1, min_duration_ms // 2)
                detail = (
                    f"Resolved same-start overlap between cue #{idx} and #{idx + 1}: "
                    f"#{idx} end -> {format_timestamp_ms(prev.end_ms, target_fmt)}, "
                    f"#{idx + 1} start {format_timestamp_ms(old_curr_start, target_fmt)} -> "
                    f"{format_timestamp_ms(curr.start_ms, target_fmt)}"
                )
            report.overlaps_fixed += 1
            issues.append(IssueRecord(cue=idx + 1, issue_type="overlap_fixed", detail=detail))

    # 5. Count renumbering changes & render canonical output
    rendered_blocks: List[str] = []
    for new_idx, cue in enumerate(kept_cues, start=1):
        expected_idx_str = str(new_idx)
        if target_fmt == "srt" and cue.original_index != expected_idx_str:
            report.cues_renumbered += 1
        elif target_fmt == "vtt" and cue.original_index is not None and cue.original_index != expected_idx_str:
            report.cues_renumbered += 1

        start_str = format_timestamp_ms(cue.start_ms, target_fmt)
        end_str = format_timestamp_ms(cue.end_ms, target_fmt)
        if target_fmt == "vtt":
            ts_line = f"{start_str} --> {end_str}" + (f" {cue.settings}" if cue.settings else "")
            rendered_blocks.append("\n".join([ts_line, *cue.lines]))
        else:
            ts_line = f"{start_str} --> {end_str}"
            rendered_blocks.append("\n".join([expected_idx_str, ts_line, *cue.lines]))

    if target_fmt == "vtt":
        output_text = "WEBVTT\n\n" + "\n\n".join(rendered_blocks) + ("\n" if rendered_blocks else "")
    else:
        output_text = "\n\n".join(rendered_blocks) + ("\n" if rendered_blocks else "")

    report.cues_written = len(kept_cues)
    report.issues = [asdict(item) for item in issues]

    output_bytes = output_text.encode("utf-8")
    report.needs_fix = (
        bom_stripped
        or inline_bom_count > 0
        or detected_enc != "utf-8"
        or report.empty_cues_removed > 0
        or report.negative_timestamps_clamped > 0
        or report.inverted_durations_fixed > 0
        or report.out_of_order_cues_sorted > 0
        or report.overlaps_fixed > 0
        or report.cues_renumbered > 0
        or report.format_converted
        or raw != output_bytes
    )

    return output_text, report


def default_output_path(input_path: Path, target_fmt: str) -> Path:
    """Compute default non-destructive output path alongside input file."""
    ext = ".vtt" if target_fmt == "vtt" else ".srt"
    return input_path.with_name(f"{input_path.stem}.fixed{ext}")


def format_human_summary(report: FixReport) -> str:
    """Render concise, human-readable diagnostic summary."""
    status = "FIXED" if report.needs_fix else "CLEAN"
    lines = [
        f"[{status}] {report.input_path or '<stdin>'} -> {report.output_path or '<dry-run>'}",
        f"  Encoding : {report.encoding_detected} -> {report.output_encoding} (BOM stripped: {'yes' if report.bom_stripped else 'no'})",
        f"  Format   : {report.input_format.upper()} -> {report.output_format.upper()}",
        f"  Cues     : {report.cues_read} read, {report.cues_written} written, {report.empty_cues_removed} empty removed",
        (
            "  Repairs  : "
            f"overlaps={report.overlaps_fixed}, "
            f"inverted={report.inverted_durations_fixed}, "
            f"sorted={report.out_of_order_cues_sorted}, "
            f"neg_ts={report.negative_timestamps_clamped}, "
            f"renumbered={report.cues_renumbered}"
        ),
    ]
    if report.issues:
        lines.append("  Details  :")
        for item in report.issues[:10]:
            cue_label = f"Cue #{item['cue']}" if item["cue"] else "Global"
            lines.append(f"    - [{cue_label}] {item['detail']}")
        if len(report.issues) > 10:
            lines.append(f"    ... and {len(report.issues) - 10} more issue(s)")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="srt_fixer.py",
        description=(
            "Offline zero-dependency SRT/VTT fixer: converts UTF-16/CP1252/GBK/UTF-8-BOM "
            "to clean UTF-8 (no BOM), repairs overlapping & inverted timestamps, cleans empty "
            "blocks, renumbers cues, and converts SRT <-> VTT."
        ),
    )
    parser.add_argument("input", help="Path to input .srt or .vtt subtitle file")
    out_group = parser.add_mutually_exclusive_group()
    out_group.add_argument("-o", "--output", help="Output file path (default: <name>.fixed.<ext>)")
    out_group.add_argument("-i", "--in-place", action="store_true", help="Overwrite input file in place")

    fmt_group = parser.add_mutually_exclusive_group()
    fmt_group.add_argument("--to-vtt", action="store_true", help="Convert output to WebVTT (.vtt)")
    fmt_group.add_argument("--to-srt", action="store_true", help="Convert output to SubRip (.srt)")

    parser.add_argument(
        "--encoding",
        default="auto",
        help="Input encoding override (default: auto; e.g. utf-8, cp1252, gbk, utf-16)",
    )
    parser.add_argument(
        "--min-duration-ms",
        type=int,
        default=1000,
        help="Fallback duration in ms for negative/zero-duration cues (default: 1000)",
    )
    parser.add_argument(
        "--gap-ms",
        type=int,
        default=1,
        help="Minimum gap in ms between consecutive cues when fixing overlaps (default: 1)",
    )
    parser.add_argument(
        "--report-json",
        nargs="?",
        const="-",
        default=None,
        metavar="PATH",
        help="Emit machine-readable JSON report to PATH (or stdout when omitted / '-')",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Dry-run audit mode: do not write output; exit 2 if repairs are needed",
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress human-readable summary")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    in_path = Path(args.input)
    if not in_path.is_file():
        print(f"Error: input file not found: {in_path}", file=sys.stderr)
        return 1

    target_fmt: Optional[str] = None
    if args.to_vtt:
        target_fmt = "vtt"
    elif args.to_srt:
        target_fmt = "srt"

    raw = in_path.read_bytes()
    output_text, report = fix_subtitles_bytes(
        raw,
        input_name=str(in_path),
        output_format=target_fmt,
        encoding=args.encoding,
        min_duration_ms=args.min_duration_ms,
        gap_ms=args.gap_ms,
    )

    if args.check:
        report.output_path = ""
    else:
        if args.in_place:
            out_path = in_path
        elif args.output:
            out_path = Path(args.output)
        else:
            out_path = default_output_path(in_path, report.output_format)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(output_text.encode("utf-8"))
        report.output_path = str(out_path)

    report_payload = json.dumps(asdict(report), ensure_ascii=False, indent=2)
    if args.report_json is not None:
        if args.report_json == "-":
            print(report_payload)
        else:
            rep_path = Path(args.report_json)
            rep_path.parent.mkdir(parents=True, exist_ok=True)
            rep_path.write_text(report_payload + "\n", encoding="utf-8")
            if not args.quiet:
                print(format_human_summary(report))
    elif not args.quiet:
        print(format_human_summary(report))

    if args.check and report.needs_fix:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
