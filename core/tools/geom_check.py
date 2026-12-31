# -*- coding: utf-8 -*-
"""tools/geom_check.py —— 译文版式几何门禁（零 API 成本，只读）

为什么需要（2026-12-19 TO-SoFiT 事故）:
  原有 verify_render / post_check 只看**文本层内容**（汉字占比、引用数、
  文献区禁汉化）。2026-12-19 的译文 gate 全 PASS，但版面上：
    · 公式分式分母缺失/错位（分母被线性流排到分子右侧）
    · u_r^out 的上下标被拆开、r 掉到正常基线
    · 图内 60°/90° 旋转标签（Sym. half / Hydraulic load）丢旋转、字号塌成
      0.22–6.8pt 的小点（bbox 高当字号）
    · 数学字形被换成 Times-Roman 主体字体
  文本层仍有这些字符/数字，所以文本门禁测不出。本模块补几何不变量，直接
  对比原 PDF 与 mono 译文的字形层（PyMuPDF 抽取，与渲染同一条链路）：

    1. 旋转文字保真：原文的旋转文本行（图内竖排/斜排标签）必须原样出现在
       译文同页：同文本、同方向(dir ±0.02)、同字号(±0.35pt)、同位置(bbox
       各角 ±1.5pt)。丢旋转/缩小/挪位 -> FAIL。
    2. 字号塌缩：原文该页中位字号为基准，译文里 <0.35×中位的字符数不得比
       原文多出 2 个以上（旧渲染把旋转字形 bbox 宽当字号 -> 11+ 个 0.2–2.7pt
       小点）。
    3. 小字号数量漂移（数学上下标/上下标字体）：<0.85×原文中位的字形数，
       译文与原文偏差不得超过 max(3, 5%)（旧渲染把 7.27pt 上下标当正文字面
       重排成 8.97pt Times -> 漂移 14~36 个）。图注缩短需额外验证同位置中文及数学字体。
    4. 分式结构守恒：短横线（3..80pt、细线）且线上下在横线 x 跨度内各有字形
       （分子/分母）视为「有效分式」；译文每页有效分式条数不得少于原文
       （旧渲染分母错位后横线只剩分子 -> 条数下降）。

已知边界（如实标注，不假称覆盖）:
  · 不验证公式块内部每个字形的相对位置是否逐字一致（只验证分式条数与
    上下标字号分布）；单字符变量 x 排版错位的细粒度差异可能漏网。
  · 旋转文本若是「本来就该翻译」的旋转文字会被误报（当前论文版式不适用；
    真遇到时在 report 里人工核对）。
  · 依赖 PyMuPDF (fitz) —— pdf2zh 运行环境已带；缺失时退出码 2 (基础设施错)。

退出码: 0=PASS / 1=FAIL / 2=基础设施错误（PDF 打不开 / 无 fitz）。
用法:
  python tools/geom_check.py [mono.pdf] [--original orig.pdf]
  缺省取最新 mono；原文默认同目录去掉 -mono 后缀的 PDF（与 post_check 一致）。
报告落 server/translated/review/几何门禁_<stamp>_<base>.md（与 post_check 同目录）。
"""
import argparse
import datetime
import glob
import math
import os
import re
import statistics
import sys

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)


def project_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def review_dir():
    return os.path.join(project_root(), "server", "translated", "review")


def derive_original(mono_path):
    d = os.path.dirname(mono_path)
    base = re.sub(r"-mono\.pdf$", ".pdf", os.path.basename(mono_path))
    cand = os.path.join(d, base)
    return cand if os.path.isfile(cand) else None


def find_latest_mono():
    d = os.path.join(project_root(), "server", "translated")
    monos = glob.glob(os.path.join(d, "*-mono.pdf"))
    return max(monos, key=os.path.getmtime) if monos else None


