# -*- coding: utf-8 -*-
"""review_digest.py — 人工审核清单聚合器(只读既有产物, 零模型 / 零网络)

为什么单独一件: ④ 校验已经产出 report.json / repair.json / v7_terms.md /
translate_log.json, 但它们是**机器视角**的报告; 人要的是「我该看哪几段、看什么、
做什么决定」。本件只做读取、去重、分桶、抽检与排版, 不调用模型、不改写译文、
不写术语表、**不产生放行结论**。

长篇口径(与 reviewer.py 的「前 N 条」刻意不同):
  - 分桶限额: error / note / sample 各设上限, 超额的**不丢弃**, 全量写进
    review_digest_all.json, 只在人读视图里记「未展示 N 条」—— 前 N 条截断
    会让长篇系统性地漏掉后半篇。
  - 抽检两分制: 固定回归样本(跨次可比) + 随机种子抽检(种子当次落盘)。
    固定种子会被流程适应(优化目标漂成「别进清单」), 随机种子则由快照保证可复现。
  - 显式覆盖率与未覆盖段: 清单干净 ≠ 译稿正确。V7 是「下限」, 抓不到
    「换了写法且从不括注」的漂移, 所以覆盖率必须可见、不可隐藏。

输入(路径全部显式给, 不靠目录猜测 —— verify 报告在 run_<篇名>/attempts/<n>/
verify_<轮>/, translate_log.json 在 api_<篇名>/, 两者不同目录):
  --payload        载荷 (#S 块)                        [必需]
  --dst            API 交件 (#S 块)                    [必需]
  --verify-dir     verify 报告目录, 可重复给多轮       [必需, 至少一个]
  --translate-log  translate_batch 的日志             [必需]
  --ledger         篇级术语账本 ledger.json           [可选]

产物(默认落在 server/translated/review/review_digest_<篇名>/):
  review_digest.md        人读: 分桶 + 批次 + 默认折叠的双栏片段
  review_digest.tsv       批量勾选: batch/seg/.../action
  review_digest_all.json  **全量**条目(不限额), 供查证
  review_digest.meta.json seed / 上限 / 覆盖率 / 输入路径(可复现快照)

退出码: 0 生成成功; 2 输入缺失或解析失败(fail-closed, 不静默降级)。
"""
import argparse
import datetime
import io
import json
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import seg_import as SI                                # noqa: E402

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REVIEW_DIR = os.path.join(PROJ, "server", "translated", "review")

SNIPPET_MAX = 180       # 双栏只放触发片段, 不内嵌全文译文
FIXED_N = 10            # 固定回归样本数(跨次可比)
BATCH_SIZE = 25         # 一屏/一批条数(第 6 步单篇实测后可调, 这里只是缺省)
SAMPLE_RATIO = 0.02     # 随机抽检比例
SAMPLE_MIN = 20          # 随机抽检下限(短篇按篇幅缩放), 防止 2% 只抽到 3 段形同虚设
SAMPLE_CAP = 40         # 随机抽检封顶
# 2026-11-07 用三档缺陷密度的真实报告(0 / 8 / 148 violations, 165 段)标定:
#   覆盖率与展示上限**解耦**(三档 caps 的覆盖率逐字相同), 缩小限额只减少人要看的条数;
#   A(60/30/40) 异常稿 63 条/3 批, B(30/20/25) 33 条/2 批, C(20/15/20) 23 条/1 批。
#   取 B 为缺省; 快速审可传 --cap-* 降到 C, 需细查可升到 A。全量始终落盘。
DEFAULT_CAPS = {"error": 30, "note": 20, "sample": 25}
SEVERITY_ORDER = {"error": 0, "note": 1, "sample": 2}
RULE_WEIGHT = {"V1": 0, "V2": 1, "V3": 2, "V4": 3, "V5": 4, "V6": 5, "V7": 6}
TSV_COLS = ("batch", "seg", "severity", "signal", "reason", "source",
            "translation", "suggest", "strict", "locator", "action")


