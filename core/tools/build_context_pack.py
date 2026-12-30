# -*- coding: utf-8 -*-
"""build_context_pack.py — 文档画像(全书一次模型调用)

为什么值得花这一次调用: 逐段翻译时模型看不到全篇, 于是每段都自己猜"这篇讲什么、
读者是谁、被动语态要不要保留"。猜错的代价是全文风格漂移(前几段"本研究将…", 后面
"我们做了…"), 而这种漂移**确定性校验一条也抓不到**。所以先在全书范围内定一次调,
后续每批把这份画像原样注入 prompt, 让模型在每一段都做同一个决定。

输入:
  * 分段载荷(inbox/<篇名>.txt, seg_export 产物, `#S` 块 + `⋮` 跨页标记)
  * gate_report.json(可选, pre_extract_check 产物; 只用来告诉模型"哪些是解析噪声")
输出:
  review/context_pack_<篇名>/context_pack.json   结构化画像
  review/context_pack_<篇名>/prompt.txt          实际发出的 prompt(可复制粘贴复现)

--dry-run: 只产出 prompt.txt 并把 prompt 打到 stdout, 不发请求(零成本试跑)。
"""
import argparse
import datetime
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import llm_api as L                                    # noqa: E402
import seg_import as SI                                # noqa: E402

OUT_PREFIX = "context_pack_"
HEAD_N, MID_N, TAIL_N = 8, 6, 4        # 抽样段数: 头重(定调)中(主体)尾(结论)轻
SEG_MAX = 420                          # 单段截断字数
PROMPT_CHAR_BUDGET = 14000             # 抽样总字数上限, 防止长文把 prompt 撑爆
BIB_YEARS = 8                          # 单段 >=8 个四位年份 -> 视为参考文献段, 不抽样
MATH_SYMBOLS = set("∈∑∏√≤≥≠≈±×÷→←↔∞∫∂∇∝∘⊕⊗⟨⟩∞⊂⊆∪∩∀∃¬∧∨≈≡≜")
STOP_HEAD = ("abstract", "摘要", "keywords", "关键词", "introduction", "引言")

REQUIRED = ("domain", "document_type", "register", "style_notes", "pitfalls")

PROMPT_HEAD = """你在为一条学术论文翻译流水线做**译前文档画像**。下面是从正文里抽的若干段原文(已略去图表与参考文献)。
只依据这些材料判断, 不要补充你记忆里关于这个话题的一般知识; 拿不准就写"不确定"。

请输出**一个 JSON 对象**(不要 markdown 围栏、不要解释), 字段如下:

{
  "domain": "学科领域, 中文, 尽量具体(如: 多智能体强化学习 / 电力电子变换器)",
  "subfield": "更细的分支, 没有就给空串",
  "document_type": "期刊论文 | 会议论文 | 预印本 | 综述 | 学位论文 | 技术报告",
  "reader": "目标读者画像, 一句话(决定术语深浅: 同行可直用行话, 泛读者需展开)",
  "register": "语域, 一句话(如: 学术书面语, 偏正式, 少用第一人称)",
  "translation_policy": {
    "voice": "被动/主动怎么处理, 一句话",
    "sentence_split": "长句怎么断, 一句话",
    "term_handling": "英文术语首次出现要不要括注原文, 一句话",
    "math_handling": "行内符号与变量名怎么处理, 一句话"
  },
  "terminology": [
    {"en": "原文英文术语", "zh": "建议译名", "note": "为什么这么译 / 易错点"}
  ],
  "style_notes": ["贯穿全文的写法约定, 3-6 条"],
  "pitfalls": ["这篇最容易被译错的地方, 3-6 条(如: 某个词在此领域是术语而非日常义)"],
  "sample_paragraph": {"src": "从下面材料里挑一段完整的原文(照抄, 不要改)", "zh": "该段的中文示范译文"}
}

terminology 只收**原文里反复出现且译法有分歧**的名词性术语, 12-30 条; 纯人名、机构名、
通用词(如 model / data)不要收。sample_paragraph 必须是材料里真实存在的段落, 不要自造。

"""


def review_dir():
    return os.path.join(L.PROJ, "server", "translated", "review")


def load_segments(payload_path):
    """-> [(段号, 正文)]; 引导文字由 parse_blocks 丢弃, 不会混进抽样。"""
    with io.open(payload_path, encoding="utf-8") as f:
        raw = f.read()
    blocks = SI.parse_blocks(raw)          # {int 段号: 正文}
    import translation_memory as TM
    import paper_rules as PR
    codes=PR.current(TM.base(),blocks)
    return [(str(k), t.strip()) for k, t in sorted(blocks.items()) if t.strip() and k not in codes]


def _is_bib(text):
    return len(re.findall(r"\b(19|20)\d{2}\b", text)) >= BIB_YEARS


