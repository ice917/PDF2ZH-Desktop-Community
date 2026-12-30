# -*- coding: utf-8 -*-
"""提取层门禁 + 术语候选  v1

翻译链条的第一环不是翻译, 是"把 PDF 里的字抠出来"。抠歪了, 后面再好的模型也只能
把垃圾翻成中文垃圾。本脚本只做一件事: **判定抠出来的文本干不干净**, 并把整本书里
最需要人工拍板的术语挑出来。

与 tools/pre_check.py 的分工（**别搞反**）:
  pre_check.py    = 解析器体检 —— 这篇 pdf2zh 会不会崩、要不要跳页、字体有没有雷。
                    它测的是"能不能解析"。
  本脚本          = 提取质量体检 —— 已经抠出来的字对不对、有没有被换掉、有没有丢。
                    它测的是"抠出来干不干净"。
  两者都只读、都不花 token、都不改 PDF。重叠的只有"扫描页"一项: pre_check 报
  "建议跳过", 本脚本报"该页无文本层, 提取层不可用", 口径指向不同下游。

五条门禁（全为确定性规则, 零 token）:
  E1 (cid:) 残留   —— pypdf 遇到没有 ToUnicode 的字形会吐 "(cid:123)"。
                      占比超过 E1_PAGE_RATIO 即判定整篇不可提取。
  E2 凯撒位移      —— 字形映射整体错位时, 英文会变成 "7KLV FRXUVH" 这类乱码。
                      做法: 对 1..25 每个位移试解, 数虚词命中率, 与不解码时对比。
  E3 页字符数骤降  —— 某页字符数远低于左右邻页中位数, 且该页不是整页插图,
                      说明这一页被解析器吃掉了。
  E4 数字双引擎对账 —— 同一页用 pypdf 与 PyMuPDF 各抠一遍, 按"数字流"比对。
                      两个引擎差得多, 说明至少一个在瞎抠, 该页数字不可信。
  E5 无文本层      —— 字符数极低且位图覆盖率极高 = 扫描页, 必须走 OCR 或跳过。

术语候选（不是术语表, 是"待人工拍板的清单"）:
  按五类信号打分: 缩写 / "X is defined as" 定义句 / 多次出现的首字母大写短语 /
  连字符复合词 / 高频连续短语; 再加频次与是否出现在前两页(标题摘要区)加权。
  只输出高分候选, 且**不自动填中文** —— 译名必须人来定或用 term_verify.py 查证。
  产物 glossary.json 的字段直接对齐 term_verify.load_glossary() 的
  "english,chinese" 契约, 填完 zh 后用 --export-csv 导出即可并入 terms.csv。

设计原则:
1. 只读：不修改 PDF 与任何翻译产物, 只在 review 目录下写自己的产物文件夹。
2. 零依赖增量：只用 venv 里已有的 pypdf + PyMuPDF。
3. 优雅降级：单页解析失败只记该页 error, 不中断整体体检; 没有 fitz 时 E4/E5 降级。
4. 退出码只对"通篇不可提取"报警, 单页警戒线不阻断流程（详见 blocking()）。

用法:
  python pre_extract_check.py <pdf>                 # 体检 + 术语候选
  python pre_extract_check.py <pdf> --top 60        # 只保留前 60 个候选
  python pre_extract_check.py <pdf> --export-csv    # 把已填中文的候选导出为 csv
"""
import argparse
import datetime
import glob
import json
import math
import os
import re
import sys
from collections import Counter

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    from pypdf import PdfReader
except Exception:                                        # 老环境兜底
    try:
        from PyPDF2 import PdfReader
    except Exception:
        PdfReader = None

try:
    import fitz                                          # PyMuPDF
except Exception:
    fitz = None


# ---------------------------------------------------------------- 常量
REVIEW_DIRNAME = "review"
OUT_PREFIX = "pre_extract_"

# E1
CID_RE = re.compile(r"\(cid:\d+\)")
E1_PAGE_RATIO = 0.2          # 含 cid 的页数占比超过此值 -> 通篇不可提取

