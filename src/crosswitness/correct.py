"""Correct an ASR transcript using the creator's burned-in subtitles.

Why this exists
---------------
Most video-to-text pipelines run speech recognition and hand you the result.
For Chinese short-form video that is a bad deal: homophone errors are frequent,
proper nouns are destroyed, and the listener has no way to know which line is
wrong.

Creators who write their videos often burn their own subtitles onto the frame.
Those glyphs were typed by a human who knew what he meant. Read them, and you
have a far better source than any ASR.

But subtitles are not a drop-in replacement either:

* they are cut into 10-20 character cues, which destroys sentence structure;
* creators deliberately mangle words to dodge platform review
  (``合规`` becomes ``hg``, ``企查查`` becomes ``q查查``);
* OCR of a burned-in frame also picks up graphics text and citations.

So neither source is authoritative. The approach here is to treat them as two
witnesses and record the disagreement instead of hiding it:

1. align each ASR paragraph with the subtitle cues overlapping its time range
2. segment both sides into words (jieba), then diff word sequences
3. collect short substitutions that recur
4. apply the frequent ones to the whole transcript
5. emit the term map and a per-line diff so the reader can audit every edit

Sentence structure comes from ASR (it segments by pause, not by screen width),
names and terms come from the subtitles, and every substitution is traceable.

Quick start
-----------
>>> from crosswitness.correct import correct_transcript
>>> result = correct_transcript("digest/transcript.txt", "digest/subtitle_ocr.txt")
>>> result["term_map"]
{'合规': {'to': 'hg', 'count': 2}}

Inputs are the raw ASR file (``[MM:SS] text`` per line) and the subtitle OCR
file (``[MM:SS - MM:SS] text`` per line). Both formats are produced by
``ocr_subtitle.py`` / ``transcribe.py`` in the full tool; this module has no
dependency on them - it only needs the two text files.
"""

from __future__ import annotations

import difflib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Iterable, Sequence

__all__ = [
    "parse_asr",
    "parse_subs",
    "normalise",
    "collect_pairs",
    "build_term_map",
    "apply_map",
    "looks_like_subtitle",
    "extract_citations",
    "correct_transcript",
]

ASR_RE = re.compile(r"^\[(\d+):(\d+)\]\s*(.+)$")
SUB_RE = re.compile(r"^\[(\d+):(\d+)(?:\s*-\s*(\d+):(\d+))?\]\s*(.+)$")

MMSS_TEMPLATE = "%02d:%02d"

# Function words whose substitution would silently change meaning. Subtitles
# legitimately switch 他们/它们 depending on what the narrator meant, so a
# global swap of these cannot be trusted.
BLOCK = {
    "他们", "她们", "它们", "我们", "你们", "咱们",
    "这个", "那个", "这些", "那些", "什么", "自己",
}

# Symbols that appear in HUDs, tables and UI overlays but almost never in
# narration subtitles.
JUNK_CHARS = set("/&%:°×·•|*#@~^")

CITE_TITLE = re.compile(r"《([^《》]{2,30})》")
CITE_YEAR = re.compile(r"[（(](\d{4})")
CITE_CLEAN = re.compile(r"^[（(]\d{4}[^）)]*[）)]\s*[·・:：]?\s*")


# --------------------------------------------------------------------- parsing


def _mmss(minutes: str, seconds: str) -> int:
    return int(minutes) * 60 + int(seconds)


