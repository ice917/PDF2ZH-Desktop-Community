# -*- coding: utf-8 -*-
"""term_candidates.py — 篇级术语候选抽取(纯规则, 不联网, 不调模型)

为什么需要它: verify.py 的 V5/V7 只能查"术语表里已经有的词"。全局术语表
(server/glossary/terms.csv) 跟具体论文常常零交集, 于是 V5/V7 报 0 是**空转**,
不能当成"术语都对"的证据。要复核术语, 上游必须先有一张**篇级**术语表。

这里只出候选, 不做决定:
  单语侧  段覆盖 + 词频 + 结构信号(连字符/标题式大写/缩略语) - 停用词与泛词
  双语侧  只在给了 --dst 时启用
          a) 括注  `中文（English）` / `English（中文）`       -> 高置信线索
          b) 共现  候选所在源段 -> 译段 2-6 字中文片段的段覆盖率 -> 统计线索
  缺位    只对有线索的候选判: 某源段对应的译文里一个线索写法都没有 -> 缺位段。
          没有线索的候选标 "-", 不猜。宁可少报, 也不制造"看起来完整"的假表。

产物(默认 server/translated/review/terms_<篇名>/):
  candidates.md    人看: 一张表(英文/段数/首见/线索/缺位/上下文)
  candidates.json  机读: 下一步生成人审表(terms.md)与注入翻译用

用法:
  python tools/term_candidates.py inbox/egophys2026.txt --dst out/egophys2026.api.txt
  python tools/term_candidates.py inbox/egophys2026.txt --gold C:/tmp/egophys_terms.csv
"""
import argparse
import collections
import datetime
import io
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import translate_batch as T                          # noqa: E402
import verify as V                                   # noqa: E402

REVIEW_DIR = os.path.join(T.PROJ, "server", "translated", "review")
MAX_N = 4                    # 最长 4 词短语
MIN_SEG = 40                 # 太短的段(标题行/页码/作者行)不参与统计
MIN_SEGS = 2                 # 单字: 出现在 >=2 个段才算术语
MULTI_MIN_SEGS = 3           # 多词短语: 2 个段的统计太不稳定, 至少 3 段
TOP_N = 60                   # 候选上限: 人审表一屏能扫完的量级
SINGLE_QUOTA = 20            # 单字候选配额(其余名额留给多词短语)

# 停用词: 出现即割断 n-gram, 单字候选直接出局
STOP = set("""
a an the of in on at to for from by with without and or but nor as than then
is are was were be been being am do does did done have has had having
can could may might will would shall should must
this that these those it its they them their there here we our us you your he she his her
not no yes also thus therefore however moreover furthermore hence instead rather
while when where which who whom whose what why how whether if because since although though
all any both each more most other some such very only even just well about above across
after again against along among around before below beside between beyond down during
further into near off once out over per same still through up upon via within
et al eg ie etc vs
using used use based proposes propose proposed present presents presented show shows shown
results result experiment experiments figure fig table tab section sec equation eq appendix
one two three four five six first second third
single multiple several various different novel entire full whole typical standard general specific
new large small high low main key important recent current existing previous
""".split())

# 泛词: 可以当术语**尾词**(deformable object / spring stiffness field / egocentric video),
# 但不能单独成候选, 也不能出现在短语中间
WEAK = set("""
model models method methods approach approaches framework frameworks
network networks system systems module modules mechanism mechanisms
field fields function functions parameter parameters
dataset datasets data object objects scene scenes image images video videos
task tasks result results process processes distribution distributions
setting settings study studies work works paper
feature features loss losses map maps score scores layer layers
""".split())

TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9'’\-]*(?![A-Za-z0-9])")
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
ACRONYM = re.compile(r"^[A-Z]{2,6}[0-9]*$")
ZH_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")
# 参考文献段的旁证: 一条文献里常同时出现两个以上; 只出现一个的正文段不会被误伤
BIB_MARK = ("proceedings", "conference on", "arxiv preprint", "doi.org",
            "springer", "pages ", "ieee", "cvpr", "neurips", "iccv", "eccv")