# E2
E2_MIN_ALPHA = 200           # 页内字母数太少不值得判定位移
E2_MIN_TOKENS = 40
E2_HIT_MIN = 0.15            # 试解后虚词命中率下限（英文学术文本通常 0.3+）
E2_GAIN = 2.5                # 试解命中率须达到未解码的 2.5 倍以上
FUNC_WORDS = set("""
a an the and or but if then than that this these those of in on at to for from
with by as is are was were be been being it its their our we you they he she
which who whom whose not no can may might must shall should would could do does
did has have had will also such more most other some any each both all into
between within during about above under over after before while however therefore
thus further using used use one two three first second further study result
""".split())

# E3
E3_RATIO = 0.35              # 低于邻页中位数的 35%
E3_MEDIAN_MIN = 300          # 邻页中位数太低时该页本来就可能很空, 不判
E3_IMG_MAX = 0.5             # 整页插图不算"被吃掉"

# E4
E4_DIFF_ABS = 5
E4_DIFF_RATIO = 0.2

# E5
E5_TEXT_MIN = 50
E5_IMG_MIN = 0.5

# 术语候选
ACRONYM_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,7}s?\b")
DEFINED_RE = re.compile(
    r"([A-Za-z][A-Za-z\-]*(?:\s+[A-Za-z][A-Za-z\-]*){0,4})[\s,]+"
    r"(?:is\s+|are\s+)?(?:defined|referred\s+to|known|denoted|termed|called)\s+as\b",
    re.I)
CAP_PHRASE_RE = re.compile(r"\b[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,}){1,2}\b")
HYPHEN_RE = re.compile(r"\b[a-z]{3,}(?:-[a-z]{3,})+\b")
# 连续普通词短语（"quantum circuit" 这类无大写、无定义句的多词术语只能靠频次）
NGram_RE = re.compile(r"\b[A-Za-z][A-Za-z\-]{2,}(?:\s+[A-Za-z][A-Za-z\-]{2,}){1,2}\b")
YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")

ACRONYM_SKIP = set("""
FIG FIGURE TABLE TAB SECTION SEC EQ EQUATION APPENDIX REF REFS ALG ALGORITHM
THE AND FOR WITH FROM THIS THAT THESE THOSE NOTE N/A NA USA UK
""".split())

STOP = set("""
a an the and or but if then than that this these those of in on at to for from
with by as is are was were be been being it its their our we you they he she
which who whom whose not no can may might must shall should would could do does
did has have had will also such more most other some any each both all into
between within during about above under over after before while however therefore
thus further using used use based due via et al eq fig figure table section
proposed present current existing different several various recent main new same
another much many shown given obtained performed reported
""".split())


