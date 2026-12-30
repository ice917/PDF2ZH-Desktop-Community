# -*- coding: utf-8 -*-
"""verify.py — 七条确定性校验(不调模型, 逐段可复现)

为什么是"确定性": 模型自己说"我译好了"没有任何信息量。能机器判的只有这些:
  V1 结构  段号集合与 `⋮` 分页标记必须和载荷一一对应(错位比漏译更危险)
  V2 符号  受保护片段(公式/变量/引用编号/分页标记)逐个回填, 不许剩 [[F_ 
  V3 数字  数字与 [n] 引用: 不漏、不幻觉(复用 adopt.diff_invariants 的台账口径)
  V4 完整  空段/截断段/错位带(复用 adopt.gap_defects/shift_bands), 长度比只做候补提示
  V5 术语  术语表里的词在源段出现 -> 对应中文必须在译文该段出现; 且不许一中对多
  V6 未译  长段中文过少、或成串英文残留(排掉受保护片段与参考文献段)
  V7 一致  同一术语在全文出现多种中文写法 -> 漂移(术语表第三列标 strict 才算硬失败)

V1/V2/V3/V4(空/截断/错位)/V5/V6 是硬门禁; V4 的长度比与 V7 默认都是**自查提示**,
不参与判定 —— 译名不唯一是学术翻译的常态, 不能一票否决; 只有术语表明确标 strict
的词(作者自造词/人工确认过的)才把漂移升为硬失败。

V7 的口径是"下限": 只认术语表给的译名 + 译文里 `中文（English）` / `English（中文）`
括注声明的对应, 不在译文里反向模糊搜索。所以它报出的漂移一定存在, 但它抓不到
"模型换了写法且从不括注"的情况。

产物: server/translated/review/verify_<篇名>_<时间戳>/{report.md, report.json, repair.json}
repair.json -> translate_batch.py --repair <此文件> 只重译有问题的段。
退出码: 0 全过; 1 有硬失败; 2 输入问题。
"""
import argparse
import datetime
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paper_rules as PR
import adopt as A                                    # noqa: E402
import seg_import as SI                              # noqa: E402
import translate_batch as T                          # noqa: E402

REVIEW_DIR = os.path.join(T.PROJ, "server", "translated", "review")
OUT_DIR = os.path.join(T.PROJ, "out")
RULES = ("V1", "V2", "V3", "V4", "V5", "V6", "V7")
EN_RUN_RE = re.compile(r"(?:\b[A-Za-z][A-Za-z\-']{1,}\b[\s,;:()\-]*){5,}")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_EN_W = r"[A-Za-z][A-Za-z0-9\-.]*"
# 括注里的英文: 至少两个字母, 排掉 (a)/(b)/(s) 这类公式标签与复数标记
ANNOT_ZH_EN = re.compile(r"(?<![\u4e00-\u9fff])([\u4e00-\u9fff]+)\s*[（(]\s*("
                         + _EN_W + r"(?:\s+" + _EN_W + r"){0,3})\s*[）)]")
ANNOT_EN_ZH = re.compile(r"(?<![A-Za-z])(" + _EN_W
                         + r"(?:\s+" + _EN_W + r"){0,3})\s*[（(]\s*([\u4e00-\u9fff]+)\s*[）)]")
ANNOT_ZH_MAX = 6                     # 括注里的中文超过这个长度多半是短句(如「我们提出了记忆传染」), 取尾部若干字当术语
ANNOT_EN_MIN = 2                     # 单字母是公式标签, 不是术语
BIB_YEARS = 8                        # 与 build_context_pack 同口径: >=8 个年份当参考文献段
CJK_MIN_RATIO = 0.15                 # 长段里中文字符占比下限(纯译文应远高于此)
SHORT_SEG = 100                      # 太短的段不判 V6(标题、页码、作者行)


def load_blocks(path):
    with io.open(path, encoding="utf-8") as f:
        return {k: (v or "").strip() for k, v in SI.parse_blocks(f.read()).items()}