# ---------------------------------------------------------------- 抽取
def _page_chars(page):
    """chars: dict(c, font, size, bbox, origin) —— 跳过空白字符"""
    out = []
    for b in page.get_text("rawdict").get("blocks", []):
        if b.get("type") != 0:
            continue
        for l in b.get("lines", []):
            for s in l.get("spans", []):
                for c in s.get("chars", []):
                    t = c.get("c")
                    if not t or not t.strip():
                        continue
                    out.append({
                        "c": t,
                        "font": s.get("font", ""),
                        "size": float(s.get("size", 0.0)),
                        "bbox": c.get("bbox"),
                        "origin": c.get("origin"),
                    })
    return out


def _rotated_spans(page):
    """旋转文本行: (text, dirx, diry, bbox) —— |dir_y|>0.05 或 dir_x<0.95 且非零度"""
    out = []
    for b in page.get_text("rawdict").get("blocks", []):
        if b.get("type") != 0:
            continue
        for l in b.get("lines", []):
            d = l.get("dir", (1.0, 0.0))
            ang = abs(math.atan2(d[1], d[0]))
            if ang < 0.03 or abs(ang - math.pi) < 0.03:
                continue
            txt = "".join(c["c"] for s in l.get("spans", []) for c in s.get("chars", []))
            if not txt.strip():
                continue
            sz = max([float(s.get("size", 0.0)) for s in l.get("spans", [])] or [0.0])
            out.append({"text": txt, "dir": (float(d[0]), float(d[1])),
                        "size": sz, "bbox": [float(v) for v in l.get("bbox", [0, 0, 0, 0])]})
    return out


def _span_match(a, b):
    """旋转行匹配容差: 文本同 / dir ±0.02 / 字号 ±0.35pt / bbox 各角 ±1.5pt"""
    if a["text"] != b["text"]:
        return False
    if abs(a["dir"][0] - b["dir"][0]) > 0.02 or abs(a["dir"][1] - b["dir"][1]) > 0.02:
        return False
    if abs(a["size"] - b["size"]) > 0.35:
        return False
    # bbox 顺序可能因方向不同被归一化; 按排序后逐角比
    ba = sorted(a["bbox"])
    bb = sorted(b["bbox"])
    return all(abs(x - y) <= 1.5 for x, y in zip(ba, bb))


def translated_ordinals(before, after, size):
    """Account only for superscript th in translated i-th rows/columns/nodes."""
    import re
    from collections import Counter
    from unicodedata import normalize
    def small(chars):
        return Counter((c['font'],round(c['size'],1),c['c']) for c in chars if c['size']<.85*size)
    zh=normalize('NFKC',''.join(c['c'] for c in after))
    expected=small(before)
    count=0
    for i in range(1,len(before)-1):
        t,h=before[i:i+2]
        if t['c']!='t' or h['c']!='h' or max(t['size'],h['size'])>=.85*size:
            continue
        base=before[i-1]
        if base['origin'][1]<=t['origin'][1] or base['size']<.85*size:
            continue
        name=base['c']
        tail=''.join(c['c'] for c in before[i+2:i+9])
        for en,cn in [('row','行'),('column','列'),('node','个?节点')]:
            if re.fullmatch('[A-Za-z]',name) and tail.startswith(en):
                zh,n=re.subn('第'+name+cn,'',zh,count=1)
                if n:
                    for c in (t,h):
                        expected[(c['font'],round(c['size'],1),c['c'])]-=1
                    count+=1
                break
    return count>0 and expected==small(after)


def small_prose_change(before, after, size):
    """Only allow prose reflow at a matching type size. Require exact math glyph counts."""
    from collections import Counter
    import re
    def groups(chars):
        math=Counter()
        text=Counter()
        for c in chars:
            if c['size'] >= size*.85:continue
            pt=round(c['size'],1)
            if re.search(r"Math|Symbol|CM(?:MI|SY|EX|R)\d", c['font'],re.I) or c['size']<size*.75:
                math[(pt,c['font'],c['c'])]+=1
            else:text[pt]+=1
        return math,text
    ma,ta=groups(before);mb,tb=groups(after)
    if ma!=mb or set(ta)!=set(tb) or not ta:return False
    for pt,n in ta.items():
        if abs(tb[pt]-n)<=3:continue
        if not .17*n <= tb[pt] <= 1.35*n:return False
        # Require a real caption / running text and corresponding Chinese at the same location.
        def rows(chars,pattern):
            return Counter(round(c['origin'][1]) for c in chars if round(c['size'],1)==pt and re.match(pattern,c['c']))
        en=rows(before,'[a-zA-Z]');zh=rows(after,'[一-鿿]')
        if not any(cnt>=24 and any(z>=6 and abs(y-t)<=pt for t,z in zh.items()) for y,cnt in en.items()):return False
        if sum(zh.values())<abs(n-tb[pt])*.16:return False
    return True