# 中文片段里出现这些就当噪声(虚词/高频动词); 不用单字全表, 免得把「可变形物体」也砍掉
ZH_BAD = tuple("""
的 了 在 是 和 与 我们 本文 因此 由于 对于 以及 但是 如果 因为 所以 通过 进行
采用 使用 利用 可以 可能 这些 那些 其中 此外 同时 然而 并且 而且 已经 一个 每个
这个 那个 其 该 把 被 从 向 到 中 上 下 内 外 前 后
""".split())


# ------------------------------------------------------------------ 读与切
def load_blocks(path):
    return V.load_blocks(path)


def _looks_bib(text):
    """参考文献条目 + 作者/单位这类没有句读的短行, 都不参与术语统计。"""
    if V._is_bib(text):
        return True
    low = text.lower()
    if "arxiv preprint" in low or "proceedings of" in low:
        return True
    if sum(1 for m in BIB_MARK if m in low) >= 2:
        return True
    if len(text) < 80 and not re.search(r"[.!?。]", text):
        return True
    return False


def iter_segments(blocks):
    """只保留有统计价值的段: 非空、够长、不是参考文献条目。"""
    for k in sorted(blocks):
        text = blocks[k]
        if len(text) < MIN_SEG or _looks_bib(text):
            continue
        yield k, text


def _sentences(text):
    return [s for s in SENT_SPLIT.split(text) if s.strip()]


def _key(tokens):
    return " ".join(w.lower() for w in tokens)


def _accept(tokens):
    """这个 n-gram 是否值得统计。"""
    if any(len(w) == 1 for w in tokens):
        return False              # 公式下标(k_{e,t} 拆出来的 e / t)不是词
    if len(tokens) == 1:
        w = tokens[0]
        if ACRONYM.match(w):
            return True
        wl = w.lower()
        return len(wl) >= 4 and wl not in STOP and wl not in WEAK
    for i, w in enumerate(tokens):
        wl = w.lower()
        if wl in STOP:
            return False
        if wl in WEAK and i != len(tokens) - 1:
            return False
    return True


# ------------------------------------------------------------------ 单语候选
def collect(blocks):
    """-> [候选 dict], 已排序裁剪。"""
    freq = collections.Counter()
    segs = collections.defaultdict(set)
    forms = collections.defaultdict(collections.Counter)

    for k, text in iter_segments(blocks):
        for sent in _sentences(text):
            toks = TOKEN_RE.findall(sent)
            for n in range(1, MAX_N + 1):
                for i in range(len(toks) - n + 1):
                    tg = toks[i:i + n]
                    if not _accept(tg):
                        continue
                    key = V._norm_en(_key(tg))     # point cloud / point clouds 合并统计
                    freq[key] += 1
                    segs[key].add(k)
                    forms[key][" ".join(tg)] += 1

    items = []
    for key, nfreq in freq.items():
        nseg = len(segs[key])
        multi = len(key.split()) > 1
        if nseg < (MULTI_MIN_SEGS if multi else MIN_SEGS):
            continue
        if len(key.split()) == 1 and nfreq < 3:
            continue
        form = forms[key].most_common(1)[0][0]
        items.append({
            "en": form,
            "key": key,
            "tokens": key.split(),
            "segs": sorted(segs[key]),
            "freq": nfreq,
            "score": _score(key, key.split(), nseg, nfreq, forms[key], min(segs[key])),
        })

    items = _prune(items)
    items.sort(key=lambda it: (-it["score"], -it["freq"], it["en"]))
    # 单字候选大多是术语的成分(physical/stiffness), 给它们单独配额,
    # 否则高频泛词会把 gaussian splatting / real-to-sim 这类真术语挤出榜单。
    # 连字符词(real-to-sim)算短语, 不占单字配额。
    single = [it for it in items if not _is_phrase(it)][:SINGLE_QUOTA]
    multi = [it for it in items if _is_phrase(it)][:TOP_N - SINGLE_QUOTA]
    out = single + multi
    out.sort(key=lambda it: (-it["score"], -it["freq"], it["en"]))
    return out