def load_glossary(path):
    """-> [(en, zh, strict)]; 第三列写 strict/1/true 表示"漂移算硬失败"。

    两列的老文件照旧读, strict 缺省 False —— 译名不唯一是常态, 不该默认硬判。
    """
    out = []
    if path and os.path.isfile(path):
        with io.open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("#") or "," not in line:
                    continue
                parts = [p.strip() for p in line.split(",")]
                en, zh = parts[0], parts[1] if len(parts) > 1 else ""
                strict = len(parts) > 2 and parts[2].lower() in ("strict", "1", "true", "yes")
                if en and zh:
                    out.append((en, zh, strict))
    return out


def _norm_en(s):
    """括注里的英文归一化: 大小写、多空格、末尾复数。"""
    s = re.sub(r"\s+", " ", (s or "").strip().lower())
    for suf in ("es", "s"):
        if s.endswith(suf) and len(s) - len(suf) >= 3:
            return s[:-len(suf)]
    return s


def _term_re(en):
    """英文术语匹配: 忽略大小写, 允许复数 s/es, 词边界。"""
    body = re.escape(en).replace(r"\ ", r"\s+")
    return re.compile(r"(?<![A-Za-z])" + body + r"(?:s|es)?(?![A-Za-z])", re.I)


def _is_bib(text):
    return len(re.findall(r"\b(19|20)\d{2}\b", text)) >= BIB_YEARS


# ------------------------------------------------------------------ 七条校验
def v1_structure(src, dst):
    v = []
    missing = sorted(set(src) - set(dst))
    extra = sorted(set(dst) - set(src))
    if missing:
        v.append((None, "V1", "交付缺段: %s" % missing[:20]))
    if extra:
        v.append((None, "V1", "交付多出段号: %s" % extra[:20]))
    for k in sorted(set(src) & set(dst)):
        if not dst[k]:
            continue          # 未译段不判分页标记(那归 V4), 否则一篇半成品会报出两遍
        def marks(t):
            return [sorted(re.findall(r"\[\[M\d+\]\]", part)) for part in t.split("⋮")]
        if ("[[M" in src[k] or "[[M" in dst[k]) and marks(src[k]) != marks(dst[k]):
            v.append((k, "V1", "请在 ⋮ 各侧原样保留 [[M数字]] 公式、链接及上下标"))
        n_src, n_dst = src[k].count("⋮"), dst[k].count("⋮")
        if n_src != n_dst:
            v.append((k, "V1", "分页标记 ⋮ 数量不符: 源 %d / 译文 %d" % (n_src, n_dst)))
    return v


def v2_symbols(src, dst):
    v = []
    for k in sorted(set(src) & set(dst)):
        if not dst[k]:
            continue
        _, table = T.protect(src[k])
        if "[[" in dst[k] and T.PH_RE.search(dst[k]):
            v.append((k, "V2", "译文残留未还原占位符: %s"
                      % ",".join(sorted(set(T.PH_RE.findall(dst[k]))))[:80]))
        bad = []
        for ph, orig in table:
            if orig == "⋮":
                continue
            if PR.param_list(src[k]) and PR.PARAM.fullmatch(orig):
                continue  # Compare parameter names and values in V3.
            if PR.INLINE.fullmatch(orig) and PR.compact(orig) in PR.compact(dst[k]):continue
            if re.fullmatch(r'(?:=[+-]?\d+(?:\.\d+)?|[A-Za-z_]+\d+)',orig):
                left='' if orig.startswith('=') else r'(?<![A-Za-z0-9_])'
                if not re.search(left+re.escape(orig)+r'(?![A-Za-z0-9_]|\.\d)',dst[k]):
                    bad.append(orig[:24])
                continue
            if dst[k].count(orig) < 1:
                bad.append(orig[:24])
        if bad:
            v.append((k, "V2", "受保护片段未回填(%d): %s"
                      % (len(bad), "; ".join(bad[:8]))))
    return v



