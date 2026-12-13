"""Tests for the crosswitness corrector.

The fixtures are real output from a 1m35s Chinese talking-head video: a whisper
transcript and an OCR of the creator's burned-in subtitles. They are kept
verbatim, errors included, because the errors are what the module exists to
handle.
"""

import json
from pathlib import Path

import pytest

from crosswitness.correct import (
    apply_map,
    build_term_map,
    collect_pairs,
    correct_transcript,
    extend_pair,
    looks_like_subtitle,
    normalise,
    parse_asr,
    parse_subs,
)

FIX = Path(__file__).parent / "fixtures"


# --------------------------------------------------------------------- parsing


def test_parse_asr_reads_stamps_and_infers_end():
    segs = parse_asr(FIX / "asr.txt")
    assert len(segs) == 3
    assert segs[0]["start"] == 0
    assert segs[1]["start"] == 45
    assert segs[2]["start"] == 87
    # last segment gets a synthetic 30s tail
    assert segs[-1]["end"] == 87 + 30
    # ends chain to the next start
    assert segs[0]["end"] == segs[1]["start"]


def test_parse_subs_skips_comments_and_handles_ranges():
    cues = parse_subs(FIX / "subtitle_ocr.txt")
    assert len(cues) == 48
    assert cues[0]["start"] == 0
    assert cues[0]["text"].startswith("在当下")
    # no cue may have zero duration
    assert all(c["end"] > c["start"] for c in cues)


def test_normalise_strips_punctuation_only():
    assert normalise("你好，世界！abc 123") == "你好世界abc123"
    # latin letters and digits survive: they carry term meaning (AI, 5G, 2027)
    assert normalise("AI数字5G") == "AI数字5G"


# ------------------------------------------------------------------- alignment


def test_extend_pair_turns_single_char_into_safe_phrase():
    # 一 -> 义 alone is dangerous; grown leftward it becomes 一体 -> 义体
    a, b = extend_pair("一体", "义体", 0, 1, 0, 1, maxlen=4)
    assert (a, b) == ("一体", "义体")


def test_extend_pair_stops_at_maxlen():
    a, b = extend_pair("aaaaaa", "bbbbbb", 0, 1, 0, 1, maxlen=4)
    assert len(a) == 1  # nothing agrees on either side, so no growth


def test_collect_pairs_finds_the_known_evasion():
    pairs, samples = collect_pairs(parse_asr(FIX / "asr.txt"), parse_subs(FIX / "subtitle_ocr.txt"))
    assert pairs  # non-empty
    # the creator wrote hg where the narrator said 合规 - twice
    assert pairs[("合规", "hg")] == 2
    assert len(samples) > 0
    assert all({"t", "asr", "sub"} <= set(s) for s in samples)


# ------------------------------------------------------------------- term map


def test_build_term_map_keeps_repeated_substitution():
    term_map = build_term_map({("合规", "hg"): 2, ("刀下", "当下"): 1}, min_count=2)
    assert term_map == {"合规": {"to": "hg", "count": 2}}


def test_build_term_map_drops_single_occurrence():
    # a substitution seen once may be an OCR artefact - refuse to trust it
    assert build_term_map({("刀下", "当下"): 1}, min_count=2) == {}


def test_build_term_map_never_touches_pronouns():
    got = build_term_map({("它们", "他们"): 9}, min_count=2)
    assert got == {}, "swapping pronouns silently changes meaning"


def test_build_term_map_drops_shadowed_shorter_source():
    # 规 is contained in the more frequent 合规, so its own mapping is dropped
    got = build_term_map({("合规", "hg"): 3, ("规", "X"): 2}, min_count=2)
    assert "规" not in got
    assert got["合规"]["to"] == "hg"


def test_apply_map_is_longest_key_first():
    term_map = {"合规": {"to": "hg", "count": 2}, "规": {"to": "X", "count": 2}}
    out, hits = apply_map("资产怎么合规过冬", term_map)
    assert out == "资产怎么hg过冬"
    assert ("合规", "hg") in hits


# --------------------------------------------------------------------- gating


def test_looks_like_subtitle_accepts_real_subtitles():
    ok, why = looks_like_subtitle(parse_subs(FIX / "subtitle_ocr.txt"))
    assert ok, why


def test_looks_like_subtitle_rejects_game_hud():
    hud = [
        {"start": i, "end": i + 1, "text": "HP 8308/9999 | 12% | ATK+45 >>"}
        for i in range(10)
    ]
    ok, why = looks_like_subtitle(hud)
    assert not ok
    assert "UI" in why or "symbols" in why


def test_looks_like_subtitle_rejects_too_few_cues():
    ok, why = looks_like_subtitle([{"start": 0, "end": 1, "text": "只有一句"}])
    assert not ok
    assert "cues" in why


# ----------------------------------------------------------------- end to end


def test_correct_transcript_writes_all_outputs(tmp_path):
    res = correct_transcript(
        FIX / "asr.txt", FIX / "subtitle_ocr.txt", tmp_path, write=True
    )
    assert res["ok"], res["reason"]
    assert res["asr_segments"] == 3
    assert res["cues"] == 48
    assert res["term_map"] == {"合规": {"to": "hg", "count": 2}}
    assert res["replacements"] == 1

    for name in ("transcript-corrected.txt", "transcript-subtitle.txt", "term-map.json", "05-diff.md"):
        assert (tmp_path / name).exists(), name

    corrected = (tmp_path / "transcript-corrected.txt").read_text(encoding="utf-8")
    assert "资产怎么hg过冬" in corrected

    # oversized cues must be flagged, not deleted - they carry the citations
    subtitles = (tmp_path / "transcript-subtitle.txt").read_text(encoding="utf-8")
    assert "未经 ASR" in subtitles

    tm = json.loads((tmp_path / "term-map.json").read_text(encoding="utf-8"))
    assert tm["terms"] == res["term_map"]
    # rejected observations are preserved for audit
    assert len(tm["samples"]) > 0


def test_correct_transcript_refuses_silent_video(tmp_path):
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    res = correct_transcript(tmp_path / "empty.txt", FIX / "subtitle_ocr.txt", tmp_path)
    assert not res["ok"]
    assert res["term_map"] == {}


def test_correct_transcript_is_deterministic(tmp_path):
    a = correct_transcript(FIX / "asr.txt", FIX / "subtitle_ocr.txt", tmp_path / "a")
    b = correct_transcript(FIX / "asr.txt", FIX / "subtitle_ocr.txt", tmp_path / "b")
    assert a["term_map"] == b["term_map"]
    assert a["replacements"] == b["replacements"]