class DigestError(RuntimeError):
    """输入缺失/格式不对 —— fail-closed, 不静默出一份看似干净的清单。"""


# ------------------------------------------------------------------ 读输入
def _read_json(path, required=True):
    if not path or not os.path.isfile(path):
        if required:
            raise DigestError("找不到必需产物: %s" % (path or "(未给路径)"))
        return {}
    try:
        with io.open(path, encoding="utf-8") as f:
            return json.load(f)
    except (ValueError, OSError) as e:
        if required:
            raise DigestError("解析失败 %s: %s" % (path, e))
        return {}


def read_blocks(path):
    """载荷/交件 -> {int 段号: 文本}; 复用 seg_import 的切块口径, 不另写解析器。"""
    if not os.path.isfile(path):
        raise DigestError("找不到必需产物: %s" % path)
    with io.open(path, encoding="utf-8-sig") as f:
        raw = SI.parse_blocks(f.read())
    out = {}
    for k, v in raw.items():
        try:
            out[int(k)] = str(v or "")
        except (TypeError, ValueError):
            continue
    if not out:
        raise DigestError("载荷里没有 #S 段: %s" % path)
    return out


def _snip(text, limit=SNIPPET_MAX):
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:limit] + "…"


def _cell(text):
    """Markdown/TSV 单元格安全化: 去掉换行、竖线、制表符。"""
    return _snip(text).replace("|", "/").replace("\t", " ").replace("\r", " ")


