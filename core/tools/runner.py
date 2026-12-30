# -*- coding: utf-8 -*-
"""runner.py — 六层流水线串联(一条命令跑完全程)

  ① 提取门禁   pre_extract_check.py   有 PDF 才跑; blocking 直接停(pypdf 抽错字, 后面全白干)
  ② 文档画像   build_context_pack.py  全书一次调用, 产 context_pack.json
  ③ 分段翻译   translate_batch.py     路由 + 上文窗口 + 占位符保护
  ④ 校验修复   verify.py -> repair.json -> translate_batch.py --repair  (默认最多 1 轮)
  ⑤ 审核清单   review_digest.py  纯确定性聚合(零模型), 只列存疑/修复/抽检段
  ⑥ 人审 / 交付  不自动做; 打印清单路径与 adopt deliver 命令

入口另有两道 fail-closed 前置校验: 端点四元组自洽 + manifest 的 DNT 声明;
注意这只是**新增的**入口校验, ① 找不到 PDF 会 skip、② 画像失败会降级继续。

每次运行落在 review/run_<篇名>/attempts/<n>/ 下, 不覆盖旧 attempt:
  ①/ gate_report.json; ②/ context_pack.json; ③/ out_round0.txt;
  verify_0/, verify_1/ 报告; run_log.json(每步命令/耗时/退出码/输出尾)

退出码: 0 全过; 1 某层门禁没过(含校验修复后仍有硬失败); 2 输入问题。
"""
import argparse
import translation_memory as TM
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(PROJ, "tools")
REVIEW = os.path.join(PROJ, "server", "translated", "review")
OUT_DIR = os.path.join(PROJ, "out")
PDF_DIR = os.path.join(PROJ, "server", "translated")

sys.path.insert(0, TOOLS)
import dnt_contract as DNT                             # noqa: E402
import llm_api as L                                    # noqa: E402

T_PRE = os.path.join(TOOLS, "pre_extract_check.py")
T_CTX = os.path.join(TOOLS, "build_context_pack.py")
T_TR = os.path.join(TOOLS, "translate_batch.py")
T_VER = os.path.join(TOOLS, "verify.py")
T_DIG = os.path.join(TOOLS, "review_digest.py")


class GateFailed(Exception):
    def __init__(self, step, code, tail=""):
        Exception.__init__(self, "%s 退出码 %s" % (step, code))
        self.step, self.code, self.tail = step, code, tail


def slug(s, n=40):
    return re.sub(r"[^\w\-]+", "_", s)[:n]