def _is_phrase(it):
    return len(it["tokens"]) > 1 or "-" in it["key"]


def _score(key, tokens, nseg, nfreq, form_counter, first_seg):
    """段覆盖做对数压缩: 否则 physical 这种 30 段的泛词会把真术语全挤出去。
    词数/连字符/标题式大写给加成 —— 术语的标志是多词、稳定写法, 不是高频。
    """
    bonus = 0.0
    if "-" in key:
        bonus += 4.0
    if len(tokens) >= 2:
        bonus += 5.0
    if first_seg <= 10:              # 标题/摘要/关键词里出现的, 多半是作者自己定义的术语
        bonus += 4.0
    tot = sum(form_counter.values()) or 1
    title = sum(c for f, c in form_counter.items()
                if all(w[:1].isupper() for w in f.split())) / float(tot)
    if title >= 0.5:
        bonus += 4.0
    cap_first = sum(c for f, c in form_counter.items() if f[:1].isupper()) / float(tot)
    if cap_first >= 0.6:             # Gaussian splatting: 首词多数大写, 也说明是专名
        bonus += 2.0
    if len(tokens) == 1 and ACRONYM.match(form_counter.most_common(1)[0][0]):
        bonus += 3.0
    if len(tokens) == 1 and len(tokens[0]) <= 5:
        bonus -= 3.0
    if len(tokens) >= 2 and tokens[-1] in WEAK:
        bonus -= 1.5
    return 6.0 * math.log1p(nseg) + 1.5 * math.log1p(nfreq) + bonus


def _prune(items):
    """长串覆盖了短串的段集, 就丢掉短串(spring stiffness field 吃掉 spring stiffness)。"""
    kept = []
    for it in sorted(items, key=lambda x: (-len(x["tokens"]), -x["score"])):
        covered = False
        for o in kept:
            if len(o["tokens"]) <= len(it["tokens"]):
                continue
            if not _is_subseq(it["tokens"], o["tokens"]):
                continue
            if o["score"] < it["score"]:
                continue          # 长串并没有更好, 别让剪枝把排名剪低了
            if len(set(it["segs"]) & set(o["segs"])) >= 0.8 * len(it["segs"]):
                covered = True
                break
        if not covered:
            kept.append(it)
    return kept


def _is_subseq(short, long):
    n = len(short)
    return any(long[i:i + n] == short for i in range(len(long) - n + 1))


# ------------------------------------------------------------------ 双语线索
def annot_hints(dst):
    """{归一化英文: {中文: set(段)}}; 只收括注, 口径尽量跟 verify.V7 一致。"""
    out = collections.defaultdict(lambda: collections.defaultdict(set))
    for k, t in dst.items():
        for m in V.ANNOT_ZH_EN.finditer(t):
            _add_annot(out, m.group(2), m.group(1), k)
        for m in V.ANNOT_EN_ZH.finditer(t):
            _add_annot(out, m.group(1), m.group(2), k)
    return out


def _add_annot(out, en, zh, seg):
    zh = (zh or "").strip()
    if 2 <= len(zh) <= V.ANNOT_ZH_MAX and _zh_ok(zh):
        out[V._norm_en(en)][zh].add(seg)


def _zh_ok(s):
    return not any(b in s for b in ZH_BAD)


def _grams(text):
    out = set()
    for run in ZH_RUN.findall(text or ""):
        for n in range(2, 7):
            for i in range(len(run) - n + 1):
                g = run[i:i + n]
                if _zh_ok(g):
                    out.add(g)
    return out


def _gram_index(dst):
    idx = collections.defaultdict(set)
    for k, t in dst.items():
        for g in _grams(t):
            idx[g].add(k)
    return idx