# ---------------------------------------------------------------- 路径
def project_root():
    """项目根目录（tools/ 的上级）"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def review_dir():
    """审校产物目录：server/translated/review（与 pre_check/post_check 共用）"""
    return os.path.join(project_root(), "server", "translated", REVIEW_DIRNAME)


def find_latest_pdf():
    """不带参数时，取 server/translated 下最新的原始上传 PDF"""
    d = os.path.join(project_root(), "server", "translated")
    cands = [p for p in glob.glob(os.path.join(d, "*.pdf"))
             if not re.search(r"-(mono|dual|compare|mono-cut|dual-cut|crop-compare)", p)]
    if not cands:
        return None
    return max(cands, key=os.path.getmtime)


# ---------------------------------------------------------------- 逐页提取
def pypdf_page_text(page):
    """pypdf 抠文本；失败返回 (None, 错误信息)"""
    try:
        return (page.extract_text() or ""), None
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, e)


def fitz_page(page):
    """PyMuPDF 抠文本 + 位图面积占比；fitz 不可用时返回 (None, None)"""
    if fitz is None:
        return None, None
    try:
        txt = page.get_text("text") or ""
    except Exception:
        txt = None
    ratio = 0.0
    try:
        pr = page.rect
        area = float(pr.width) * float(pr.height)
        if area > 0:
            cover = 0.0
            for img in page.get_images(full=True):
                for r in page.get_image_rects(img[0]):
                    cover += float(r.width) * float(r.height)
            ratio = min(1.0, cover / area)
    except Exception:
        ratio = None
    return txt, ratio


def read_pages(pdf_path):
    """返回 (pages, meta)。pages 每项: idx/chars/text/fy_chars/img_ratio/error"""
    meta = {"pypdf": None, "pymupdf": None, "encrypted": False}
    if PdfReader is None:
        return [], {"error": "pypdf 不可用"}
    try:
        reader = PdfReader(pdf_path)
    except Exception as e:
        return [], {"error": "打不开: %s: %s" % (type(e).__name__, e)}
    try:
        meta["encrypted"] = bool(reader.is_encrypted)
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                pass
        n = len(reader.pages)
    except Exception as e:
        return [], {"error": "读页数失败: %s: %s" % (type(e).__name__, e)}

    doc = None
    if fitz is not None:
        try:
            doc = fitz.open(pdf_path)
        except Exception:
            doc = None

    pages = []
    for i in range(n):
        txt, err = pypdf_page_text(reader.pages[i])
        fy, ratio = (None, None)
        if doc is not None and i < doc.page_count:
            try:
                fy, ratio = fitz_page(doc[i])
            except Exception:
                fy, ratio = None, None
        pages.append({
            "idx": i + 1,
            "text": txt if txt is not None else "",
            "chars": len(txt) if txt is not None else 0,
            "fy_chars": len(fy) if fy is not None else None,
            "_fy": fy,
            "img_ratio": ratio,
            "error": err,
        })
    if doc is not None:
        try:
            doc.close()
        except Exception:
            pass
    return pages, meta


# ---------------------------------------------------------------- E2 凯撒位移
def shift_text(s, k):
    """把字母整体回退 k 位（k=0 原样）"""
    out = []
    for ch in s:
        if "a" <= ch <= "z":
            out.append(chr((ord(ch) - 97 - k) % 26 + 97))
        elif "A" <= ch <= "Z":
            out.append(chr((ord(ch) - 65 - k) % 26 + 65))
        else:
            out.append(ch)
    return "".join(out)


def fw_fraction(s):
    """虚词命中率 —— 未错位的英文学术文本通常 0.25~0.45, 错位后接近 0"""
    toks = re.findall(r"[A-Za-z]{2,}", s.lower())
    if not toks:
        return 0.0, 0
    hit = sum(1 for t in toks if t in FUNC_WORDS)
    return hit / len(toks), len(toks)


def detect_caesar(text):
    """返回 (是否位移, 最优位移, 命中率, 原样命中率)"""
    alpha = sum(1 for c in text if c.isalpha())
    if alpha < E2_MIN_ALPHA:
        return False, 0, 0.0, 0.0
    base, ntok = fw_fraction(text)
    if ntok < E2_MIN_TOKENS:
        return False, 0, 0.0, base
    best_k, best = 0, base
    for k in range(1, 26):
        sc, _ = fw_fraction(shift_text(text, k))
        if sc > best:
            best_k, best = k, sc
    ok = best_k != 0 and best >= E2_HIT_MIN and best >= E2_GAIN * base + 0.05
    return ok, best_k, best, base


# ---------------------------------------------------------------- E3/E4/E5
def check_e3(pages, i):
    """返回违例详情或 None"""
    if i < 0 or i >= len(pages):
        return None
    p = pages[i]
    if p["chars"] >= E3_MEDIAN_MIN:
        return None
    if p["img_ratio"] is not None and p["img_ratio"] > E3_IMG_MAX:
        return None                                       # 整页插图, 少字合理
    win = [q["chars"] for j, q in enumerate(pages)
           if j != i and abs(j - i) <= 2 and q["chars"] > 0]
    if len(win) < 2:
        return None
    med = sorted(win)[len(win) // 2]
    if med < E3_MEDIAN_MIN:
        return None
    if p["chars"] > E3_RATIO * med:
        return None
    return "字符数 %d, 邻页中位数 %d, 比值 %.2f" % (p["chars"], med, p["chars"] / med)


def check_e4(pypdf_text, fitz_text):
    """
    数字流对账。返回 (L1 差异, pypdf 数字位数, fitz 数字位数)。

    [实测校准] 起初按"数字 token 多重集"比对, 在 Bisicchia 2026 上 10 页误报:
    same table, pypdf 把相邻单元格粘成 "1005502000", MuPDF 输出 "100/550/2000"。
    差异来自**分词**, 不是丢字。改为剔除所有非数字字符后按位比对 —— 粘连、
    换行、上标拆出("0.013" vs "0.01"+"3")都不再影响, 同一 PDF 误报归零;
    而真正的丢字/重字(位数变化)仍然照抓。
    """
    if fitz_text is None:
        return None
    a = re.sub(r"\D", "", pypdf_text)
    b = re.sub(r"\D", "", fitz_text)
    l1 = sum(abs(a.count(d) - b.count(d)) for d in "0123456789")
    return l1, len(a), len(b)


def e4_tripped(diff, na, nb):
    if diff is None:
        return False
    base = max(na, nb)
    if base < 10:                 # 数字太少, 差几个也算不出比例, 不判
        return False
    return diff > max(E4_DIFF_ABS, E4_DIFF_RATIO * base)


# ---------------------------------------------------------------- 主检查
def check_one(pdf_path):
    pages, meta = read_pages(pdf_path)
    return check_one_from_pages(pdf_path, pages, meta)


def check_one_from_pages(pdf_path, pages, meta):
    if not pages:
        return {"pdf": pdf_path, "error": meta.get("error", "无页"),
                "pages": 0, "violations": [], "pageinfo": [], "summary":
                {r: 0 for r in ("E1", "E2", "E3", "E4", "E5")},
                "text_pages": 0, "blocking": True}

    violations = []
    pageinfo = []
    text_pages = 0

    for i, p in enumerate(pages):
        flags = []
        idx = p["idx"]
        txt = p["text"]

        # E1
        cid = len(CID_RE.findall(txt))
        if cid:
            flags.append("E1")
            violations.append({"rule": "E1", "page": idx, "severity": "fail",
                               "detail": "(cid:) 残留 %d 处" % cid})

        # E2
        caesar, k, best, base = detect_caesar(txt[:20000])
        if caesar:
            flags.append("E2")
            violations.append({"rule": "E2", "page": idx, "severity": "fail",
                               "detail": "疑似凯撒位移 %d: 虚词命中率 %.2f -> %.2f"
                                         % (k, base, best)})

        # E3
        e3 = check_e3(pages, i)
        if e3:
            flags.append("E3")
            violations.append({"rule": "E3", "page": idx, "severity": "warn",
                               "detail": "页字符数骤降: " + e3})

        # E4  双引擎对账（_fy 由 read_pages 挂上, 无 fitz 时为 None）
        e4 = check_e4(txt, p.get("_fy"))
        if e4 is not None:
            diff, na, nb = e4
            if e4_tripped(diff, na, nb):
                flags.append("E4")
                violations.append({"rule": "E4", "page": idx, "severity": "warn",
                                   "detail": "数字流对账差 %d 位 (pypdf %d / MuPDF %d)"
                                             % (diff, na, nb)})

        # E5
        if p["chars"] < E5_TEXT_MIN and \
                (p["img_ratio"] is None or p["img_ratio"] > E5_IMG_MIN):
            flags.append("E5")
            violations.append({"rule": "E5", "page": idx, "severity": "warn",
                               "detail": "无文本层: %d 字, 位图占比 %s"
                                         % (p["chars"],
                                            "未知" if p["img_ratio"] is None
                                            else "%.2f" % p["img_ratio"])})
        else:
            if p["chars"] >= E5_TEXT_MIN:
                text_pages += 1

        pageinfo.append({
            "page": idx,
            "chars": p["chars"],
            "fitz_chars": p["fy_chars"],
            "img_ratio": None if p["img_ratio"] is None else round(p["img_ratio"], 3),
            "flags": flags,
            "error": p["error"],
        })

    total = len(pages)
    by_rule = Counter(v["rule"] for v in violations)
    summary = {r: by_rule.get(r, 0) for r in ("E1", "E2", "E3", "E4", "E5")}
    blocking = is_blocking(summary, total, text_pages)

    return {
        "pdf": os.path.abspath(pdf_path),
        "pages": total,
        "encrypted": meta.get("encrypted", False),
        "text_pages": text_pages,
        "summary": summary,
        "blocking": blocking,
        "violations": violations,
        "pageinfo": pageinfo,
    }


def is_blocking(summary, total, text_pages):
    """什么情况才算"通篇不可提取"——单页警戒线不应阻断整条流程"""
    if total == 0:
        return True
    if text_pages == 0:
        return True
    if summary["E1"] and summary["E1"] / total > E1_PAGE_RATIO:
        return True
    if summary["E2"]:
        return True
    return False


# ---------------------------------------------------------------- 术语候选
def _norm(term):
    return re.sub(r"\s+", " ", term.strip()).strip(" ,.;:()[]")


def _add(store, term, page, signal, text, pos):
    t = _norm(term)
    if not t:
        return
    low = t.lower()
    rec = store.setdefault(t, {"count": 0, "pages": [], "signals": set(), "sample": ""})
    rec["count"] += 1
    if page not in rec["pages"]:
        rec["pages"].append(page)
    rec["signals"].add(signal)
    if not rec["sample"] and pos >= 0:
        rec["sample"] = text[max(0, pos - 40):pos + len(t) + 60].replace("\n", " ")


def _tail_phrase(s):
    """定义句左侧常常带一长串修饰语, 只取最后 1~4 个词"""
    words = [w for w in s.split() if w]
    if not words:
        return ""
    words = words[-4:]
    while words and words[0].lower() in STOP:
        words.pop(0)
    return " ".join(words)


def _ok_candidate(t):
    low = t.lower()
    if low in STOP:
        return False
    words = low.split()
    if not words:
        return False
    if all(w in STOP for w in words):
        return False
    if len(t) < 3 or len(t) > 60:
        return False
    if re.fullmatch(r"[\d\W]+", t):
        return False
    return True


def load_existing_glossary():
    """读 server/glossary/terms.csv（无表头 english,chinese, # 为注释）"""
    path = os.path.join(project_root(), "server", "glossary", "terms.csv")
    out = set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "," not in line:
                    continue
                en = line.split(",", 1)[0].strip().lower()
                if en:
                    out.add(en)
    except Exception:
        pass
    return out