def fmt(t: int) -> str:
    """Seconds -> ``MM:SS``."""
    return MMSS_TEMPLATE % (t // 60, t % 60)


def parse_asr(path: str | Path) -> list[dict]:
    """Read an ASR transcript: ``[MM:SS] text`` per line.

    Returns dicts with ``start``/``end``/``text``. ASR files usually carry only
    a start stamp, so each segment is given the next segment's start as its end
    (and +30s for the last one) - enough for time-range alignment.
    """
    segs: list[dict] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = ASR_RE.match(line.strip())
        if m:
            segs.append({"start": _mmss(m.group(1), m.group(2)), "text": m.group(3).strip()})
    for i, s in enumerate(segs):
        s["end"] = segs[i + 1]["start"] if i + 1 < len(segs) else s["start"] + 30
    return segs


def parse_subs(path: str | Path) -> list[dict]:
    """Read subtitle OCR output: ``[MM:SS - MM:SS] text`` per line.

    Lines starting with ``#`` are comments and are skipped, which is how the
    OCR writer records its own header.
    """
    cues: list[dict] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            continue
        m = SUB_RE.match(line.strip())
        if not m:
            continue
        start = _mmss(m.group(1), m.group(2))
        end = _mmss(m.group(3), m.group(4)) if m.group(3) else start + 2
        cues.append({"start": start, "end": max(end, start + 1), "text": m.group(5).strip()})
    return cues


# ------------------------------------------------------------------- alignment


def normalise(s: str) -> str:
    """Keep only CJK, latin letters and digits; drop punctuation and spaces.

    Differences in punctuation between ASR and subtitles are noise - every
    ASR engine punctuates differently - so they must not enter the diff.
    """
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", s)


def extend_pair(
    asr_text: str, sub_text: str, i1: int, i2: int, j1: int, j2: int, maxlen: int = 4
) -> tuple[str, str]:
    """Grow a differing span outward while both sides still agree.

    A bare one-character substitution is dangerous: mapping ``一``->``义`` turns
    every 一个 / 一样 / 第一 into nonsense. Extending into the agreeing context
    turns it into a safe phrase - ``一(体)``->``义(体)``, ``叶(之城)``->``夜(之城)``,
    ``荒板(学院)``->``荒坂(学院)``.
    """
    a = asr_text[i1:i2]
    b = sub_text[j1:j2]
    while len(a) < maxlen and i1 > 0 and j1 > 0 and asr_text[i1 - 1] == sub_text[j1 - 1]:
        i1 -= 1
        j1 -= 1
        a = asr_text[i1] + a
        b = sub_text[j1] + b
    while (
        len(a) < maxlen
        and i2 < len(asr_text)
        and j2 < len(sub_text)
        and asr_text[i2] == sub_text[j2]
    ):
        a = a + asr_text[i2]
        b = b + sub_text[j2]
        i2 += 1
        j2 += 1
    return a, b


def collect_pairs(
    asr_segs: Sequence[dict], cues: Sequence[dict], max_samples: int = 200
) -> tuple[Counter, list[dict]]:
    """Find word-level substitutions between the two witnesses.

    Character-level diffing yields single-character replacements which cannot be
    applied safely, so both sides are segmented into words first. The diff then
    lines up on whole terms: ``一体``->``义体``, ``叶之城``->``夜之城``.

    Cues are assigned to an ASR segment by time overlap, so one segment may draw
    several cues. Returns a Counter of ``(asr_phrase, subtitle_phrase)`` and a
    sample list for auditing.
    """
    import jieba  # imported lazily: not needed for parsing-only use

    pairs: Counter = Counter()
    samples: list[dict] = []
    ci = 0
    for seg in asr_segs:
        lo, hi = seg["start"] - 1, seg["end"] + 1
        while ci < len(cues) and cues[ci]["end"] < lo:
            ci += 1
        bucket = []
        j = ci
        while j < len(cues) and cues[j]["start"] <= hi:
            bucket.append(cues[j]["text"])
            j += 1
        if not bucket:
            continue
        sub_text = normalise("".join(bucket))
        asr_text = normalise(seg["text"])
        if not sub_text or not asr_text:
            continue
        a_words = list(jieba.cut(asr_text))
        b_words = list(jieba.cut(sub_text))
        sm = difflib.SequenceMatcher(None, a_words, b_words, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag != "replace":
                continue
            a = "".join(a_words[i1:i2])
            b = "".join(b_words[j1:j2])
            if len(a) < 2 or len(b) < 2 or a == b or len(a) > 8 or len(b) > 8:
                continue
            pairs[(a, b)] += 1
            if len(samples) < max_samples:
                samples.append({"t": seg["start"], "asr": a, "sub": b})
    return pairs, samples


def build_term_map(pairs: Counter | dict, min_count: int = 2) -> dict:
    """Keep substitutions that recur; drop those shadowed by a longer mapping.

    ``min_count=2`` is deliberate: a substitution seen once may be an OCR
    artefact, so only patterns that repeat are trusted. The consequence is that
    a short video will produce a very small map - that is the honest outcome,
    and the per-line diff is emitted so unrepeated fixes stay visible.
    """
    # accept a plain dict too - callers building a map by hand shouldn't have to
    # know that the pipeline itself uses a Counter
    best: dict[str, tuple[str, int]] = {}
    for (a, b), n in Counter(pairs).most_common():
        if n < min_count or a in best:
            continue
        best[a] = (b, n)

    final: dict[str, dict] = {}
    for a, (b, n) in best.items():
        if a in BLOCK or b in BLOCK:
            continue
        shadowed = any(a != x and a in x and n <= m for x, (y, m) in best.items())
        if not shadowed:
            final[a] = {"to": b, "count": n}
    return final


def apply_map(text: str, term_map: dict) -> tuple[str, list[tuple[str, str]]]:
    """Apply a term map longest-key-first and report every hit.

    Longest-first matters: with both ``合规``->``hg`` and ``规``->``X`` in the map,
    applying the short one first would corrupt the longer match.
    """
    hits: list[tuple[str, str]] = []
    out = text
    for a, info in sorted(term_map.items(), key=lambda kv: -len(kv[0])):
        if a in out:
            out = out.replace(a, info["to"])
            hits.append((a, info["to"]))
    return out, hits


# ------------------------------------------------------------------- sanity


def looks_like_subtitle(cues: Sequence[dict], min_cues: int = 5) -> tuple[bool, str]:
    """Decide whether the OCR output is really burned-in subtitles.

    Game footage, screen recordings and slides carry plenty of text that is not
    a subtitle: HUD numbers, labels, tables. Feeding that in as "the correct
    text" would silently corrupt the transcript, so gate on simple statistics -
    subtitles are prose: few digits, few symbols, moderate line length.
    """
    texts = [c["text"] for c in cues if c["text"].strip()]
    if len(texts) < min_cues:
        return False, f"only {len(texts)} cues"

    def junk_ratio(s: str) -> float:
        return sum(1 for ch in s if ch.isdigit() or ch in JUNK_CHARS) / max(len(s), 1)

    junk = sum(junk_ratio(t) for t in texts) / len(texts)
    avg_len = sum(len(t) for t in texts) / len(texts)
    if junk > 0.18:
        return False, f"digits/symbols {junk * 100:.0f}% - looks like UI, not subtitles"
    if avg_len > 80:
        return False, f"average cue {avg_len:.0f} chars - too long for subtitles"
    return True, f"digits {junk * 100:.0f}%, average {avg_len:.0f} chars"


# ------------------------------------------------------------------ citations


def extract_citations(cues: Sequence[dict], stop_tokens: Iterable[str] = ("《",)) -> list[dict]:
    """Pull on-screen bibliography cards out of oversized cues.

    Essay-style creators burn a card per source: ``《书名》（年份）· 核心概念``.
    OCR swallows the card together with the subtitle line, which is exactly why
    that cue is oversized - and the payload is precisely the bibliography a
    reader wants.

    ``stop_tokens`` trims trailing overlay text (the video's own title, watermarks)
    that OCR appended to the card. Pass the channel title if you know it; the
    default only strips leading noise.
    """
    hits: list[dict] = []
    seen: set[str] = set()
    for c in cues:
        t = c["text"]
        if "《" not in t:
            continue
        for m in CITE_TITLE.finditer(t):
            title = m.group(1).strip()
            if not title or title in seen:
                continue
            seen.add(title)
            tail = t[m.end() : m.end() + 20]
            ym = CITE_YEAR.search(tail) or CITE_YEAR.search(t)
            year = ym.group(1) if ym else ""
            concept = CITE_CLEAN.sub("", tail).strip(" ·，。、）)")
            for tok in stop_tokens:
                if tok and tok in concept:
                    concept = concept.split(tok)[0]
            hits.append(
                {"time": fmt(c["start"]), "title": title, "year": year, "concept": concept[:40]}
            )
    return hits


# ----------------------------------------------------------------- top level


def correct_transcript(
    asr_path: str | Path,
    sub_path: str | Path,
    out_dir: str | Path | None = None,
    min_count: int = 2,
    write: bool = True,
) -> dict:
    """Full pipeline: read both witnesses, learn the term map, write outputs.

    Writes (when ``write`` is true):

    ``transcript-corrected.txt``
        ASR sentences with learned substitutions applied, ``[MM:SS]``-stamped.
    ``transcript-subtitle.txt``
        The subtitle cues verbatim, with oversized cues flagged ``⚠``.
    ``term-map.json``
        ``{"terms": ..., "samples": ...}`` - the substitutions kept and the raw
        pairs observed, including the ones rejected.
    ``05-diff.md``
        Per-line before/after for the first 60 edits, plus the term table.
    ``citations.md``
        Bibliography cards found in the frames.

    Returns a dict with counts and the term map, so callers can log or assert
    without re-reading files.
    """
    asr_path, sub_path = Path(asr_path), Path(sub_path)
    out = Path(out_dir) if out_dir else asr_path.parent
    asr = parse_asr(asr_path)
    cues = parse_subs(sub_path)

    ok, why = looks_like_subtitle(cues)
    if not ok:
        return {
            "ok": False,
            "reason": why,
            "asr_segments": len(asr),
            "cues": len(cues),
            "term_map": {},
            "replacements": 0,
        }

    total_chars = sum(len(s["text"]) for s in asr)
    if total_chars < 40:
        return {
            "ok": False,
            "reason": f"ASR has almost no content ({total_chars} chars) - maybe no speech",
            "asr_segments": len(asr),
            "cues": len(cues),
            "term_map": {},
            "replacements": 0,
        }

    pairs, samples = collect_pairs(asr, cues)
    term_map = build_term_map(pairs, min_count=min_count)

    corrected_lines = ["# transcript (ASR corrected by burned-in subtitles)"]
    total_hits = 0
    per_line_hits: list[dict] = []
    for seg in asr:
        new, hits = apply_map(seg["text"], term_map)
        total_hits += len(hits)
        if hits:
            per_line_hits.append(
                {"t": fmt(seg["start"]), "before": seg["text"], "after": new, "hits": hits}
            )
        corrected_lines.append(f"[{fmt(seg['start'])}] {new}")

    sub_lines = [
        "# 字幕原文（作者烧录，未经 ASR）",
        "# 行尾带 ⚠ 的表示该条过长，通常混入了画面上的文献卡片或图形文字",
    ]
    n_flag = 0
    for c in cues:
        t = c["text"]
        mark = ""
        if len(t) > 50:
            mark = f"  ⚠[{len(t)}字·疑似画面文字]"
            n_flag += 1
        sub_lines.append(f"[{fmt(c['start'])} - {fmt(c['end'])}] {t}{mark}")

    if write:
        out.mkdir(parents=True, exist_ok=True)
        (out / "transcript-corrected.txt").write_text(
            "\n".join(corrected_lines) + "\n", encoding="utf-8"
        )
        (out / "transcript-subtitle.txt").write_text("\n".join(sub_lines) + "\n", encoding="utf-8")
        (out / "term-map.json").write_text(
            json.dumps({"terms": term_map, "samples": samples[:120]}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )

        cites = extract_citations(cues)
        if cites:
            md = [
                "# 视频中出现的文献引用",
                "",
                "从画面卡片 OCR 提取，作者自己标注的出处。讨论时可直接引用核对。",
                "",
                "| 时间 | 文献 | 年份 | 核心概念 |",
                "|---|---|---|---|",
            ]
            for c in cites:
                md.append(f"| {c['time']} | 《{c['title']}》 | {c['year'] or '—'} | {c['concept'] or '—'} |")
            (out / "citations.md").write_text("\n".join(md) + "\n", encoding="utf-8")

        md = [
            "# 05 — 字幕校正记录\n",
            "来源：作者的烧录字幕（`subtitle_ocr.txt`）比对 whisper 转写，按时间对齐后学习术语映射。\n",
            f"- ASR 段落：{len(asr)}",
            f"- 字幕条：{len(cues)}",
            f"- 学到的术语：{len(term_map)} 条",
            f"- 实际替换：{total_hits} 处\n",
            "## 术语映射表\n",
            "| ASR 听成 | 实际 | 出现次数 |",
            "|---|---|---|",
        ]
        for a, info in sorted(term_map.items(), key=lambda kv: -kv[1]["count"]):
            md.append(f"| {a} | **{info['to']}** | {info['count']} |")
        md.append("\n## 逐段校正（前 60 条）\n")
        for h in per_line_hits[:60]:
            md.append(f"### [{h['t']}]")
            md.append(f"- 原：{h['before']}")
            md.append(f"- 改：{h['after']}")
            md.append("")
        (out / "05-diff.md").write_text("\n".join(md), encoding="utf-8")

    return {
        "ok": True,
        "reason": why,
        "asr_segments": len(asr),
        "cues": len(cues),
        "candidates": len(pairs),
        "term_map": term_map,
        "replacements": total_hits,
        "flagged_cues": n_flag,
        "samples": samples,
    }


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 3:
        raise SystemExit("usage: python -m crosswitness.correct ASR.txt SUBTITLE_OCR.txt [OUT_DIR]")
    res = correct_transcript(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    print(json.dumps({k: v for k, v in res.items() if k != "samples"}, ensure_ascii=False, indent=1))