def cooc_hints(cand_segs, idx, dst):
    """候选所在源段 -> 译段里 2-6 字片段的覆盖率。

    只看覆盖率会挑出「物理」「物体」这种全篇泛词, 所以再加一条纯度:
    该片段出现在候选段之外越少越可信。纯统计线索, 只当提示。
    """
    cand = set(cand_segs)
    pool = set()
    for k in cand:
        pool |= _grams(dst.get(k) or "")
    ranked = []
    for g in pool:
        all_segs = idx.get(g) or set()
        ss = all_segs & cand
        if not ss:
            continue
        cov = len(ss) / float(len(cand))
        pur = len(ss) / float(len(all_segs) or 1)
        if cov >= 0.75 and pur >= 0.5:
            ranked.append((cov, len(g), g))
    # 覆盖率都已过线, 此时优先更长的片段: 「长度偏差」比「长度偏」更像译名
    ranked.sort(key=lambda x: (x[1], x[0]), reverse=True)
    picked = []
    for cov, _, g in ranked:
        if any(g in o for o, _ in picked):      # 「以自我为」是「以自我为中心」的前缀, 丢掉
            continue
        picked.append((g, cov))
        if len(picked) >= 2:
            break
    return picked


def attach_hints(items, dst, ann):
    idx = _gram_index(dst)
    for it in items:
        hints = []
        for zh, ss in sorted(ann.get(V._norm_en(it["en"]), {}).items()):
            hints.append({"zh": zh, "src": "annot", "cov": len(ss) / float(len(it["segs"]))})
        if not hints:
            for zh, cov in cooc_hints(it["segs"], idx, dst):
                hints.append({"zh": zh, "src": "cooc", "cov": cov})
        it["hints"] = hints
        it["missing"] = _missing(it, dst)
    return items


def _missing(it, dst):
    """有线索才判缺位; 没线索返回 None(未知), 不冒充「没有问题」。

    译文保留了英文原词也不算缺位 —— 那是有意的做法, 只标在上下文里让人看。
    """
    if not it["hints"]:
        return None
    zhs = [h["zh"] for h in it["hints"]]
    rx = V._term_re(it["en"])
    out = []
    for k in it["segs"]:
        t = dst.get(k) or ""
        if not t:
            out.append(k)
        elif any(z in t for z in zhs):
            continue
        elif rx.search(t):
            continue
        else:
            out.append(k)
    return out