def running_lines(pages, frac=0.5, min_pages=5):
    """
    找出页眉/页脚：每页首尾两行里, 在 >= frac 的页面重复出现的行。
    这些行会把作者名、期刊名、投稿声明刷成高频"术语", 必须先摘掉,
    否则 top10 里全是 "Giuseppe Bisicchia" 这种不是术语的东西。
    """
    if len(pages) < min_pages:
        return set()
    c = Counter()
    for p in pages:
        lines = [l.strip() for l in (p.get("_fy") or p["text"]).splitlines() if l.strip()]
        for l in set(lines[:2] + lines[-2:]):
            l2 = re.sub(r"^\d{1,4}\s+|\s+\d{1,4}$", "", l).strip()
            if len(l2) >= 4:
                c[l2.lower()] += 1
    th = frac * len(pages)
    return {k for k, v in c.items() if v >= th}


def strip_running(text, running):
    """把命中页眉/页脚的行从页文本里删掉"""
    if not running:
        return text
    keep = []
    for line in text.splitlines():
        l2 = re.sub(r"^\d{1,4}\s+|\s+\d{1,4}$", "", line.strip()).strip().lower()
        if l2 and l2 in running:
            continue
        keep.append(line)
    return "\n".join(keep)


def looks_like_bib(text):
    """参考文献页判定：一年一条, 15 个年份以上基本就是文献列表。
    这类页里的高频"候选"是作者名, 不是术语, 整页不参与候选统计。"""
    return len(YEAR_RE.findall(text)) >= 15


