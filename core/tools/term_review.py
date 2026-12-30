# -*- coding: utf-8 -*-
"""term_review.py — S2: 候选表 -> 人审表(terms.md) -> 篇级术语账本

为什么单独一步: candidates.md 是机器视角, 一行一堆数字, 人看了也下不了判断。
人只需要回答一件事 —— 这个英文在**这一篇**里译成什么。所以人审表把候选压成
三列待填(建议中文/其他写法/决定), 其余信息降级为参考列 + 上下文附录。

产物:
  review/terms_<篇名>/terms.md        人填这张(默认留空, 不预填, 免得被顺手盖章)
  server/glossary/<篇名>.csv          编译产物: `en,zh` 两列, 可直接当 --glossary
  review/terms_<篇名>/ledger.json     编译产物: 含别名/决定/段号, 给 S4 复验与 S5 替换

用法:
  python tools/term_review.py inbox/egophys2026.txt
  python tools/term_review.py --compile inbox/egophys2026.txt
"""
import argparse
import collections
import datetime
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import term_candidates as TC                          # noqa: E402
import translate_batch as T                           # noqa: E402
import verify as V                                    # noqa: E402

GLOSSARY_DIR = os.path.join(T.PROJ, "server", "glossary")
DECISIONS = ("采用", "改写", "保留英文", "dnt")
COLS = ("#", "英文", "段数", "首见", "译法线索", "疑似缺位",
        "建议中文", "其他写法(段号)", "你的决定")
MANUAL_FROM = 1000          # 表尾手工补的词从这里开始编号, 一眼能看出是补的
CTX_MAX = 320               # 上下文附录里单行截断长度


# ------------------------------------------------------------------ 定位
def doc_dir(payload):
    name = TC._safe_name(os.path.splitext(os.path.basename(payload))[0])
    return os.path.join(TC.REVIEW_DIR, "terms_%s" % name), name


def _cell(s):
    return str(s if s is not None else "").replace("|", "/").replace("\n", " ").strip()


# ------------------------------------------------------------------ 出人审表
def _sentence_at(text, en):
    m = V._term_re(en).search(text or "")
    if not m:
        return ""
    pos = m.start()
    lo, hi = text.rfind(". ", 0, pos), text.find(". ", m.end())
    lo = 0 if lo < 0 else lo + 2
    hi = len(text) if hi < 0 else hi + 1
    s = text[lo:hi].replace("\n", " ").strip()
    return s if len(s) <= CTX_MAX else s[:CTX_MAX] + "…"


def _first_zh_sentence(text):
    """译段里没有英文原词(已译掉了)时的兜底: 取第一句中文, 别把整段摘要糊上去。"""
    m = re.search(r"[^。！？]{10,}?[。！？]", text or "")
    s = m.group(0) if m else (text or "")
    return s if len(s) <= CTX_MAX else s[:CTX_MAX] + "…"