# ------------------------------------------------------------------ 输出
def context_of(it, blocks, width=70):
    k = it["segs"][0]
    text = blocks.get(k, "")
    m = V._term_re(it["en"]).search(text)
    pos = m.start() if m else 0
    a, b = max(0, pos - width // 2), min(len(text), pos + width)
    return "%s%s%s" % ("…" if a else "", text[a:b].replace("\n", " "), "…" if b < len(text) else "")


def write_out(outdir, payload, dst_path, items, blocks, gold):
    os.makedirs(outdir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    data = {
        "payload": payload,
        "dst": dst_path or "",
        "generated": stamp,
        "segments": len(blocks),
        "candidates": items,
    }
    with io.open(os.path.join(outdir, "candidates.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2))

    lines = [
        "# 术语候选 — %s" % os.path.basename(payload),
        "",
        "源: `%s`  " % payload,
        "译: `%s`  " % (dst_path or "(未给, 无双语线索)"),
        "生成: %s | 段 %d | 候选 %d" % (stamp, len(blocks), len(items)),
        "",
        "线索列: `括注` 来自译文自带的 `中文（English）`, 可信度较高; `共现` 是按段"
        "统计推断的, 只当提示, 必须人审。缺位列 `-` 表示**没有线索, 无法判断**, 不是「没问题」;"
        " 其余为「疑似缺位」, 只说明该段既没出现线索写法、也没保留英文原词, 需人审。",
        "",
        "| # | 英文 | 段数 | 次数 | 首见 | 译法线索 | 疑似缺位 | 上下文 |",
        "|---|------|------|------|------|----------|--------|--------|",
    ]
    for i, it in enumerate(items, 1):
        hints = "; ".join("%s(%s,%.0f%%)" % (h["zh"], h["src"], 100 * h["cov"])
                          for h in it["hints"]) or "-"
        miss = "-" if it["missing"] is None else (
            ",".join("#S%d" % k for k in it["missing"][:8]) or "无")
        lines.append("| %d | %s | %d | %d | #S%d | %s | %s | %s |" % (
            i, it["en"], len(it["segs"]), it["freq"], it["segs"][0],
            hints, miss, context_of(it, blocks).replace("|", "/")))
    if gold:
        lines += ["", "## 金标准召回", ""]
        for g in gold:
            hit = _match_gold(g, items)
            lines.append("- %s: %s" % (g, "命中 → %s" % hit if hit else "**未命中**"))
    with io.open(os.path.join(outdir, "candidates.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return os.path.join(outdir, "candidates.md")


def _match_gold(g, items):
    ge = V._norm_en(g)
    for it in items:
        ce = V._norm_en(it["en"])
        if ge in ce or ce in ge:
            return it["en"]
    return ""


def _safe_name(s):
    """目录名: Windows 不接受结尾空格/点, 另外把路径分隔符等换成下划线。"""
    s = re.sub(r'[<>:"/\\|?*]', "_", s or "").strip().rstrip(".")
    return s or "unnamed"


def load_gold(path):
    out = []
    if path and os.path.isfile(path):
        with io.open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("#") or "," not in line:
                    continue
                en = line.split(",")[0].strip()
                if en:
                    out.append(en)
    return out


def main():
    ap = argparse.ArgumentParser(description="篇级术语候选抽取(纯规则, 离线)")
    ap.add_argument("payload", help="inbox/<篇名>.txt (源载荷, #S 块)")
    ap.add_argument("--dst", default="", help="译稿(可选), 给了才算括注/共现线索与缺位")
    ap.add_argument("--gold", default="", help="金标准术语表(可选), 只做召回核对")
    ap.add_argument("--outdir", default="", help="产物目录, 默认 review/terms_<篇名>")
    ap.add_argument("--top", type=int, default=TOP_N, help="候选上限, 默认 %d" % TOP_N)
    args = ap.parse_args()

    if not os.path.isfile(args.payload):
        print("[输入错误] 找不到载荷: %s" % args.payload)
        return 2
    blocks = load_blocks(args.payload)
    if not blocks:
        print("[输入错误] 载荷里没有 #S 块: %s" % args.payload)
        return 2

    items = collect(blocks)[:args.top]
    dst_path = args.dst if args.dst and os.path.isfile(args.dst) else ""
    if args.dst and not dst_path:
        print("[提示] --dst 不存在, 按「无译文」处理: %s" % args.dst)
    dst = V.load_blocks(dst_path) if dst_path else {}
    if dst:
        items = attach_hints(items, dst, annot_hints(dst))

    name = _safe_name(os.path.splitext(os.path.basename(args.payload))[0])
    outdir = args.outdir or os.path.join(REVIEW_DIR, "terms_%s" % name)
    md = write_out(outdir, args.payload, dst_path, items, blocks, load_gold(args.gold))

    n_hint = sum(1 for it in items if it.get("hints"))
    n_miss = sum(1 for it in items if it.get("missing"))
    print("[term] %s: 段 %d, 候选 %d, 有线索 %d, 有缺位 %d"
          % (name, len(blocks), len(items), n_hint, n_miss))
    for it in items[:15]:
        h = it.get("hints") or []
        print("  %-32s 段%-3d 次%-3d %s" % (
            it["en"][:32], len(it["segs"]), it["freq"],
            "" if not h else " | ".join("%s(%s)" % (x["zh"], x["src"]) for x in h)))
    gold = load_gold(args.gold)
    if gold:
        hit = [g for g in gold if _match_gold(g, items)]
        print("[gold] %d/%d 命中" % (len(hit), len(gold)))
        for g in gold:
            if g not in hit:
                print("  未命中: %s" % g)
    print("[out] %s" % md)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
