# offline-srt-utf8-fixer

[![License: MIT](https://img.shields.io/badge/License-MIT-111111.svg)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B%20stdlib%20only-111111.svg)](srt_fixer.py)
[![Offline Web Tool](https://img.shields.io/badge/Web%20Tool-Zero%20Upload%20Live-D92B2B.svg)](https://wlegend369.github.io/offline-srt-utf8-fixer/)
[![Microsoft Store](https://img.shields.io/badge/Microsoft%20Store-ClipSub%20Global%20Official-059669.svg)](https://apps.microsoft.com/detail/9N0BL2K4B68S)

Zero-dependency Python CLI + single-file local browser tool that repairs broken `.srt` and `.vtt` subtitle files so they import cleanly into **Adobe Premiere Pro, CapCut, DaVinci Resolve, YouTube Studio, and FFmpeg**.

- **Browser Tool (Zero Upload):** https://wlegend369.github.io/offline-srt-utf8-fixer/
- **CLI:** Pure Python 3 standard library (`0` third-party packages)
- **Full Offline Speech-to-Subtitle Desktop App (Windows):** [Get ClipSub Global on Microsoft Store](https://apps.microsoft.com/detail/9N0BL2K4B68S) (`Free Download · 3 Full Trials · Official Signed Windows App`)
- **Winget One-Line Install (Official Windows Store source):** `winget install 9N0BL2K4B68S -s msstore`

---

## Why This Exists

Video editors and captioners constantly hit silent or cryptic subtitle import failures caused by:

1. **UTF-8 BOM (`0xEF 0xBB 0xBF`)** at the start of cue `#1` (or mid-file after concatenating transcripts), causing Premiere Pro / FFmpeg parsers to drop or reject cue 1.
2. **Legacy encodings** (`UTF-16 LE/BE`, `Windows-1252` smart quotes/accents like `’`, `—`, `é`, `ñ`, or `GBK` Simplified Chinese) turning captions into garbled mojibake (`Ã©`, `â€™`, ``).
3. **Overlapping or inverted timestamps** (`00:00:05,000 --> 00:00:02,000` or cue N ending after cue N+1 starts) causing CapCut, YouTube Studio, and DaVinci Resolve to throw timeline errors or flicker captions.
4. **Empty subtitle blocks, CRLF quirks, and broken cue numbering** after manual edits or automated transcription exports.

---

## Quick Start (CLI)

No `pip install` required. Clone or download `srt_fixer.py` and run:

```bash
# Auto-detect encoding, strip BOM, fix overlaps/inverted cues -> broken.fixed.srt (UTF-8, no BOM)
python -X utf8 -B srt_fixer.py broken.srt

# Specify output path + convert SRT to WebVTT
python -X utf8 -B srt_fixer.py broken.srt -o clean.vtt --to-vtt

# Convert WebVTT to SubRip SRT
python -X utf8 -B srt_fixer.py captions.vtt -o captions.srt --to-srt

# Fix in place and write a machine-readable JSON diagnostic report
python -X utf8 -B srt_fixer.py broken.srt --in-place --report-json report.json

# CI / batch audit mode (dry run; exits 2 if file needs repair, 0 if clean)
python -X utf8 -B srt_fixer.py captions.srt --check --report-json
```

---

## Before / After Example

**Broken input** (`Windows-1252`, CRLF, overlapping cue, empty block, inverted duration, bad numbering):

```text
10
00:00:01,000 --> 00:00:05,200
It’s a café — résumé test!

11
00:00:04,000 --> 00:00:06,000
   

42
00:00:04,500 --> 00:00:02,000
Inverted end time overlaps cue #1!
```

**Repaired output** (`UTF-8` without BOM, LF, monotonic non-overlapping timeline, clean indices):

```srt
1
00:00:01,000 --> 00:00:04,499
It’s a café — résumé test!

2
00:00:04,500 --> 00:00:05,500
Inverted end time overlaps cue #1!
```

**Diagnostic summary (`stdout`):**

```text
[FIXED] broken.srt -> broken.fixed.srt
  Encoding : cp1252 -> utf-8 (BOM stripped: no)
  Format   : SRT -> SRT
  Cues     : 3 read, 2 written, 1 empty removed
  Repairs  : overlaps=1, inverted=1, sorted=0, neg_ts=0, renumbered=2
```

---

## CLI Options

| Flag | Default | Description |
| :--- | :--- | :--- |
| `input` | *(required)* | Input `.srt` or `.vtt` file path |
| `-o, --output PATH` | `<stem>.fixed.<ext>` | Output path (UTF-8, no BOM) |
| `-i, --in-place` | `false` | Overwrite input file in place |
| `--to-vtt` | `false` | Convert output to WebVTT (`.vtt`) |
| `--to-srt` | `false` | Convert output to SubRip (`.srt`) |
| `--encoding NAME` | `auto` | Force input encoding (`utf-8`, `cp1252`, `gbk`, `utf-16`, etc.) |
| `--min-duration-ms N` | `1000` | Fallback duration (ms) when repairing inverted/zero-duration cues |
| `--gap-ms N` | `1` | Minimum gap (ms) preserved when truncating overlapping cues |
| `--report-json [PATH]` | *(disabled)* | Write JSON diagnostics to `PATH`, or print JSON to `stdout` if omitted / `-` |
| `--check` | `false` | Dry-run audit: do not write output; exit `2` if repairs are needed |
| `-q, --quiet` | `false` | Suppress human-readable console summary |

---

## Single-File Offline Web App (`docs/index.html`)

Open the live page at **https://wlegend369.github.io/offline-srt-utf8-fixer/** or download `docs/index.html` and double-click it offline:

- Zero external fonts, CDNs, or analytics scripts
- Raw byte-level encoding detection (`ArrayBuffer` + `TextDecoder`)
- Drag-and-drop `.srt`/`.vtt`, inspect per-cue diagnostics, and download clean UTF-8 (no BOM) or JSON report in one click

---

## Running Tests

```bash
python -X utf8 -B test_srt_fixer.py
```

Covers UTF-8 BOM stripping, UTF-16 LE/BE, Windows-1252, GBK, overlap truncation, inverted duration clamping, out-of-order sorting, SRT &harr; VTT conversion, CLI end-to-end JSON reporting, and zero `.pyc` bytecode generation.

---

## License

MIT License. See [LICENSE](LICENSE).

---

Looking for 100% offline CPU speech-to-subtitle + LGPL burn-in without subscriptions? Download [ClipSub Global on Microsoft Store](https://apps.microsoft.com/detail/9N0BL2K4B68S) (Free Download · 3 Full Trials · Official Signed Windows App), install directly from the official Windows Store source via `winget install 9N0BL2K4B68S -s msstore`, or visit [clipsub-global.pages.dev](https://clipsub-global.pages.dev).