# ------------------------------------------------------------------ 信号收集
def collect_items(src, dst, reports, tlog, ledger):
    """-> (全量条目 list, 全局提示 list)。纯确定性: 同样的输入必得同样的输出。

    一个段号合并成一条, 多个来源的信号用 '|' 并列, 不互相覆盖;
    severity 取最强(error > note > sample)。
    """
    items = {}
    global_notes = []

    def add(seg, severity, signal, reason, suggest="", strict=False, source=""):
        try:
            k = int(seg)
        except (TypeError, ValueError):
            global_notes.append(reason)
            return
        if k not in src:
            return
        it = items.setdefault(k, {"seg": k, "severity": "sample", "signals": [],
                                  "reasons": [], "suggest": "", "strict": False,
                                  "source": ""})
        if signal not in it["signals"]:
            it["signals"].append(signal)
        if reason and reason not in it["reasons"]:
            it["reasons"].append(reason)
        if SEVERITY_ORDER[severity] < SEVERITY_ORDER[it["severity"]]:
            it["severity"] = severity
        if suggest and not it["suggest"]:
            it["suggest"] = suggest
        it["strict"] = bool(it["strict"] or strict)
        if source and not it["source"]:
            it["source"] = source

    # ① 校验硬失败: violations = [seg, rule, detail]; repair.json = {seg: [原因]}
    for rep in reports:
        for row in (rep.get("violations") or []):
            if not isinstance(row, (list, tuple)) or len(row) < 3:
                continue
            seg, rule, detail = row[0], str(row[1]), str(row[2])
            add(seg, "error", str(rule).lower(), "%s: %s" % (rule, detail),
                "回原文核对该段并按规则返工")
        for seg in (rep.get("repair_segments") or []):
            add(seg, "error", "repair_round", "该段在校验后被定点重译过",
                "优先看这一版的译文")
        # ② V7 术语漂移(默认 note; strict 来自术语表第三列, 由 verify 解析好)
        for row in (rep.get("term_consistency") or []):
            if not isinstance(row, dict):
                continue
            variants = row.get("variants") or {}
            segs = set()
            for ss in variants.values():
                segs.update(ss or [])
            dist = "; ".join("%s×%d" % (c, len(ss or []))
                             for c, ss in sorted(variants.items(),
                                                 key=lambda kv: -len(kv[1] or [])))
            for seg in sorted(segs):
                add(seg, "note", "v7_term_drift",
                    "术语「%s」存在多种写法: %s" % (row.get("en", "?"), dist),
                    row.get("suggest") or "", bool(row.get("strict")),
                    row.get("en") or "")
            if not segs:
                add(row.get("seg"), "note", "v7_term_drift",
                    "术语「%s」存在多种写法: %s" % (row.get("en", "?"), dist),
                    row.get("suggest") or "", bool(row.get("strict")),
                    row.get("en") or "")
        # ③ 自查提示(不参与判定): 无段号, 只做全局提示, 不伪装成某段的问题
        for n in (rep.get("notes") or []):
            seam=re.match(r'衔接复核 S(\d+)：(.+)',str(n))
            if seam:
                add(int(seam[1]),'note','context_review',seam[2],'请核对本段和相邻段的原文')
                continue
            term_note=re.match(r'术语复核 S(\d+)：(.+)',str(n))
            if term_note:
                add(int(term_note[1]),'note','domain_term',term_note[2],'核对原文语境和领域词表')
            else:global_notes.append(str(n))

    # ④ 翻译日志: 修复过的段 / 未解决段 / 批级退化
    for k, meta in (tlog.get("segments") or {}).items():
        if not isinstance(meta, dict):
            continue
        if meta.get("repairs"):
            add(k, "note", "repair_round", "该段触发过段内修复重试")
        if meta.get("note"):
            add(k, "note", "translate_note", "翻译侧备注: %s" % _snip(meta["note"], 120))
    for k in (tlog.get("unresolved") or []):
        add(k, "error", "unresolved", "修复后仍有问题(见 translate_log.json)")
    for n in (tlog.get("notes") or []):
        global_notes.append("批级: %s" % n)

    # ⑤ 篇级术语账本(可选): 只补建议译名, 不改变严重度
    for t in ((ledger or {}).get("terms") or []):
        if not isinstance(t, dict):
            continue
        en, zh = t.get("en") or "", t.get("zh") or ""
        if not en or not zh or en == zh:
            continue
        rx = re.compile(r"(?<![a-z])" + re.escape(en.lower()) + r"(?![a-z])", re.I)
        for k, text in src.items():
            if k in items and rx.search(text or ""):
                if not items[k]["suggest"]:
                    items[k]["suggest"] = zh

    # ⑥ 抽检: 固定回归样本 + 随机种子(种子在 main 里生成/落盘)
    return items, global_notes


