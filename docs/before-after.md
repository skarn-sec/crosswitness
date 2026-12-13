# Before / after: what the two witnesses actually disagree on

Real data, one 1m35s Chinese talking-head video.
Names and links removed; the text is quoted because the disagreements are the point.

- **ASR** — what whisper-large-v3-turbo heard
- **Subtitle** — what the creator typed and burned onto the frame
- **Corrected** — what this module produced

---

## 1. The whole first sentence, side by side

**ASR**
> [00:00] 在刀下这个时间节点,你还以为boss直聘只是一个找工作的软件吗?其实对于做个接种并且懂一些趋势的人看来,它其实也是一张最真实的老板求生底牌和2027年碧坑稿前方向标。

**Subtitle**
> [00:00] 在当下这个时间节点
> [00:02] 一个找工作的软件吗
> [00:04] 懂一些趋势的人看来
> [00:06] 它其实也是一张最真实的老板
> [00:08] 求生底牌和2027年避坑搞钱风向标

**Corrected** (ASR sentence structure, subtitle vocabulary where the map is confident)
> [00:00] 在刀下这个时间节点,你还以为boss直聘只是一个找工作的软件吗?其实对于做个接种并且懂一些趋势的人看来,它其实也是一张最真实的老板求生底牌和2027年避坑搞钱风向标。

Read that carefully:

- `碧坑稿前` → `避坑搞钱` was fixed (the substitution recurred)
- `刀下` → `当下` was **not** fixed (it appeared once, and `min_count=2` refuses to
  trust a single occurrence)
- the subtitle has **no** `boss直聘` and no `其实对于做个接种` — the creator deleted
  a brand name and the ASR hallucinated a clause that was never spoken

So the corrected line is *closer* to correct, but it is not correct. That is the
honest state of the art here, and why every edit is written to `05-diff.md` for
a human to audit.

---

## 2. Substitution catalogue

Every row is a real pair found in the diff. The last column is whether the map
kept it (`min_count=2` only keeps repeats).

| ASR heard | Subtitle wrote | Kind | Kept? |
|---|---|---|---|
| 刀下 | 当下 | homophone | no (once) |
| 碧坑稿前方向标 | 避坑搞钱风向标 | run-together garble | **yes** |
| 做个接种 | *(nothing)* | ASR hallucination | n/a |
| 检查柵 | q查查 | homophone + creator evasion | no (once) |
| 客宿 | 客诉 | homophone | no |
| 政材 | 仲裁 | homophone | no |
| 进链断了 | 资金链断了 | dropped syllables | no |
| 速刷转前 | 粗放赚钱 | complete garble | no |
| 几片岛 | 急聘岗 | homophone | no |
| 生殖医道翻译 | 海外辅助生殖医疗翻译 | garble + dropped words | no |
| 办理教育师 | 伴侣交互师 | complete garble | no |
| 易定监护 | 意定监护 | homophone | no |
| 越挤 | 悦己 | homophone | no |
| 逼小巢 | 递小抄 | homophone | no |
| 搜就船 | 艘旧船 | homophone | no |
| **合规** | **hg** | creator evasion | **yes** (x2) |
| boss直聘 | *(deleted)* | brand removed | n/a |

Two things this table proves, and neither is obvious in advance:

### 2.1 ASR is wrong in almost every line, not in a few

16 of 18 rows are wrong, and several are total garble (`速刷转前` for
`粗放赚钱`, `办理教育师` for `伴侣交互师`). Whisper on Chinese talking-head audio
is not "mostly right with occasional slips" — it is confidently wrong at scale,
with no self-signal.

A typical transcript therefore reads fine while being unusable as a quotation.

### 2.2 The subtitle is not the spoken word either

`合规` → `hg` and `企查查` → `q查查` are the creator deliberately mangling text to
survive platform review. So the subtitle is:

- **more accurate** than ASR on homophones, because a human typed it;
- **less faithful** than ASR on sensitive vocabulary, because that human was
  dodging a filter.

Neither witness is authoritative. Any pipeline that picks one and pretends it is
the truth is wrong in a direction the reader cannot see.

---

## 3. Why the term map keeps so little

`term-map.json` from this video holds exactly one entry:

```json
{"terms": {"合规": {"to": "hg", "count": 2}}}
```

Not a bug. Concretely:

- `min_count=2` rejects anything seen once, and most errors are one-offs;
- `build_term_map` drops a pair when its source is contained in a longer, more
  frequent source;
- the pronoun blocklist refuses `他们`/`它们` style swaps that would corrupt meaning.

The rejected pairs are not thrown away — all 120 raw observations are written to
`term-map.json` under `samples`, and every applied edit goes to `05-diff.md`. On a
short video you should expect a **small map and a long sample list**; that
asymmetry is the design telling you the truth about how much it knows.

On a 23-minute video the same code produced a much richer map, because a longer
transcript gives substitutions room to recur.