def term_candidates(pages, top=80):
    """
    术语挖掘优先用 MuPDF 的文本：pypdf 会把相邻词粘成 "theoptimal",
    拿它挖 n-gram 会挖出一堆不存在的词。pypdf 文本只用于 E1/E4 的交叉验证。
    """
    store = {}
    running = running_lines(pages)
    for p in pages:
        raw = p.get("_fy") or p["text"]
        if looks_like_bib(raw):
            continue
        txt = strip_running(raw, running)
        if not txt:
            continue
        page = p["idx"]

        for m in ACRONYM_RE.finditer(txt):
            t = m.group(0)
            if t.upper() in ACRONYM_SKIP or len(t) < 2 or t.isdigit():
                continue
            _add(store, t, page, "acronym", txt, m.start())

        for m in DEFINED_RE.finditer(txt):
            t = _tail_phrase(m.group(1))
            if t:
                _add(store, t, page, "defined_as", txt, m.start())

        for m in CAP_PHRASE_RE.finditer(txt):
            t = m.group(0)
            if t.split()[0].lower() in STOP:
                continue
            _add(store, t, page, "cap_phrase", txt, m.start())

        for m in HYPHEN_RE.finditer(txt):
            _add(store, m.group(0), page, "hyphen", txt, m.start())

        for m in NGram_RE.finditer(txt):
            words = m.group(0).split()
            for n in (3, 2):
                for i in range(len(words) - n + 1):
                    ph = words[i:i + n]
                    if any(w.lower() in STOP for w in ph):
                        continue
                    pos = txt.find(ph[0], m.start())
                    _add(store, " ".join(ph), page, "ngram", txt,
                         pos if pos >= 0 else m.start())

    existing = load_existing_glossary()
    out = []
    for t, rec in store.items():
        if not _ok_candidate(t):
            continue
        if t.lower() in existing:
            continue
        sig = rec["signals"]
        cnt = rec["count"]
        if not (cnt >= 2 or "defined_as" in sig):
            continue
        # 纯频次短语噪声大, 至少要出现 5 次才值得占一个候选位
        if sig == {"ngram"} and cnt < 5:
            continue
        score = math.log2(cnt + 1)
        if "acronym" in sig:
            score += 3.0
        if "defined_as" in sig:
            # 只出现过一次的定义句证据弱（也可能是解析粘连出来的伪短语），
            # 权重减半, 避免一次性的 "process" 压过真术语
            score += 5.0 if cnt >= 2 else 2.5
        if "cap_phrase" in sig:
            score += 1.5
        if "hyphen" in sig:
            score += 0.5
        if "ngram" in sig:
            score += 0.8
        if rec["pages"] and min(rec["pages"]) <= 2:
            score += 2.0
        if cnt >= 5:
            score += 1.0
        out.append({
            "term": t,
            "count": cnt,
            "pages": sorted(rec["pages"]),
            "signals": sorted(sig),
            "score": round(score, 2),
            "sample": rec["sample"],
            "zh": "",
            "source": "unresolved",
            "status": "unresolved",
        })

    out.sort(key=lambda e: (-e["score"], -e["count"], e["term"]))
    return out[:top]