def write_terms(outdir, data, blocks):
    items = data["candidates"]
    dst = V.load_blocks(data["dst"]) if data.get("dst") and os.path.isfile(data["dst"]) else {}
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        "# 篇级术语人审 — %s" % os.path.basename(data["payload"]),
        "",
        "源: `%s`  " % data["payload"],
        "译: `%s`  " % (data.get("dst") or "(无, 只有单语线索)"),
        "候选 %d 条 | 生成 %s | 由 S1 纯规则抽取, 只做提示, 逐条要你判" % (len(items), stamp),
        "",
        "## 怎么填",
        "",
        "只改最后三列, 前面的列是给你判断用的参考。",
        "",
        "| 你想做什么 | 建议中文 | 你的决定 |",
        "|---|---|---|",
        "| 线索里的译名对 | 留空或抄一遍 | `采用` |",
        "| 换一个译名 | 写你要的 | `改写` |",
        "| 不译, 保留英文 | 留空 | `保留英文` |",
        "| 这词在这篇里不是术语 | 留空 | `dnt` |",
        "",
        "- `采用`/`改写` 必须填「建议中文」, 否则编译报错 —— 不留含糊行。",
        "- 「其他写法」= 全文允许的别的中文写法, 用 `;` 分隔, 可带段号如 `(#S12)`; 编译时会剥掉段号。",
        "- 「疑似缺位」= 该段既没出现线索写法、也没保留英文原词。`-` 表示**没有线索, 无法判断**,"
        " 不是「没问题」。",
        "- 表里漏了的词, 自己在表尾加行, `#` 从 %d 起, 英文必须填。" % MANUAL_FROM,
        "- 填完编译: `python tools/term_review.py --compile %s`" % data["payload"],
        "",
        "## 待填表",
        "",
        "| " + " | ".join(COLS) + " |",
        "|" + "|".join(["---"] * len(COLS)) + "|",
    ]
    for i, it in enumerate(items, 1):
        hints = "; ".join("%s(%s,%.0f%%)" % (h["zh"], h["src"], 100 * h["cov"])
                          for h in it["hints"]) or "-"
        if it["missing"] is None:
            miss = "-"
        else:
            miss = ",".join("#S%d" % k for k in it["missing"][:8]) or "无"
            if len(it["missing"]) > 8:
                miss += " 等%d段" % len(it["missing"])
        lines.append("| %d | %s | %d | #S%d | %s | %s |  |  |  |" % (
            i, _cell(it["en"]), len(it["segs"]), it["segs"][0], _cell(hints), _cell(miss)))

    lines += ["", "## 上下文", "",
              "首见段原句 + 对应译文, 用来判断这个词该不该单列、该译成什么。", ""]
    for i, it in enumerate(items, 1):
        k = it["segs"][0]
        lines.append("**#%d %s** — #S%d, 共 %d 段" % (i, it["en"], k, len(it["segs"])))
        lines.append("")
        lines.append("- EN: %s" % (_sentence_at(blocks.get(k), it["en"]) or "(未取到)"))
        if dst.get(k):
            zt = (dst.get(k) or "").replace("\n", " ")
            lines.append("- ZH: %s" % (_sentence_at(zt, it["en"]) or _first_zh_sentence(zt) or "(空段)"))
        lines.append("")

    os.makedirs(outdir, exist_ok=True)
    path = os.path.join(outdir, "terms.md")
    with io.open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip("\n") + "\n")
    return path