def v3_numbers(src, dst):
    """数字/引用编号对账。表格段单列: 源表常被抽成一串粘连数字(23.016.8),
    模型把它拆成 23.0/16.8 属推断而非抄写, 拆对拆错无法用多重集判定 ->
    表格段只记 note 交人工, 不进硬失败; 正文照旧硬判。"""
    v, notes, tbl = [], [], []
    for k in sorted(set(src) & set(dst)):
        if not src[k].strip() or not dst[k].strip():
            continue          # 空译文归 V4(截断/留空), 在这里再报一遍只会把同一条错放三处
        is_tbl = T.is_table(src[k])
        compared=PR.compare_numbers(src[k],dst[k])
        if PR.EN_DATE.search(src[k]) and PR.ZH_DATE.search(dst[k]) and re.match(r'^(Received|Revised|Accepted|Published online)\s*:',src[k]):
            if compared[0]==src[k]:
                v.append((k,'V3','出版日期不符，请核对年月日及顺序'))
                continue
        if PR.param_list(src[k]) and PR.parameters(src[k])!=PR.parameters(dst[k]):
            v.append((k,'V3','参数名、赋值符号或参数值改变，请按原文核对'))
        for item in A.diff_invariants(*compared):
            kind, a, b = item
            if is_tbl:
                tbl.append(k)
            else:
                v.append((k, "V3", "%s不符: 源 %s -> 译文 %s" % (kind, a, b)))
    if tbl:
        notes.append("表格段数字不符 %d 处(源表数字可能粘连, 拆分属推断, 不进硬失败, 需人工核对): %s"
                     % (len(tbl), ", ".join("#S%d" % k for k in sorted(set(tbl)))))
    return v, notes


def v4_completeness(src, dst):
    v, notes = [], []
    empty, short = A.gap_defects(src, dst)
    for k in empty:
        v.append((k, "V4", "整段留空"))
    for k, n_src, n_dst in short:
        v.append((k, "V4", "疑似截断: 源 %d 字 / 译文 %d 字" % (n_src, n_dst)))
    for off, k1, k2, n in A.shift_bands(src, dst):
        v.append((None, "V4", "错位带: #S%d-#S%d 整体偏移 %+d 格(%d 段)" % (k1, k2, off, n)))
    n_long, med, buckets, cands = A.ratio_audit(src, dst)
    notes.append("长度比自查: 长段 %d, 比值中位数 %s, 四档 %s, 候补 %d 段"
                 % (n_long, ("%.2f" % med) if med else "-", buckets, len(cands)))
    if cands:
        notes.append("候补(放行但偏短, 建议人工扫一眼): %s"
                     % ", ".join("#S%s" % c[0] if isinstance(c, (list, tuple)) else str(c)
                                 for c in cands[:20]))
    return v, notes


def v5_glossary(src, dst, glossary):
    v, notes = [], []
    for en, zh, _ in glossary:
        rx = _term_re(en)
        hit_segs = [k for k in src if rx.search(src[k])]
        if not hit_segs:
            continue
        miss = [k for k in hit_segs if zh not in dst.get(k, "")]
        if miss:
            v.append((miss[0], "V5",
                      "术语未按表译: %s -> %s (缺 %d 段: %s)"
                      % (en, zh, len(miss), ",".join("#S%d" % k for k in miss[:10]))))
    # 一中对多: 只认"中文（English）"这种首次括注 —— 这是译者在文中自己声明的对应,
    # 比在译文里反向找中文可靠得多(反向找会把"记忆系统的固化"这种长片段也算进去)。
    for en, zh, _ in glossary:
        rx_annot = re.compile(r"([\u4e00-\u9fff]{2,10})\s*[（(]\s*" + re.escape(en) + r"\s*[）)]", re.I)
        variants = set()
        for k in dst:
            variants.update(rx_annot.findall(dst[k]))
        variants.discard(zh)
        if variants:
            notes.append("术语 %s 另有写法: %s (术语表定的是 %s)"
                         % (en, " / ".join(sorted(variants)[:5]), zh))
    return v, notes


def v6_untranslated(src, dst):
    v = []
    for k in sorted(set(src) & set(dst)):
        s, t = src[k], dst[k]
        if not s or not t or _is_bib(s) or len(s) < SHORT_SEG:
            continue
        if T.is_table(s):
            continue          # 表格段英文专名/数字本来就占大头, 中文占比不具判别力
        # Remove supported bilingual term annotations from the language test only.
        t=PR.annotations(s,t)
        if PR.param_list(s):
            t=PR.PARAM.sub('',t)
            t=re.sub(r'[、，；,;\s]+','',t)
        cjk = len(CJK_RE.findall(t))
        ratio = cjk / float(max(1, len(t)))
        if ratio < CJK_MIN_RATIO:
            v.append((k, "V6", "中文占比仅 %.0f%%(长 %d 字), 疑似未译" % (ratio * 100, len(s))))
            continue
        latin = [m.group(0).strip() for m in EN_RUN_RE.finditer(t)]
        latin = [x for x in latin if len(x.split()) >= 5]
        if latin:
            v.append((k, "V6", "译文残留成串英文 %d 处, 如: %s"
                      % (len(latin), latin[0][:60])))
    return v