# ---------------------------------------------------------------- 输出
def write_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def report_text(res, cands, outdir):
    L = []
    L.append("提取层体检: %s" % os.path.basename(res["pdf"]))
    L.append("（只判「抠出来的字干不干净」；解析器风险/跳页建议见 pre_check.py，两者不重复）")
    L.append("页数 %d, 有文本层 %d 页, 加密 %s"
             % (res["pages"], res.get("text_pages", 0),
                "是" if res.get("encrypted") else "否"))
    if res.get("error"):
        L.append("致命: " + res["error"])
        return "\n".join(L)
    s = res["summary"]
    L.append("门禁命中: E1 %d 页 / E2 %d 页 / E3 %d 页 / E4 %d 页 / E5 %d 页"
             % (s["E1"], s["E2"], s["E3"], s["E4"], s["E5"]))
    L.append("-" * 78)
    if res["violations"]:
        for v in res["violations"]:
            L.append("%-3s %-4s p%-4d %s" % (v["rule"], v["severity"], v["page"], v["detail"]))
    else:
        L.append("五条门禁全部通过")
    L.append("-" * 78)
    L.append("术语候选 %d 条 (top 截断后), 全部 status=unresolved, 待人工确认"
             % len(cands))
    for c in cands[:10]:
        L.append("  %-34s 频次 %-3d 分 %-5s %s"
                 % (c["term"], c["count"], c["score"], ",".join(c["signals"])))
    L.append("-" * 78)
    L.append("结论: " + ("BLOCKED（通篇不可提取, 需换解析器/OCR）"
                         if res["blocking"] else "PASS（提取层可用, 单页警戒见上）"))
    L.append("产物目录: " + outdir)
    return "\n".join(L)