# ------------------------------------------------------------------ 读回人审表
def parse_terms(md_path):
    """-> [row dict]; 表外的附录段落一律不读, 只认 9 列的表格行。"""
    rows, ncol_bad, inside = [], 0, False
    with io.open(md_path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            s = line.strip()
            if s.startswith("## "):
                # 只认 `## 待填表` 这一段; 上面的「怎么填」也是表格, 不能混进来
                inside = s.startswith("## 待填表")
                continue
            if not inside or not s.startswith("|") or not s.endswith("|"):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if not cells[0].isdigit():
                if cells[0].startswith("-") or cells[0] in ("#", ""):
                    continue                       # 表头/分隔行
                ncol_bad += 1                      # 手改时多了 `|`, 列会整体错位
                continue
            if len(cells) != len(COLS):
                ncol_bad += 1
                continue
            rows.append({"line": n, "no": int(cells[0]), "en": cells[1],
                         "zh": cells[6], "alias": cells[7], "decision": cells[8]})
    return rows, ncol_bad


ALIAS_SPLIT = re.compile(r"[;；]")
SEG_NO = re.compile(r"[（(][^）)]*[）)]")


def _aliases(raw):
    out = []
    for part in ALIAS_SPLIT.split(raw or ""):
        a = SEG_NO.sub("", part).strip(" -")
        if a and a not in out:
            out.append(a)
    return out


def compile_terms(md_path, name, out_csv):
    rows, ncol_bad = parse_terms(md_path)
    stat = collections.Counter()
    errs, ledger, seen = [], [], {}
    for r in rows:
        if not r["en"]:
            errs.append("第 %d 行: 英文为空" % r["line"])
            continue
        d = r["decision"].strip()
        if not d:
            stat["未审"] += 1
            continue
        if d not in DECISIONS:
            errs.append("第 %d 行 %s: 决定只能是 %s, 现在是「%s」"
                        % (r["line"], r["en"], "/".join(DECISIONS), d))
            continue
        if d in ("采用", "改写") and not r["zh"]:
            errs.append("第 %d 行 %s: 决定「%s」必须填建议中文" % (r["line"], r["en"], d))
            continue
        low = r["en"].lower()
        if low in seen:
            errs.append("第 %d 行 %s: 与第 %d 行重复" % (r["line"], r["en"], seen[low]))
            continue
        seen[low] = r["line"]
        stat[d] += 1
        # 「保留英文」写成 en==zh: 现有读取端(load_glossary)只认两列,
        # 这样写等于告诉下游「原样保留」, 且 V5 查 en 必然命中。
        zh = r["en"] if d == "保留英文" else r["zh"]
        if d != "dnt":
            ledger.append({"en": r["en"], "zh": zh, "decision": d,
                           "aliases": _aliases(r["alias"]), "no": r["no"]})

    if ncol_bad:
        errs.append("有 %d 行表格列数不是 %d, 已跳过(可能手改时多了 `|`)" % (ncol_bad, len(COLS)))
    if errs:
        print("[编译失败] %d 处问题:" % len(errs))
        for e in errs:
            print("  " + e)
        return 1
    if not ledger:
        print("[编译失败] 一条有效决定都没有, 不写空账本")
        return 1

    os.makedirs(os.path.dirname(out_csv), exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    head = [
        "# 篇级术语账本: %s" % name,
        "# 由 review/terms_%s/terms.md 编译(%s)。改词请改 terms.md 再重编, 别直接改这里。" % (name, stamp),
        "# 两列: 英文,中文。中文 == 英文 表示「保留英文不译」。",
    ]
    with io.open(out_csv, "w", encoding="utf-8") as f:
        f.write("\n".join(head) + "\n\n")
        for it in ledger:
            f.write("%s,%s\n" % (it["en"], it["zh"]))

    lpath = os.path.join(TC.REVIEW_DIR, "terms_%s" % name, "ledger.json")
    with io.open(lpath, "w", encoding="utf-8") as f:
        f.write(json.dumps({"payload": name, "generated": stamp, "terms": ledger},
                           ensure_ascii=False, indent=2))

    print("[compile] %s: 入库 %d" % (name, len(ledger)))
    for d in DECISIONS:
        if stat[d]:
            print("  %-6s %d" % (d, stat[d]))
    if stat["未审"]:
        print("  未审   %d  (留空的行不入库)" % stat["未审"])
    print("[out] %s" % out_csv)
    print("[out] %s" % lpath)
    return 0


def main():
    ap = argparse.ArgumentParser(description="S2 人审表 / 账本编译")
    ap.add_argument("payload", help="inbox/<篇名>.txt")
    ap.add_argument("--compile", action="store_true", help="读回 terms.md 编译成账本")
    ap.add_argument("--force", action="store_true", help="terms.md 已存在时覆盖(会清空已填内容)")
    ap.add_argument("--csv", default="", help="账本输出路径, 默认 server/glossary/<篇名>.csv")
    args = ap.parse_args()

    outdir, name = doc_dir(args.payload)
    md = os.path.join(outdir, "terms.md")
    out_csv = args.csv or os.path.join(GLOSSARY_DIR, "%s.csv" % name)

    if args.compile:
        if not os.path.isfile(md):
            print("[输入错误] 找不到 %s; 先跑一次不带 --compile 的生成" % md)
            return 2
        return compile_terms(md, name, out_csv)

    cpath = os.path.join(outdir, "candidates.json")
    if not os.path.isfile(cpath):
        print("[输入错误] 找不到 %s; 先跑 tools/term_candidates.py" % cpath)
        return 2
    if os.path.isfile(md) and not args.force:
        print("[跳过] %s 已存在(可能已填), 要重建请加 --force" % md)
        return 0
    with io.open(cpath, encoding="utf-8") as f:
        data = json.load(f)
    if not os.path.isfile(args.payload):
        print("[输入错误] 找不到载荷: %s" % args.payload)
        return 2
    path = write_terms(outdir, data, V.load_blocks(args.payload))
    print("[review] %s: %d 条待判" % (name, len(data["candidates"])))
    print("[out] %s" % path)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