def sample(segments):
    """头/中/尾三段抽样, 跳过参考文献段与过短段(过短段没有风格信息)。"""
    pool = [(k, t) for k, t in segments if not _is_bib(t) and len(t) >= 60]
    if not pool:
        pool = [(k, t) for k, t in segments if t.strip()]
    n = len(pool)
    picked, seen = [], set()

    def take(idx):
        if not (0 <= idx < n):
            return
        k, t = pool[idx]
        if k in seen:
            return
        seen.add(k)
        picked.append((k, t[:SEG_MAX]))

    for i in range(min(HEAD_N, n)):
        take(i)
    for i in range(max(0, n // 2 - MID_N // 2), min(n, n // 2 + MID_N // 2 + MID_N % 2)):
        take(i)
    for i in range(max(0, n - TAIL_N), n):
        take(i)

    # 字数预算: 超了从中间开始砍(头尾信息量最大)
    total = sum(len(t) for _, t in picked)
    if total > PROMPT_CHAR_BUDGET:
        cut = []
        budget = PROMPT_CHAR_BUDGET
        for k, t in picked:
            if budget - len(t) >= 0 or not cut:
                cut.append((k, t))
                budget -= len(t)
        picked = cut
    return picked


def doc_facts(segments, gate):
    """确定性事实(不靠模型): 段数/字数/页码/公式密度/解析告警。"""
    chars = sum(len(t) for _, t in segments)
    math_chars = sum(1 for _, t in segments for ch in t if ch in MATH_SYMBOLS)
    facts = {
        "segments": len(segments),
        "chars": chars,
        "math_symbol_ratio": round(math_chars / max(1, chars), 4),
        "pages": None,
        "gate_summary": None,
        "gate_blocking": None,
        "gate_violations": 0,
    }
    if isinstance(gate, dict):
        facts["pages"] = gate.get("pages")
        facts["gate_summary"] = gate.get("summary")
        facts["gate_blocking"] = gate.get("blocking")
        facts["gate_violations"] = len(gate.get("violations") or [])
    return facts


def build_prompt(picked, facts):
    lines = [PROMPT_HEAD, "【确定性事实(由脚本统计, 可直接采信)】"]
    lines.append("- 正文段数 %d, 提取字符数 %d, PDF 页数 %s"
                 % (facts["segments"], facts["chars"], facts["pages"] or "未知"))
    lines.append("- 数学符号占比 %.2f%%(高于 8%% 通常意味着公式密集, 需逐符号核对)"
                 % (facts["math_symbol_ratio"] * 100))
    if facts["gate_summary"]:
        lines.append("- 提取门禁 E1..E5 命中数: %s, 是否阻断: %s, 明细条数: %d"
                     % (json.dumps(facts["gate_summary"], ensure_ascii=False),
                        facts["gate_blocking"], facts["gate_violations"]))
    lines.append("- 抽样共 %d 段, 每段最多 %d 字; 段首的编号仅供参考, 不要写进输出"
                 % (len(picked), SEG_MAX))
    lines.append("\n【原文抽样】")
    for k, t in picked:
        lines.append("--- 段 %s ---" % k)
        lines.append(t.replace("\n", " "))
    return "\n".join(lines) + "\n"


def normalize(obj, facts):
    """补齐缺字段并做类型兜底 —— 画像要逐条注入后续 prompt, 缺字段会让下游每处都要判空。"""
    out = {}
    for k in ("domain", "subfield", "document_type", "reader", "register"):
        v = obj.get(k)
        out[k] = v.strip() if isinstance(v, str) else ("" if v is None else str(v))
    if not out["document_type"]:
        out["document_type"] = "不确定"
    if not out["register"]:
        out["register"] = "学术书面语"
    pol = obj.get("translation_policy")
    out["translation_policy"] = pol if isinstance(pol, dict) else {}
    for k in ("voice", "sentence_split", "term_handling", "math_handling"):
        v = out["translation_policy"].get(k)
        out["translation_policy"][k] = v.strip() if isinstance(v, str) else ""

    terms = []
    for it in (obj.get("terminology") or []):
        if not isinstance(it, dict):
            continue
        en = str(it.get("en") or "").strip()
        zh = str(it.get("zh") or "").strip()
        if en and zh and len(en) <= 80 and len(zh) <= 40:
            terms.append({"en": en, "zh": zh,
                          "note": str(it.get("note") or "").strip()[:120]})
    out["terminology"] = terms[:40]

    for k in ("style_notes", "pitfalls"):
        v = obj.get(k)
        out[k] = [str(x).strip()[:160] for x in v if str(x).strip()][:8] \
            if isinstance(v, list) else []

    sp = obj.get("sample_paragraph")
    if isinstance(sp, dict) and str(sp.get("src") or "").strip():
        out["sample_paragraph"] = {"src": str(sp["src"]).strip()[:900],
                                   "zh": str(sp.get("zh") or "").strip()[:600]}
    else:
        out["sample_paragraph"] = {"src": "", "zh": ""}

    out["facts"] = facts
    out["generated_at"] = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out["model"] = L.config(need_key=False)["model"]
    return out


def report(obj):
    """人读摘要 —— 画像错了后面全错, 这个文件是给人过目的第一道。"""
    pol = obj.get("translation_policy") or {}
    lines = ["领域: %s / %s" % (obj["domain"] or "?", obj["subfield"] or "-"),
             "体裁: %s | 语域: %s" % (obj["document_type"], obj["register"]),
             "读者: %s" % (obj["reader"] or "-"),
             "",
             "翻译口径:",
             "  语态: %s" % (pol.get("voice") or "-"),
             "  断句: %s" % (pol.get("sentence_split") or "-"),
             "  术语: %s" % (pol.get("term_handling") or "-"),
             "  公式: %s" % (pol.get("math_handling") or "-"),
             "",
             "术语(%d):" % len(obj["terminology"])]
    for t in obj["terminology"]:
        lines.append("  %s = %s%s" % (t["en"], t["zh"],
                                      ("   # " + t["note"]) if t["note"] else ""))
    lines.append("\n写法约定:")
    lines += ["  - " + s for s in obj["style_notes"]] or ["  -"]
    lines.append("\n易错点:")
    lines += ["  - " + s for s in obj["pitfalls"]] or ["  -"]
    if obj["sample_paragraph"]["src"]:
        lines += ["\n示范段:",
                  "  EN: " + obj["sample_paragraph"]["src"][:300],
                  "  ZH: " + obj["sample_paragraph"]["zh"][:300]]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="文档画像: 分段载荷 -> context_pack.json")
    ap.add_argument("payload", help="inbox/<篇名>.txt (seg_export 产出的分段载荷)")
    ap.add_argument("--gate", default=None, help="gate_report.json 路径(可选)")
    ap.add_argument("--out", default=None, help="产物目录, 缺省 review/context_pack_<篇名>")
    ap.add_argument("--dry-run", action="store_true", help="只产出 prompt, 不调 API")
    ap.add_argument("--force", action="store_true", help="已有 context_pack.json 也重做")
    args = ap.parse_args()

    if not os.path.isfile(args.payload):
        print("找不到分段载荷: %s" % args.payload, file=sys.stderr)
        sys.exit(2)

    stem = re.sub(r"[^\w\-]+", "_", os.path.splitext(os.path.basename(args.payload))[0])[:40]
    outdir = args.out or os.path.join(review_dir(), OUT_PREFIX + stem)
    pack_path = os.path.join(outdir, "context_pack.json")
    if os.path.isfile(pack_path) and not args.force and not args.dry_run:
        print("已有画像, 跳过(要重做加 --force): %s" % pack_path)
        return

    segments = load_segments(args.payload)
    if not segments:
        print("载荷里没有可用的 `#S` 段: %s" % args.payload, file=sys.stderr)
        sys.exit(2)

    gate = None
    if args.gate and os.path.isfile(args.gate):
        try:
            with io.open(args.gate, encoding="utf-8") as f:
                gate = json.load(f)
        except Exception as e:
            print("[warn] gate_report 读不了(%s), 画像里不带解析事实" % e, file=sys.stderr)

    facts = doc_facts(segments, gate)
    picked = sample(segments)
    import domain_terms as DT
    prompt = '用户选择的翻译领域：'+DT.saved_plan()['domain']+'。通用时依原文判断，自动术语仅作候选。\n'+build_prompt(picked, facts)

    os.makedirs(outdir, exist_ok=True)
    with io.open(os.path.join(outdir, "prompt.txt"), "w", encoding="utf-8") as f:
        f.write(prompt)

    if args.dry_run:
        print(prompt)
        print("\n[dry-run] 抽样 %d 段 / prompt %d 字, 已写 %s"
              % (len(picked), len(prompt), os.path.join(outdir, "prompt.txt")),
              file=sys.stderr)
        return

    print("调用模型生成长文档画像(%d 段抽样, prompt %d 字)…" % (len(picked), len(prompt)))
    text = L.chat(prompt, temperature=0.2, thinking=False)
    obj, err = L.parse_json_object(text)
    if obj is None:
        with io.open(os.path.join(outdir, "raw_reply.txt"), "w", encoding="utf-8") as f:
            f.write(text)
        print("画像解析失败: %s(原始回包已存 raw_reply.txt)" % err, file=sys.stderr)
        sys.exit(1)

    pack = normalize(obj, facts)
    missing = [k for k in REQUIRED if not pack.get(k)]
    if missing:
        print("[warn] 画像缺字段(已用默认值兜底): %s" % ", ".join(missing), file=sys.stderr)

    with io.open(pack_path, "w", encoding="utf-8") as f:
        json.dump(pack, f, ensure_ascii=False, indent=2)
    with io.open(os.path.join(outdir, "context_pack.txt"), "w", encoding="utf-8") as f:
        f.write(report(pack))

    print(report(pack))
    print("\n-> %s" % pack_path)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