def _merge_variants(seen):
    """把互为子串的写法并成一组(「高斯泼溅」与「使用高斯泼溅」), 组代表取出现最多的那个。

    不并的话, 同一译法的不同截断形态会被当成漂移; 代表取最多数是为了让
    「建议统一为」指向干净的术语, 而不是括注里带出来的半句话。
    """
    groups = []
    for c in sorted(seen, key=len, reverse=True):
        host = next((g for g in groups if any(m in c or c in m for m in g[0])), None)
        if host:
            host[0].add(c)
            host[1].update(seen[c])
        else:
            groups.append(({c}, set(seen[c])))
    out = {}
    for members, segs in groups:
        rep = max(members, key=lambda m: (len(seen.get(m, [])), -len(m)))
        out[rep] = sorted(segs)
    return out


def _annot_pairs(dst):
    """译文里作者自己声明的 术语<->译法 对应: 中文（English） / English（中文）。

    只收短括注 —— 括注前的整串中文常常带着动词和主语(「我们使用高斯泼溅」 / 「即便采用理想」),
    这类整串直接丢掉而不是截断: 截出来的尾巴(「大语言模型」前一个字)会随上下文变成新写法,
    凭空造出漂移。宁可少收, 因为术语表译名通常已经覆盖了正常出现的位置。
    英文只有单字母的是公式标签((a)/(s)), 也丢。
    """
    ann = {}
    for k in sorted(dst):
        t = dst[k]
        for zh, en in ANNOT_ZH_EN.findall(t):
            if len(re.sub(r"[^A-Za-z]", "", en)) >= ANNOT_EN_MIN and 2 <= len(zh) <= ANNOT_ZH_MAX:
                ann.setdefault(_norm_en(en), set()).add(zh)
        for en, zh in ANNOT_EN_ZH.findall(t):
            if len(re.sub(r"[^A-Za-z]", "", en)) >= ANNOT_EN_MIN and 2 <= len(zh) <= ANNOT_ZH_MAX:
                ann.setdefault(_norm_en(en), set()).add(zh)
    return ann


def v7_term_consistency(src, dst, glossary):
    """同一术语在全文出现多种中文写法 -> 漂移。

    候选译名只有两个来源: 术语表给的 zh, 以及译者在文中自己声明的括注
    (中文（English） / English（中文）)。不做反向模糊搜索 —— 那会把
    "记忆系统的固化" 这类长片段也当成术语译法, 误报会淹掉真问题。
    """
    v, notes, rows = [], [], []
    ann = _annot_pairs(dst)

    for en, zh, strict in glossary:
        rx = _term_re(en)
        hit = [k for k in sorted(src) if rx.search(src[k]) and not _is_bib(src[k])]
        if not hit:
            continue
        cands = [zh] + sorted(ann.get(_norm_en(en), set()) - {zh})
        seen = {}
        for k in hit:
            t = dst.get(k, "")
            if not t:
                continue
            for c in [c for c in cands if c and c in t]:
                seen.setdefault(c, set()).add(k)
        seen = _merge_variants(seen)
        if len(seen) >= 2:
            best = max(seen.items(), key=lambda kv: len(kv[1]))[0]
            dist = "; ".join("%s×%d(%s)" % (c, len(ss), ",".join("#S%d" % x for x in sorted(ss)[:6]))
                             for c, ss in sorted(seen.items(), key=lambda kv: -len(kv[1])))
            detail = "术语「%s」有 %d 种写法: %s; 多数为「%s」" % (en, len(seen), dist, best)
            rows.append({"en": en,
                         "variants": dict((c, sorted(ss)) for c, ss in seen.items()),
                         "suggest": best, "strict": strict, "seg": min(hit)})
            if strict:
                v.append((min(hit), "V7", detail))
            else:
                notes.append("V7 " + detail)
    return v, notes, rows