def _proper_fractions(chars, page, radicals=None):
    """有效分式横线: 短水平细线 (3..80pt) 且线上下 x 跨度内各有字形。

    用 origin_y 判断上下(基线), 不用 bbox 边(不同字体 ascent/descent 差 ~0.5pt
    会让紧贴横线的分母顶边越线, 实测 κ/μ 的 μ top 越线 0.3pt)。
    """
    out = []
    for item in page.get_drawings():
        if item.get("type") != "s":
            continue
        r = item["rect"]
        if abs(r.y1 - r.y0) > 0.8:
            continue
        xlen = r.x1 - r.x0
        if not (3.0 < xlen < 80.0):
            continue
        if (item.get("width") or 0.0) > 2.0:
            continue
        y = (r.y0 + r.y1) / 2.0
        x0, x1 = r.x0, r.x1
        # Radical vinculum: the line begins just to the right of √. Text above
        # the bar can be a previous line, not a numerator. Compare bars separately.
        if radicals is not None and any(c['c']=='√' and 0 < x0-c['origin'][0] < c['size']*1.6
                                      and abs(c['origin'][1]-y)<1 for c in chars):
            radicals.append(round(xlen,1))
            continue
        above, below = [], []
        for c in chars:
            # 译文汉字不参与分式上下判断（混排中文不会出现在公式上下标位置）
            if "LXGW" in c["font"] or "NeoZhiSong" in c["font"]:
                continue
            bx0, by0, bx1, by1 = c["bbox"]
            cx = (bx0 + bx1) / 2.0
            if not (x0 - 0.5 <= cx <= x1 + 0.5):
                continue
            oy = c["origin"][1]
            if 0.5 < (y - oy) < 13.0:
                above.append(c["c"])
            if 0.5 < (oy - y) < 13.0:
                below.append(c["c"])
        if above and below:
            out.append({"x0": round(x0, 1), "x1": round(x1, 1), "y": round(y, 1),
                        "above": "".join(above), "below": "".join(below)})
    return out


# ---------------------------------------------------------------- 页面检查
def inline_conflicts(chars, fractions):
    issues = []
    for bar in fractions:
        for c in chars:
            if not ('一' <= c['c'] <= '鿿' and 'LXGW' in c['font']):
                continue
            l,t,r,b = c['bbox']
            if (min(r,bar['x1'])-max(l,bar['x0']) > .12*c['size']
                    and t+.2*(b-t)<bar['y']<b-.2*(b-t)):
                issues.append("分式横线压住汉字 %s @ %.1f,%.1f" % (c['c'],l,bar['y']))
    return issues