def sample_segments(all_keys, seed, ratio=SAMPLE_RATIO, cap=SAMPLE_CAP, fixed_n=FIXED_N):
    """-> (固定回归样本 list, 随机抽检 list)。同一 seed 必得同一结果。

    固定样本按等间隔取, 跨次可比; 随机样本用独立 Random(seed), 不受全局状态影响。
    两者都从**全集**取, 不只从有信号的段里取 —— 否则「清单干净」会被制造出来。
    """
    keys = sorted(all_keys)
    if not keys:
        return [], []
    step = max(1, len(keys) // max(1, fixed_n))
    fixed = keys[::step][:fixed_n]
    pool = [k for k in keys if k not in set(fixed)]
    floor = min(SAMPLE_MIN, max(1, len(keys) // 5))   # 短篇不把大半篇都抽掉
    n = min(cap, len(pool), max(floor, int(round(len(keys) * ratio))))
    rnd = random.Random(seed)
    rnd.shuffle(pool)
    return fixed, sorted(pool[:n])


def finalize(items, src, dst, fixed, sampled, caps):
    """-> (按桶排序后的展示条目, 全量条目, 统计 dict)。

    限额只作用于**展示**; 全量条目一律保留。排序按 (严重度, 规则权重, 段号),
    不按「先来后到」, 避免长篇后半段被系统性挤掉。
    """
    full = []
    fixed_set, sampled_set = set(fixed), set(sampled)
    for k, it in items.items():
        sigs = list(it["signals"]) or ["sample"]
        # 抽检标记必须**追加**, 不能因为该段已有 error 就跳过 —— 长篇里误差段
        # 占多数时, 随机抽检会静默消失, 于是「清单干净」被制造出来(优化目标漂移)。
        if k in fixed_set and "fixed_regression" not in sigs:
            sigs.append("fixed_regression")
        if k in sampled_set and "random_sample" not in sigs:
            sigs.append("random_sample")
        full.append({
            "seg": k, "severity": it["severity"],
            "signal": "|".join(sigs),
            "reason": "; ".join(it["reasons"]),
            "source": _snip(it["source"] or src.get(k, "")),
            "translation": _snip(dst.get(k, "")),
            "suggest": it["suggest"],
            "strict": it["strict"],
            "locator": "#S%d" % k,
        })
    for k in sorted((fixed_set | sampled_set) - set(items)):
        full.append({"seg": k, "severity": "sample",
                     "signal": "fixed_regression" if k in fixed_set else "random_sample",
                     "reason": "抽检段(无校验信号, 用于估计清单之外的错误率)",
                     "source": _snip(src.get(k, "")), "translation": _snip(dst.get(k, "")),
                     "suggest": "", "strict": False, "locator": "#S%d" % k})

    def order(it):
        sig = it["signal"].split("|")[0]
        return (SEVERITY_ORDER[it["severity"]], RULE_WEIGHT.get(sig.upper(), 9), it["seg"])

    def spread(rows, limit):
        """超额时**跨全文等间隔取样**(并强制带最后一段), 不是取前 N 条。

        长篇里前 N 条截断会系统性漏掉后半篇; 等间隔取样保证人在限额内
        仍能看到全篇分布。未展示的条目全量留在 review_digest_all.json。
        """
        if len(rows) <= limit:
            return rows
        idx = [int(i * len(rows) / float(limit)) for i in range(limit)]
        idx[-1] = len(rows) - 1
        return [rows[i] for i in sorted(set(idx))]

    buckets = {"error": [], "note": [], "sample": []}
    for it in sorted(full, key=order):
        buckets[it["severity"]].append(it)
    shown, hidden = [], {}
    for sev in ("error", "note", "sample"):
        rows = buckets[sev]
        limit = caps.get(sev, DEFAULT_CAPS[sev])
        shown.extend(spread(rows, limit))
        hidden[sev] = max(0, len(rows) - limit)
    shown.sort(key=order)

    checked = set(it["seg"] for it in full)
    uncovered = [k for k in sorted(src) if k not in checked]
    stats = {"total_segments": len(src), "checked_segments": len(checked),
             "uncovered_count": len(uncovered), "uncovered_head": uncovered[:20],
             "bucket_total": dict((s, len(buckets[s])) for s in buckets),
             "bucket_shown": dict((s, len(buckets[s]) - hidden[s]) for s in buckets),
             "bucket_hidden": hidden,
             "fixed_sample": len(fixed), "random_sample": len(sampled),
             "random_segs_head": sorted(sampled)[:20],
             "coverage_pct": round(100.0 * len(checked) / max(1, len(src)), 2)}
    return shown, full, stats


# ------------------------------------------------------------------ 输出
def render_md(stem, shown, stats, seed, batch_size, global_notes, paths):
    """人读视图。**不含当前时间** —— 时间只写进 meta.json, 这样同一 seed + 同一
    输入产物可逐字节复现清单(项目对快照的既有口径)。
    """
    out = ["# 人工审核清单 · %s" % stem, "",
           "- 抽检种子: `%s`(已落盘 meta.json; 同一 seed 可逐字节复现)" % seed,
           "- **覆盖率: %d/%d 段 (%.2f%%)**; 未覆盖 %d 段%s"
           % (stats["checked_segments"], stats["total_segments"], stats["coverage_pct"],
              stats["uncovered_count"],
              (": " + ", ".join("#S%d" % k for k in stats["uncovered_head"]))
              if stats["uncovered_head"] else ""),
           "- 分桶: " + " | ".join(
               "%s %d 条(展示 %d / 未展示 %d)" % (s, stats["bucket_total"][s],
                                                stats["bucket_shown"][s],
                                                stats["bucket_hidden"][s])
               for s in ("error", "note", "sample")),
           "- 抽检: 固定回归 %d 段 + 随机 %d 段%s"
           % (stats["fixed_sample"], stats["random_sample"],
              ("; 随机段号 " + ", ".join("#S%d" % k for k in stats["random_segs_head"]))
              if stats.get("random_segs_head") else ""),
           "- 批次: 共 %d 批, 每批 ≤%d 条" % (
               max(1, (len(shown) + batch_size - 1) // batch_size), batch_size),
           "", "> 本清单**不产生放行结论**; `note` / `sample` 不阻断交付。",
           "> 清单干净 ≠ 译稿正确: V7 只认术语表译名与译文括注, 属**下限**;",
           "> 正确性不自动判定, 最终裁决在人。",
           "> 双栏默认折叠, 只放触发片段(非全文), 定位到 `#S` 段号。", ""]
    if global_notes:
        out += ["## 全局提示(无段号, 不伪装成某段的问题)", ""]
        out += ["- %s" % _cell(n) for n in global_notes[:10]]
        out.append("")

    for i, it in enumerate(shown):
        b = i // batch_size + 1
        if i % batch_size == 0:
            out += ["## 第 %d 批" % b, ""]
        out.append("- [ ] **#S%d** · `%s` · `%s` — %s"
                   % (it["seg"], it["severity"], it["signal"], _cell(it["reason"])))
        out.append("  <details><summary>展开双栏 / 建议</summary>")
        out.append("")
        out.append("  | 原文片段 | 译文片段 |")
        out.append("  |---|---|")
        out.append("  | %s | %s |" % (_cell(it["source"]), _cell(it["translation"])))
        out.append("")
        out.append("  - 位置: `%s` ｜ 建议: %s ｜ strict: %s"
                   % (it["locator"], _cell(it["suggest"]) or "回原文核对该段",
                      "是" if it["strict"] else "否"))
        out.append("  - 动作: 通过 / 返工 / 待查 → 填 `review_digest.tsv` 的 `action` 列")
        out.append("")
        out.append("  </details>")
        out.append("")
    out += ["---", "", "输入产物:", ""]
    for k, v in paths.items():
        out.append("- %s: `%s`" % (k, v))
    return "\n".join(out) + "\n"


def render_tsv(shown, batch_size):
    lines = ["\t".join(TSV_COLS)]
    for i, it in enumerate(shown):
        row = {"batch": i // batch_size + 1, "action": "",
               "source": _cell(it["source"]), "translation": _cell(it["translation"]),
               "reason": _cell(it["reason"]), "suggest": _cell(it["suggest"]),
               "strict": "yes" if it["strict"] else "no"}
        row.update({k: it[k] for k in ("seg", "severity", "signal", "locator")})
        lines.append("\t".join(str(row.get(c, "")) for c in TSV_COLS))
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ 主流程
def build(payload, dst, verify_dirs, tlog_path, ledger_path, out_dir,
          batch_size=BATCH_SIZE, ratio=SAMPLE_RATIO, cap=SAMPLE_CAP, caps=None,
          seed=None):
    caps = dict(DEFAULT_CAPS, **(caps or {}))
    src, dst_blocks = read_blocks(payload), read_blocks(dst)
    reports = []
    for d in verify_dirs:
        reports.append(_read_json(os.path.join(d, "report.json")))
    tlog = _read_json(tlog_path)
    ledger = _read_json(ledger_path, required=False) if ledger_path else {}
    if seed is None:
        seed = random.SystemRandom().randrange(1, 2 ** 31)

    items, global_notes = collect_items(src, dst_blocks, reports, tlog, ledger)
    fixed, sampled = sample_segments(list(src), seed, ratio, cap)
    shown, full, stats = finalize(items, src, dst_blocks, fixed, sampled, caps)

    os.makedirs(out_dir, exist_ok=True)
    paths = {"payload": os.path.abspath(payload), "dst": os.path.abspath(dst),
             "verify_dirs": [os.path.abspath(d) for d in verify_dirs],
             "translate_log": os.path.abspath(tlog_path),
             "ledger": os.path.abspath(ledger_path) if ledger_path else "(未提供)"}
    stem = os.path.splitext(os.path.basename(payload))[0]
    with io.open(os.path.join(out_dir, "review_digest.md"), "w", encoding="utf-8") as f:
        f.write(render_md(stem, shown, stats, seed, batch_size, global_notes, paths))
    with io.open(os.path.join(out_dir, "review_digest.tsv"), "w", encoding="utf-8") as f:
        f.write(render_tsv(shown, batch_size))
    for name, data in (("review_digest_all.json", full),
                       ("review_digest.meta.json",
                        {"seed": seed, "batch_size": batch_size, "caps": caps,
                         "sample_ratio": ratio, "sample_cap": cap,
                         "stats": stats, "paths": paths,
                         "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
                         "note": "观测型快照, 不设阈值、不排名; 清单不产生放行结论"})):
        with io.open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
    return stats, len(shown)


def main():
    ap = argparse.ArgumentParser(description="人工审核清单聚合器(纯确定性, 零模型/零网络)")
    ap.add_argument("--payload", required=True, help="inbox/<篇名>.txt")
    ap.add_argument("--dst", required=True, help="out/<篇名>.api.txt")
    ap.add_argument("--verify-dir", action="append", required=True,
                    help="verify 报告目录(含 report.json); 可重复给多轮")
    ap.add_argument("--translate-log", required=True, help="api_<篇名>/translate_log.json")
    ap.add_argument("--ledger", default=None, help="篇级术语账本 ledger.json(可选)")
    ap.add_argument("--out", default=None, help="输出目录; 缺省 review/review_digest_<篇名>/")
    ap.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    ap.add_argument("--sample-ratio", type=float, default=SAMPLE_RATIO)
    ap.add_argument("--sample-cap", type=int, default=SAMPLE_CAP)
    ap.add_argument("--cap-error", type=int, default=DEFAULT_CAPS["error"])
    ap.add_argument("--cap-note", type=int, default=DEFAULT_CAPS["note"])
    ap.add_argument("--cap-sample", type=int, default=DEFAULT_CAPS["sample"])
    ap.add_argument("--seed", type=int, default=None, help="不给则随机生成并落盘")
    args = ap.parse_args()

    stem = os.path.splitext(os.path.basename(args.payload))[0]
    out_dir = args.out or os.path.join(
        REVIEW_DIR, "review_digest_" + re.sub(r"[^\w\-]+", "_", stem)[:40])
    try:
        stats, n = build(args.payload, args.dst, args.verify_dir,
                         args.translate_log, args.ledger, out_dir,
                         batch_size=args.batch_size, ratio=args.sample_ratio,
                         cap=args.sample_cap,
                         caps={"error": args.cap_error, "note": args.cap_note,
                               "sample": args.cap_sample},
                         seed=args.seed)
    except DigestError as e:
        print("FAIL: %s" % e, file=sys.stderr)
        return 2
    print("-> %s" % out_dir)
    print("展示 %d 条 | 覆盖 %d/%d 段 (%.2f%%) | 未覆盖 %d 段 | 未展示 error/note/sample = %s"
          % (n, stats["checked_segments"], stats["total_segments"],
             stats["coverage_pct"], stats["uncovered_count"], stats["bucket_hidden"]))
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