def export_csv(glossary_path, out_path):
    """只导已填 zh 的条目, 输出 english,chinese，可直接并入 terms.csv"""
    with open(glossary_path, encoding="utf-8") as f:
        g = json.load(f)
    rows = [e for e in g["entries"] if (e.get("zh") or "").strip()]
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("# 由 pre_extract_check.py 导出；来源 %s\n" % os.path.basename(glossary_path))
        for e in rows:
            f.write("%s,%s\n" % (e["en"], e["zh"].strip()))
    return len(rows)


def main():
    ap = argparse.ArgumentParser(description="PDF 提取层门禁 + 术语候选（零 API 成本）")
    ap.add_argument("pdf", nargs="?", default=None, help="PDF 路径，缺省取最新上传件")
    ap.add_argument("--out", default=None, help="产物目录，缺省 review/pre_extract_<pdf名>")
    ap.add_argument("--top", type=int, default=80, help="术语候选保留条数（默认 80）")
    ap.add_argument("--export-csv", default=None, metavar="PATH",
                    help="把 glossary.json 里已填 zh 的条目导出为 english,chinese")
    ap.add_argument("--quiet", action="store_true", help="只写文件，不打印明细")
    args = ap.parse_args()

    if args.export_csv:
        src = args.pdf or os.path.join(review_dir(), "glossary.json")
        if not os.path.isfile(src):
            print("找不到 glossary.json: %s" % src, file=sys.stderr)
            sys.exit(2)
        n = export_csv(src, args.export_csv)
        print("导出 %d 条 -> %s" % (n, args.export_csv))
        return

    pdf = args.pdf or find_latest_pdf()
    if not pdf or not os.path.isfile(pdf):
        print("找不到 PDF: %r" % pdf, file=sys.stderr)
        sys.exit(2)

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = re.sub(r"[^\w\-]+", "_", os.path.splitext(os.path.basename(pdf))[0])[:40]
    outdir = args.out or os.path.join(review_dir(), OUT_PREFIX + base)
    os.makedirs(outdir, exist_ok=True)

    pages, meta = read_pages(pdf)
    res = check_one_from_pages(pdf, pages, meta)
    res["generated_at"] = stamp

    cands = term_candidates(pages, top=args.top)
    glossary = {
        "_usage": "填 zh 后运行 --export-csv 导出 english,chinese，可直接并入 "
                  "server/glossary/terms.csv；source 取值 termonline / iec_electropedia "
                  "/ cnki_corpus / unresolved",
        "pdf": res["pdf"],
        "generated_at": stamp,
        "total": len(cands),
        "entries": [{"en": c["term"], "zh": c["zh"], "source": c["source"],
                     "status": c["status"], "count": c["count"],
                     "pages": c["pages"], "signals": c["signals"],
                     "score": c["score"]} for c in cands],
    }
    cand_doc = {"pdf": res["pdf"], "generated_at": stamp,
                "total": len(cands), "candidates": cands}

    write_json(os.path.join(outdir, "gate_report.json"), res)
    write_json(os.path.join(outdir, "glossary_candidates.json"), cand_doc)
    write_json(os.path.join(outdir, "glossary.json"), glossary)

    txt = report_text(res, cands, outdir)
    with open(os.path.join(outdir, "gate_report.txt"), "w", encoding="utf-8") as f:
        f.write(txt + "\n")
    if not args.quiet:
        print(txt)

    sys.exit(1 if res["blocking"] else 0)


if __name__ == "__main__":
    main()