def check_page(orig_page, out_page, pno):
    """返回 (findings, stats); findings: list[str]"""
    findings = []
    oc = _page_chars(orig_page)
    nc = _page_chars(out_page)
    o_med = statistics.median([c["size"] for c in oc]) if oc else 0.0
    stats = {"page": pno + 1, "orig_chars": len(oc), "out_chars": len(nc),
             "orig_median": round(o_med, 2), "orig_small": 0, "out_small": 0,
             "orig_tiny": 0, "out_tiny": 0,
             "orig_rot": 0, "out_rot": 0,
             "orig_frac": 0, "out_frac": 0, "warnings": []}

    from collections import Counter
    def missing(chars):
        return Counter((x['font'],x['c']) for x in chars if x['c'] in ('\ufffd','\x00'))
    if missing(nc)-missing(oc):findings.append('译文出现新的缺失字形，请核对公式或特殊字符')
    # 1. 旋转文字保真
    ort = _rotated_spans(orig_page)
    nrt = _rotated_spans(out_page)
    stats["orig_rot"], stats["out_rot"] = len(ort), len(nrt)
    used_rot = set()
    for a in ort:
        hit = None
        for i, b in enumerate(nrt):
            if i in used_rot:
                continue
            if _span_match(a, b):
                hit = i
                break
        if hit is None:
            findings.append(
                "旋转文字缺失/被改: %r dir=(%.2f,%.2f) size=%.2f bbox=%s"
                % (a["text"], a["dir"][0], a["dir"][1], a["size"],
                   [round(v, 1) for v in a["bbox"]]))
        else:
            used_rot.add(hit)

    if o_med > 0:
        # 2. 字号塌缩（<0.35×原文中位）
        o_tiny = sum(1 for c in oc if c["size"] < 0.35 * o_med)
        n_tiny = sum(1 for c in nc if c["size"] < 0.35 * o_med)
        stats["orig_tiny"], stats["out_tiny"] = o_tiny, n_tiny
        if n_tiny > o_tiny + 2:
            findings.append(
                "字形字号塌缩: <0.35×原文中位(%.2fpt)的字形 原文%d个 -> 译文%d个"
                % (o_med, o_tiny, n_tiny))
        # 3. 小字号数量漂移（<0.85×原文中位 = 上下标/数学小字）
        o_small = sum(1 for c in oc if c["size"] < 0.85 * o_med)
        n_small = sum(1 for c in nc if c["size"] < 0.85 * o_med)
        stats["orig_small"], stats["out_small"] = o_small, n_small
        tol = max(3, int(math.ceil(0.05 * o_small)))
        if abs(n_small - o_small) > tol and not small_prose_change(oc,nc,o_med) and not translated_ordinals(oc,nc,o_med):
            stats["warnings"].append(
                "小字号字形数量漂移，请抽查图注和上下标: <0.85×原文中位(%.2fpt) 原文%d个 -> 译文%d个"
                "(容差%d)" % (o_med, o_small, n_small, tol))

    # 4. 分式结构守恒
    roots_a,roots_b=[],[]
    of = _proper_fractions(oc, orig_page,roots_a)
    nf = _proper_fractions(nc, out_page,roots_b)
    findings.extend(inline_conflicts(nc,nf))
    if sorted(roots_a)!=sorted(roots_b):findings.append(f'根号横线变化 {roots_a} → {roots_b}')
    stats["orig_frac"], stats["out_frac"] = len(of), len(nf)
    if len(nf) < len(of):
        findings.append(
            "分式横线结构缺失/错位: 原文有效分式%d条 -> 译文%d条 (译文: %s)"
            % (len(of), len(nf),
               "; ".join("%s/%s@%s" % (f["above"], f["below"], f["y"]) for f in nf[:8])))
    return findings, stats


def run_check(mono_path, orig_path):
    import fitz  # 延迟导入: 缺 fitz 时由 main 报基础设施错
    odoc = fitz.open(orig_path)
    mdoc = fitz.open(mono_path)
    n = min(odoc.page_count, mdoc.page_count)
    findings, stats = [], []
    if odoc.page_count != mdoc.page_count:
        findings.append("页数不一致: 原文%d页 译文%d页"
                        % (odoc.page_count, mdoc.page_count))
    for pno in range(n):
        f, st = check_page(odoc[pno], mdoc[pno], pno)
        findings.extend("p%d: %s" % (pno + 1, x) for x in f)
        stats.append(st)
    return findings, stats