# ------------------------------------------------------------------ 输出
def write_reports(outdir, src_path, dst_path, violations, notes, coverage,
                  term_rows=None):
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    term_rows = term_rows or []
    os.makedirs(outdir, exist_ok=True)
    by_rule = {}
    for k, rule, detail in violations:
        by_rule.setdefault(rule, []).append({"seg": k, "detail": detail})
    hard_segs = sorted(set(k for k, _, _ in violations if k is not None))
    repair = {str(k): [d for kk, _, d in violations if kk == k] for k in hard_segs}

    data = {"src": os.path.abspath(src_path), "dst": os.path.abspath(dst_path),
            "generated_at": stamp, "coverage": coverage,
            "counts": {r: len(by_rule.get(r, [])) for r in RULES},
            "violations": violations, "by_rule": by_rule,
            "term_consistency": term_rows,
            "notes": notes, "repair_segments": hard_segs}
    with io.open(os.path.join(outdir, "report.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    with io.open(os.path.join(outdir, "repair.json"), "w", encoding="utf-8") as f:
        json.dump(repair, f, ensure_ascii=False, indent=2)

    lines = ["# 校验报告", "",
             "源载荷: %s" % os.path.basename(src_path),
             "译文: %s" % os.path.basename(dst_path),
             "覆盖: %d/%d 段有译文" % (coverage[0], coverage[1]),
             "", "| 规则 | 命中 |", "|---|---|"]
    for r in RULES:
        lines.append("| %s | %d |" % (r, len(by_rule.get(r, []))))
    if term_rows:
        lines += ["", "术语漂移(自查): %d 个术语存在多种译法, 详见 v7_terms.md"
                  % len(term_rows)]
    for r in RULES:
        items = by_rule.get(r, [])
        if not items:
            continue
        lines += ["", "## %s (%d)" % (r, len(items))]
        for it in items[:60]:
            seg = ("#S%d " % it["seg"]) if it["seg"] is not None else ""
            lines.append("- %s%s" % (seg, it["detail"]))
        if len(items) > 60:
            lines.append("- …另 %d 条见 report.json" % (len(items) - 60))
    if notes:
        lines += ["", "## 自查提示(不参与判定)"]
        lines += ["- " + n for n in notes]
    with io.open(os.path.join(outdir, "report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    if term_rows:
        t = ["# V7 术语一致性", "",
             "源载荷: %s" % os.path.basename(src_path),
             "译文: %s" % os.path.basename(dst_path), "",
             "口径: 只认术语表译名 + 译文里自己声明的括注, 属**下限**; "
             "未列出不代表没有问题。", "",
             "| 英文 | 译法分布 | 建议统一为 | strict | 首见段 |", "|---|---|---|---|---|"]
        for row in sorted(term_rows, key=lambda r: r["seg"]):
            dist = "; ".join("%s ×%d (%s)" % (c, len(ss), ",".join("#S%d" % x for x in ss[:6]))
                             for c, ss in sorted(row["variants"].items(),
                                                 key=lambda kv: -len(kv[1])))
            t.append("| %s | %s | %s | %s | #S%d |"
                     % (row["en"], dist, row["suggest"],
                        "是" if row["strict"] else "否", row["seg"]))
        with io.open(os.path.join(outdir, "v7_terms.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(t) + "\n")
    return data


def main():
    ap = argparse.ArgumentParser(description="七条确定性校验: 载荷 vs 译文")
    ap.add_argument("payload", help="inbox/<篇名>.txt")
    ap.add_argument("--dst", default=None, help="译文, 缺省 out/<篇名>.api.txt")
    ap.add_argument("--glossary", default=T.GLOSSARY_DEFAULT)
    ap.add_argument("--out", default=None, help="报告目录")
    args = ap.parse_args()

    stem = os.path.splitext(os.path.basename(args.payload))[0]
    dst_path = args.dst or os.path.join(OUT_DIR, stem + ".api.txt")
    for p in (args.payload, dst_path):
        if not os.path.isfile(p):
            print("找不到文件: %s" % p, file=sys.stderr)
            return 2

    src, dst = load_blocks(args.payload), load_blocks(dst_path)
    if not src:
        print("载荷里没有 #S 段: %s" % args.payload, file=sys.stderr)
        return 2

    violations, notes = [], []
    violations += v1_structure(src, dst)
    import translation_memory as TM
    # Existing human drafts can legitimately elide repeated subjects.
    # Surface these for review without silently rewriting user text.
    identifiers=PR.identifiers(TM.base(),src)
    for k,_,msg in PR.identifier_errors(identifiers,dst):
        notes.append(f'S{k} 请核对变量 · {msg}')
    codes=PR.current(TM.base(),src)
    mixed=PR.mixed_map(TM.base(),src)
    for k,text in codes.items():
        if dst.get(k)!=text:violations.append((k,'V2','代码与原页不一致，请使用本地修复并复查'))
    src_all=src
    dst_all=dst
    src={k:PR.restore_inline(v,mixed.get(k,[])) for k,v in src.items() if k not in codes}
    dst={k:v for k,v in dst.items() if k not in codes}
    if codes:notes.append('已逐段对照原页保护代码 %d 段'%len(codes))
    violations += v2_symbols(src, dst)
    v3, n3 = v3_numbers(src, dst)
    violations += v3
    notes += n3
    v4, n4 = v4_completeness(src, dst)
    violations += v4
    notes += n4
    # Desktop: exclude only explicitly protected, byte-identical reference blocks from language checks.
    with open(os.path.join(os.environ["P2Z_INBOX"],"paper.manifest.json"),encoding="utf8") as f:
        locked = {int(it["key"][1:]) for it in json.load(f)["items"] if it.get("dnt")}
    prose = {k:v for k,v in src.items() if k not in locked or dst.get(k)!=v}
    translated = {k:dst[k] for k in prose if k in dst}
    import domain_terms as DT
    plan=DT.saved_plan()
    plan=dict(plan,segments={k:v for k,v in plan['segments'].items() if int(k) not in codes})
    v5,n5=DT.check(plan,translated)
    violations += v5
    notes += n5
    seam_errors,seam_notes=TM.seam_checks(prose,translated)
    violations+=seam_errors
    notes+=seam_notes
    violations += v6_untranslated(prose, translated)
    # V7 compares segments resolved to the same sense, excluding ambiguous occurrences.
    groups={}
    for key,hits in plan['segments'].items():
        for hit in hits:
            same=[h for h in hits if h['en'].casefold()==hit['en'].casefold()]
            if any(not h['known'] or h['targets']!=hit['targets'] for h in same):continue
            group=(hit['en'],hit['targets'][0],hit['strict'])
            groups.setdefault(group,set()).add(int(key))
    v7,n7,term_rows=[],[],[]
    for group,keys in groups.items():
        a,b,c=v7_term_consistency({k:prose[k] for k in keys if k in prose},
                {k:translated[k] for k in keys if k in translated},[group])
        v7.extend(a);n7.extend(b);term_rows.extend(c)
    violations += v7
    notes += n7

    src,dst=src_all,dst_all
    covered = sum(1 for k in src if dst.get(k, "").strip())
    outdir = args.out or os.path.join(
        REVIEW_DIR, "verify_" + re.sub(r"[^\w\-]+", "_", stem)[:40])
    data = write_reports(outdir, args.payload, dst_path, violations, notes,
                         (covered, len(src)), term_rows)

    print("覆盖 %d/%d 段 | V1 %d, V2 %d, V3 %d, V4 %d, V5 %d, V6 %d, V7 %d"
          % (covered, len(src), *[data["counts"][r] for r in RULES]))
    print("术语漂移自查: %d 个术语有多种译法%s"
          % (len(term_rows), (" -> %s" % os.path.join(outdir, "v7_terms.md")) if term_rows else ""))
    for n in notes:
        print("  [自查] " + n)
    print("-> %s" % os.path.join(outdir, "report.md"))
    if violations:
        print("[FAIL] %d 条硬失败; 要段内重译: translate_batch.py <载荷> --repair %s"
              % (len(violations), os.path.join(outdir, "repair.json")), file=sys.stderr)
        return 1
    print("[PASS] 七条校验全过")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