def run_step(name, argv, log, ok_codes=(0,)):
    t0 = time.time()
    print("\n=== %s ===" % name)
    # Only forward stage names and numeric counters to the live desktop UI.
    stage='定点修复' if '修复' in name else '正文翻译' if '分段翻译' in name else name
    print('P2Z_STAGE '+stage,flush=True)
    lines=[]
    with subprocess.Popen([sys.executable,'-u'] + argv, cwd=PROJ, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace') as proc:
        for line in proc.stdout:
            lines.append(line)
            if argv[0]!=T_TR:continue
            start=re.search(r'\| (\d+) 段 / (\d+) 批 \|',line)
            batch=re.fullmatch(r'批 (\d+)/(\d+) 完成 \(\d+ 段\)',line.strip())
            if start:print(f'P2Z_STAGE {stage} · {start[1]} 段，共 {start[2]} 批',flush=True)
            if batch:print(f'P2Z_STAGE {stage} · 已处理 {batch[1]} / {batch[2]} 批',flush=True)
    out=''.join(lines).strip()
    if out:
        print(out)
    log.append({"step": name, "cmd": [os.path.basename(a) if i == 0 else a
                                     for i, a in enumerate(argv)],
                "exit": proc.returncode, "seconds": round(time.time() - t0, 1),
                "tail": out[-4000:]})
    if proc.returncode not in ok_codes:
        raise GateFailed(name, proc.returncode, out[-1200:])
    return proc.returncode


def find_pdf(stem):
    """在 server/translated 里找与载荷同名的原始 PDF; 找不到就跳过 ①, 不猜"""
    if not os.path.isdir(PDF_DIR):
        return None
    key = slug(stem, 60).lower()
    best = None
    for f in os.listdir(PDF_DIR):
        if not f.lower().endswith(".pdf"):
            continue
        if re.search(r"-(mono|dual|compare|mono-cut|dual-cut|crop-compare)", f):
            continue
        k = slug(os.path.splitext(f)[0], 60).lower()
        if k == key:
            return os.path.join(PDF_DIR, f)
        if best is None and (k.startswith(key) or key.startswith(k)):
            best = os.path.join(PDF_DIR, f)
    return best


def next_attempt(run_dir):
    n = 1
    while os.path.isdir(os.path.join(run_dir, "attempts", str(n))):
        n += 1
    p = os.path.join(run_dir, "attempts", str(n))
    os.makedirs(p)
    return n, p


def snapshot(out_path, adir, rnd):
    if os.path.isfile(out_path):
        shutil.copyfile(out_path, os.path.join(adir, "out_round%d.txt" % rnd))


# ------------------------------------------------------------------ 前置校验
def context_fingerprint(payload, cfg):
    """画像缓存指纹 = 载荷内容 + 模型/端点(换厂商不该复用旧画像口径)。"""
    return TM.profile_id(cfg,payload)


def _fp_io(path, value=None):
    """读/写画像指纹快照; 读不到返回空串(视为未命中, 不静默当命中)。"""
    if value is None:
        try:
            with io.open(path, encoding="utf-8") as f:
                return json.load(f).get("fp", "")
        except (OSError, ValueError):
            return ""
    with io.open(path, "w", encoding="utf-8") as f:
        json.dump({"fp": value}, f)
    return value


def check_manifest(stem, allow_no):
    """-> 问题串或 None。契约字段名从 dnt.json 读, 不在这里另写一份(反自证)。

    deliver 要 manifest, gate 把它透传给 post_check; 缺 DNT 声明时 post_check
    返回 3, adopt.py:1607 判 UNVERIFIED 不放行。与其在门禁处被拦, 不如入口就
    说清该重跑哪条命令。--allow-no-manifest 仅供不接 adopt 的试跑。
    """
    p = os.path.join(PROJ, "inbox", stem + ".manifest.json")
    if not os.path.isfile(p):
        if allow_no:
            print("[warn] 跳过 manifest 前置校验: %s 不存在(仅供不接 adopt 的试跑)" % p,
                  file=sys.stderr)
            return None
        return ("manifest 不存在: %s —— 先跑 "
                "python tools/adopt.py export --name \"%s\" --pages <页码> --dnt-refs "
                "生成带声明的载荷" % (p, stem))
    try:
        with io.open(p, encoding="utf-8") as f:
            man = json.load(f)
    except (OSError, ValueError) as e:
        if allow_no:
            print("[warn] manifest 读不了(%s), 已显式跳过前置校验" % e, file=sys.stderr)
            return None
        return "manifest 解析失败 %s: %s" % (p, e)
    flag = DNT.load()["declaration"]["manifest_top_level_flag"]
    if not man.get(flag):
        if allow_no:
            print("[warn] manifest 缺 %s 声明, 已显式跳过(该稿不能走 adopt gate)" % flag,
                  file=sys.stderr)
            return None
        return ("manifest 缺 %s 声明: %s —— gate 会判 UNVERIFIED(rc=3); "
                "请跑 adopt.py export --dnt-refs 重新导出" % (flag, p))
    return None


def check_endpoint():
    """-> (cfg, 问题串或 None)。不发请求, 只查四元组自洽。"""
    cfg = L.config(need_key=False)
    issues = L.config_issues(cfg)
    return cfg, ("端点配置不自洽: %s" % "; ".join(issues)) if issues else None


def main():
    ap = argparse.ArgumentParser(description="六层流水线: 门禁 -> 画像 -> 翻译 -> 校验 -> 修复")
    ap.add_argument("payload", help="inbox/<篇名>.txt")
    ap.add_argument("--pdf", default=None, help="原始 PDF; 缺省按篇名在 server/translated 里找")
    ap.add_argument("--out", default=None, help="译文, 缺省 out/<篇名>.api.txt")
    ap.add_argument("--workers", type=int, default=1, help="并行批数，使用相邻原文作为上下文")
    ap.add_argument("--max-repair", type=int, default=1, help="校验后最多修复几轮(默认 1)")
    ap.add_argument("--no-context", action="store_true", help="跳过 ②文档画像(消融/省钱)")
    ap.add_argument("--skip-precheck", action="store_true", help="跳过 ①提取门禁")
    ap.add_argument("--resume", action="store_true", help="翻译阶段复用已译好的段")
    ap.add_argument("--limit", type=int, default=0, help="只译前 N 段(试跑; 校验必然报未译)")
    ap.add_argument("--allow-no-manifest", action="store_true",
                    help="仅供不接 adopt 的试跑: 跳过 manifest/DNT 前置校验(醒目告警)")
    args = ap.parse_args()

    payload = args.payload
    if not os.path.isfile(payload):
        print("找不到载荷: %s" % payload, file=sys.stderr)
        return 2
    stem = os.path.splitext(os.path.basename(payload))[0]

    # 入口前置校验(fail-closed), 放在建 attempt 目录之前 —— 失败不留半截现场。
    # 注意: 这只针对**新增的**这道校验; ① 提取门禁找不到 PDF 会 skip、② 画像失败
    # 会降级继续, 既有四步的退出码语义不变。
    cfg, problem = check_endpoint()
    if problem:
        print("[FAIL] %s" % problem, file=sys.stderr)
        return 2
    problem = check_manifest(stem, args.allow_no_manifest)
    if problem:
        print("[FAIL] %s" % problem, file=sys.stderr)
        return 2

    out_path = args.out or os.path.join(OUT_DIR, stem + ".api.txt")
    run_dir = os.path.join(REVIEW, "run_" + slug(stem))
    n, adir = next_attempt(run_dir)

    log, status, err = [], "running", ""
    digest_dir, last_vdir = None, None
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    print("载荷 %s\n输出 %s\n本次 attempt %s" % (os.path.basename(payload), out_path, adir))
    try:
        # ① 提取门禁: 只在有 PDF 时跑; 它是六层里唯一"错了全盘皆错"的一层
        pdf = args.pdf or find_pdf(stem)
        if args.skip_precheck:
            log.append({"step": "①提取门禁", "skip": "显式跳过"})
        elif not pdf:
            log.append({"step": "①提取门禁", "skip": "找不到同名 PDF(用 --pdf 指定)"})
            print("\n[skip] ① 找不到同名 PDF, 跳过提取门禁(建议下次用 --pdf 指定)")
        else:
            run_step("①提取门禁", [T_PRE, pdf, "--out", os.path.join(adir, "gate")], log)

        # ② 文档画像: 全书一次调用; 失败不致命(退回无画像翻译), 只记日志。
        #    产物落**稳定目录**并记指纹: build_context_pack.py 自带「已有就跳过」
        #    (:253-255), 旧版把 --out 指到每次新建的 attempt 目录, 永远命中不了。
        #    指纹带 model/provider, 换厂商不会复用旧画像口径。
        ctx = None
        ctx_dir = os.path.join(REVIEW, "context_pack_" + slug(stem))
        pack_path = os.path.join(ctx_dir, "context_pack.json")
        fp_path = os.path.join(ctx_dir, ".fp.json")
        if args.no_context:
            log.append({"step": "②文档画像", "skip": "显式跳过"})
        else:
            fp = context_fingerprint(payload, cfg)
            shared=TM.storage()/'profiles'/(fp+'.json')
            cached=TM.read(shared)
            if not TM.fresh() and isinstance(cached,dict) and cached.get('pack') and TM.digest(cached['pack'])==cached.get('checksum'):
                TM.write(pack_path,cached['pack'])
                _fp_io(fp_path,fp)
            if not TM.fresh() and os.path.isfile(pack_path) and _fp_io(fp_path) == fp and TM.read(pack_path):
                (TM.base()/'out/context-reused').touch()
                ctx = pack_path
                log.append({"step": "②文档画像", "reuse": fp})
                print("[reuse] ② 画像命中本地缓存: %s" % pack_path)
            else:
                g = os.path.join(adir, "gate", "gate_report.json")
                argv = [T_CTX, payload, "--out", ctx_dir, "--force"]
                if os.path.isfile(g):
                    argv += ["--gate", g]
                try:
                    run_step("②文档画像", argv, log)
                    ctx = pack_path if os.path.isfile(pack_path) else None
                    if ctx:
                        _fp_io(fp_path, fp)
                        content=TM.read(pack_path)
                        if content:TM.write(shared,dict(pack=content,checksum=TM.digest(content)))
                except GateFailed as e:
                    log.append({"step": "②文档画像", "warn": str(e)})
                    print("[warn] ② 画像失败, 继续无画像翻译: %s" % e)
            if ctx:
                # attempt 目录仍留一份快照, 保持逐次可复现的既有口径
                os.makedirs(os.path.join(adir, "context"), exist_ok=True)
                shutil.copyfile(ctx, os.path.join(adir, "context", "context_pack.json"))

        # ③ 分段翻译
        tl = [T_TR, payload, "--out", out_path, "--workers", str(args.workers)]
        if ctx:
            tl += ["--context", ctx]
        if args.resume:
            tl.append("--resume")
        if args.limit:
            tl += ["--limit", str(args.limit)]
        run_step("③分段翻译", tl, log)
        snapshot(out_path, adir, 0)

        # ④ 校验 + 至多 max_repair 轮定点修复
        rounds = max(0, args.max_repair)
        for rnd in range(rounds + 1):
            vdir = os.path.join(adir, "verify_%d" % rnd)
            last_vdir = vdir
            code = run_step("④校验 round%d" % rnd,
                            [T_VER, payload, "--dst", out_path, "--out", vdir],
                            log, ok_codes=(0, 1))
            if code == 0:
                break
            if rnd == rounds:
                raise GateFailed("④校验 round%d" % rnd, 1, "修复轮次用完仍有硬失败")
            run_step("④修复 round%d" % rnd,
                     [T_TR, payload, "--out", out_path,
                      "--workers", str(args.workers), "--repair", os.path.join(vdir, "repair.json")] + (["--context",ctx] if ctx else []), log)
            snapshot(out_path, adir, rnd + 1)

        # ⑤ 审核清单: 纯确定性聚合(零模型/零网络)。两个输入产物在不同目录,
        #    故由 runner 显式传路径, 不让聚合器猜目录。生成失败即 fail-closed ——
        #    没有清单就不能进入「人确认 → 交付」, 出稿权仍归人。
        digest_dir = os.path.join(adir, "review_digest")
        tlog = os.path.join(REVIEW, "api_" + slug(stem), "translate_log.json")
        run_step("⑤审核清单",
                 [T_DIG, "--payload", payload, "--dst", out_path,
                  "--verify-dir", last_vdir, "--translate-log", tlog,
                  "--out", digest_dir], log)
        status = "passed"
    except GateFailed as e:
        status, err = "failed", "%s: %s" % (e.step, e)
        print("\n[FAIL] %s" % err, file=sys.stderr)
        if e.tail:
            print(e.tail, file=sys.stderr)
    except Exception as e:                                   # noqa: BLE001
        status, err = "error", "%s: %s" % (type(e).__name__, e)
        print("\n[ERROR] %s" % err, file=sys.stderr)
    finally:
        data = {"payload": os.path.abspath(payload), "out": out_path,
                "attempt": n, "generated_at": stamp, "status": status,
                "error": err, "steps": log}
        with io.open(os.path.join(adir, "run_log.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    print("\n%s | %s" % (status.upper(), os.path.join(adir, "run_log.json")))
    if status == "passed":
        print("下一步: 先看审核清单 %s (只看存疑/修复/抽检段, 不必通读全文)"
              % os.path.join(digest_dir or "", "review_digest.md"))
        print("       人确认并在 review_digest.tsv 的 action 列勾完后: "
              "adopt.py deliver --name \"%s\" --text \"%s\"" % (stem, out_path))
        print("       之后照旧: import → inject → render → gate → 面板 ⑤ 人工出稿")
        return 0
    return 2 if status == "error" else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