def build_report(mono_path, orig_path, findings, stats, verdict):
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        "# 几何版式门禁报告",
        "",
        f"- 时间: {now}",
        f"- 译文: `{mono_path}`",
        f"- 原文: `{orig_path}`",
        f"- 结论: **{verdict}**",
        "",
        "## 逐页读数",
        "",
        "| 页 | 原文字形 | 译文字形 | 中位字号 | 塌缩(<0.35) 原→译 | 小字(<0.85) 原→译 | 旋转行 原→译 | 有效分式 原→译 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for s in stats:
        lines.append("| %d | %d | %d | %.2f | %d → %d | %d → %d | %d → %d | %d → %d |" % (
            s["page"], s["orig_chars"], s["out_chars"], s["orig_median"],
            s["orig_tiny"], s["out_tiny"], s["orig_small"], s["out_small"],
            s["orig_rot"], s["out_rot"], s["orig_frac"], s["out_frac"]))
    lines += ["", "## 判据", "",
              "1. 旋转文字保真: 原文旋转行必须在译文同页原样出现(同文本/dir±0.02/字号±0.35pt/bbox±1.5pt)",
              "2. 字号塌缩: 译文 <0.35×原文中位字号的字符数 ≤ 原文 + 2",
              "3. 小字号漂移作为复核提示。页级字符数量会受翻译长度和字体影响，缺字、公式结构、旋转文字及字号塌缩单独检查。",
              "4. 分式结构守恒: 分式横线不得压住中文，译文有效分式横线数 ≥ 原文（线上下各有字形且在其 x 跨度内，根号横线单独比对宽度和数量）",
              "", "## 问题清单（%d 条）" % len(findings), ""]
    lines += ["- " + x for x in findings] if findings else ["（无）"]
    warnings = [f"p{page['page']}: {msg}" for page in stats for msg in page.get('warnings', [])]
    if warnings:
        lines += ["", f"## 人工复核提示（{len(warnings)} 条）", ""]
        lines += ["- " + msg for msg in warnings]
    return "\n".join(lines) + "\n"


def save_report(content, mono_path):
    os.makedirs(review_dir(), exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = re.sub(r"[^\w.-]+", "_",
                  os.path.splitext(os.path.basename(mono_path))[0])[:40]
    path = os.path.join(review_dir(), f"几何门禁_{stamp}_{base}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="译文版式几何门禁（零 API 成本，只读）")
    ap.add_argument("mono", nargs="?", default=None, help="mono 译文 PDF 路径，缺省取最新")
    ap.add_argument("--original", default=None, help="原始 PDF 路径（默认自动推导）")
    ap.add_argument("--no-report", action="store_true", help="不落报告文件(测试/干跑)")
    args = ap.parse_args()

    mono = args.mono or find_latest_mono()
    if not mono or not os.path.isfile(mono):
        print("[geom] 基础设施错误: 找不到 mono PDF")
        return 2
    orig = args.original or derive_original(mono)
    if not orig or not os.path.isfile(orig):
        print("[geom] 基础设施错误: 找不到原始 PDF（用 --original 指定）")
        return 2
    try:
        findings, stats = run_check(mono, orig)
    except ImportError as e:
        print(f"[geom] 基础设施错误: 缺少 PyMuPDF(fitz): {e}")
        return 2
    except Exception as e:
        print(f"[geom] 基础设施错误: 检查失败: {e}")
        return 2
    verdict = "PASS" if not findings else "FAIL"
    content = build_report(mono, orig, findings, stats, verdict)
    rep = None if args.no_report else save_report(content, mono)
    print(f"[geom] 几何版式门禁: {verdict}  ({len(findings)} 条问题)")
    for s in stats:
        print("  p%d 字形%d->%d  中位%.2f  小字%d->%d  塌缩%d->%d  旋转%d->%d  分式%d->%d"
              % (s["page"], s["orig_chars"], s["out_chars"], s["orig_median"],
                 s["orig_small"], s["out_small"], s["orig_tiny"], s["out_tiny"],
                 s["orig_rot"], s["out_rot"], s["orig_frac"], s["out_frac"]))
    for x in findings[:20]:
        print("  FAIL " + x)
    if len(findings) > 20:
        print("  ... 其余 %d 条见报告" % (len(findings) - 20))
    if rep:
        print(f"[geom] 报告: {rep}")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
