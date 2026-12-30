# -*- coding: utf-8 -*-
"""translate_batch.py — 分段翻译(路由 + 滑动窗口 + 占位符保护)

与"把整篇丢给模型"的区别只有三条, 但三条都是为了让**校验**有意义:
  1. 公式/数字/引用先抽成 [[F_n]] 占位符再发。模型碰不到符号, 就不会有"半角括号
     变全角""上下标错位"这类它自己都看不见的伤; 于是这条通道可以用低温度跑,
     而不是靠"请逐字抄写公式"这种祈祷式 prompt。
  2. 每批提供前两段末尾和后一段开头的只读原文，禁止把译文作为下一批的事实依据。
  3. 每批按体裁路由(正文/公式密集/表格/标题摘要)。四类文本的失败模式不同: 正文怕
     丢逻辑连接词, 公式怕符号搬家, 表格怕行列错位, 标题怕译成解释。

输入: inbox/<篇名>.txt (seg_export 载荷, `#S` 块)
输出: out/<篇名>.api.txt (`#S` 块, 可直接 adopt.py deliver --name <篇名> --text <此文件>)
旁路: server/translated/review/api_<篇名>/translate_log.json (每段路由/占位符/重试)
      + prompt_<批号>.txt (实际发出的 prompt, 复现与追责用)

--dry-run 只打第一批 prompt; --resume 复用已译好的段(长跑断了不用从头再来)。
"""
import argparse
import domain_terms as DT
import translation_memory as TM
_SOURCE={}
_LOCKED=set()
import datetime
from pathlib import Path
import paper_rules as PR
import io
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lessons as LES                                  # noqa: E402
import llm_api as L                                    # noqa: E402
import seg_import as SI                                # noqa: E402

PROJ = L.PROJ
GLOSSARY_DEFAULT = os.path.join(PROJ, "server", "glossary", "terms.csv")
OUT_DIR = os.path.join(PROJ, "out")
REVIEW_DIR = os.path.join(PROJ, "server", "translated", "review")

BATCH_CHARS = 4500          # 单批原文上限(字符); 再大回包容易到 max_tokens 顶
BATCH_SEGS = 8              # 单批段数上限
TERM_MAX = 40               # 单批注入术语上限
TEMP = 0.25
TEMP_MATH = 0.2
TEMP_REPAIR = 0.15
REPAIR_LIMIT = 1            # 段内修复重试次数(超了留给人工)

MATH_CHARS = set("∈∑∏√≤≥≠≈±×÷→←↔∞∫∂∇∝∘⊕⊗⟨⟩⊂⊆∪∩∀∃¬∧∨≡≜≃≪≫∼<>=±")
PAGE_MARK = "[[PG]]"
PH_RE = re.compile(r"\[\[F_\d+\]\]|\[\[PG\]\]")
CITE_RE = re.compile(r"\[\d+(?:\s?[,\-–]\s?\d+)*\]")          # [12] / [12,15] / [3–5]
TOKEN_RE = re.compile(r"\[\[F_\d+\]\]|\[\[PG\]\]|[^\s—–()\[\],;:。，；：、\"“”]+")
SEG_MARK_RE = re.compile(r"<<<SEG\s*(\d+)\s*>>>")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")

BASE_RULES = """你在为学术论文做逐段英译中。只输出译文; 不要解释、不要写"译文："、不要加小标题。

【绝对约束】(违反即判废, 机器会退回)
1. 形如 [[F_12]] 的占位符代表原文里的公式符号/变量名/引用编号, [[PG]] 代表跨页标记。
   必须在译文中原样保留, 个数与先后顺序不能变; 不许翻译、改写、拆分、合并、删除或补造。
   普通数字(年份、百分比、样本量)没有被换成占位符, 照常写, 但一个都不能改,
   并且必须写成阿拉伯数字: 写「4阶段」「第2阶段」「3个随机种子」, 不写「四阶段」「第二阶段」。
2. 不增不删: 原文没有的限定语、结论、因果词一律不加; 原文有的信息不许省略或并成"等"。
   原文的 [12] / [12,15] 这类引用编号已被占位符替代, 不要自己再造编号。
3. 不写译注, 不加括号解释(术语首次出现的英文括注除外)。
4. 中文用学术书面语; 以用户所选领域和逐段词义为准，区分严格、建议和待辨义，同一含义保持一致，未列词按语境, 全文首次出现可括注英文。
5. 保持段落的句子顺序与信息层次; 不合并不拆分句子, 长句可在语义边界断成两句。
6. 原文里的字母变量、希腊字母、单位符号(如 W1、Γ、ms、dB)按原样保留, 不译不扩写。"""

ROUTE_HINT = {
    "body": "这一段是正文: 保住论证链, 让「因为/因此/然而/相比之下」这类关系显性化, "
            "不要把断言写成模糊的陈述。",
    "math": "这一段公式密集: 逐符号核对, 括号配对、上下标归属、等号两侧顺序都不能动; "
            "占位符之外的变量名保持原样, 只译说明文字。",
    "table": "这一段是表格: 按行逐格译, 单元格用制表符分隔, 保持行列数不变; "
             "表头要译, 数字与单位留在原格。",
    "title": "这是标题或小标题: 短、准、不加解释; 不要译成一句话说明, 不要补主语。",
    "abstract": "这是摘要: 时态与语气按摘要惯例处理, 结论强度与原文一致, 不要拔高。",
}
ROUTE_PRIORITY = ["table", "math", "abstract", "title", "body"]   # 批内取最高风险的那套提示


# ------------------------------------------------------------------ 占位符
def _protected(tok, table_mode=False):
    """这个空白 token 要不要换成占位符。

    判据刻意保守 —— 占位符太多会把句子打碎成"填空", 反而伤可读性; 太少又护不住符号。
    只护三类: 引用编号 [12]、含数学/关系符号的、带数字且无小写词干的标识符(3D / COVID-19 / W1 / E4)。

    **正文里纯数字不护**(2026 / 57 / 0.69 / 12%)。中文要把 "June 2026" 写成 "2026年6月"、
    把 "10-20" 写成 "10–20", 数字一旦锁成占位符, 这些重排全部做不到, 只会译出
    "6月 2026" 这种句子。数字的守恒由 verify.py 的 V3(逐段数字多重集 + 引用编号)兜底,
    那本来就是 adopt 台账里最强的一条判据, 不需要占位符重复一遍。

    表格段例外(table_mode): 表格里不存在"日期重排"这种合法改写, 而模型恰恰喜欢把
    "23.016.8" 猜成 "23.0, 16.8" —— 猜出来的数字无法验证, 所以表格里的纯数字一律锁死。
    """
    core = tok.strip("()[]{}<>.,;:!?\"'“”‘’，。；：、")
    if not core or len(core) > 24:
        return False
    if core == "⋮":
        return True
    if re.fullmatch(r"\[\d+([,–\-]\s?\d+)*\]", core):      # [12] / [12,15] / [12-15]
        return True
    if table_mode and re.fullmatch(r"\d+(\.\d+)?%?", core):  # 表格: 纯数字也锁
        return True
    if any(c in MATH_CHARS for c in core):
        return True
    if not re.search(r"\d", core):
        return False
    if re.search(r"[a-z]{3,}", core):                      # precision@5 / 3-dimensional
        return False
    return bool(re.search(r"[A-Za-z]", core))              # 3D / COVID-19 / W1 / E4; 纯数字放行


def protect(text, table_mode=False, identifiers=()):
    """-> (带占位符的文本, [(占位符, 原文片段)])。

    三步, 顺序不能换:
      1. `⋮` -> [[PG]] (分页标记可能粘在词上, 先剥)
      2. 引用编号 [12] / [12,15] 整体抽出 —— 必须在切词前做, 否则 "al.[2026]" 会被
         当成一个 token, "al." 跟着被锁死, 译出来就是"Zhang等al.[2026]"
      3. 其余按"标点即边界"切, 逐段判断。切分**只影响判断, 不插字符**, 原文一字不动。
    """
    table = []

    def add(orig):
        if orig == "⋮":
            table.append((PAGE_MARK, orig))
            return PAGE_MARK
        ph = "[[F_%03d]]" % (1 + len([p for p, _ in table if p != PAGE_MARK]))
        table.append((ph, orig))
        return ph

    cur = text
    # Offsets are measured on the unmodified source, before inserting [[PG]].
    for i,j,name in reversed(identifiers):
        if cur[i:j]!=name:
            raise ValueError('变量保护位置已变化，请重新提取')
        if any(m.start()<=i<m.end() for m in PR.INLINE.finditer(text)):continue
        if PR.param_list(text) and any(m.start()<=i<m.end() for m in PR.PARAM.finditer(text)):continue
        cur=cur[:i]+add(name)+cur[j:]
    cur = cur.replace("⋮", PAGE_MARK)
    cur = PR.INLINE.sub(lambda m:add(m[0]),cur)
    if PR.param_list(text):
        cur=PR.PARAM.sub(lambda m:add(m[0]),cur)
    for _ in range(cur.count(PAGE_MARK)):
        table.append((PAGE_MARK, "⋮"))
    cur = re.sub(r"\[\[M\d+\]\]", lambda m: add(m.group(0)), cur)
    cur = CITE_RE.sub(lambda m: add(m.group(0)), cur)

    out, last = [], 0
    for m in TOKEN_RE.finditer(cur):
        out.append(cur[last:m.start()])
        tok = m.group(0)
        # Do not protect a glued word before a mathematical variable.
        prefix=re.match(r"([a-zA-Z]{3,}\.)(?=[\U0001D400-\U0001D7FF])",tok)
        if prefix:
            out.append(prefix[1])
            tok=tok[prefix.end():]
        # A sentence stop is not part of an assignment or numbered identifier.
        stop = tok.endswith('.') and re.fullmatch(r'(?:=[+-]?\d+(?:\.\d+)?|[A-Za-z_]+\d+)\.',tok)
        if stop:tok=tok[:-1]
        out.append(tok if PH_RE.fullmatch(tok) else (add(tok) if _protected(tok, table_mode) else tok))
        if stop:out.append('.')
        last = m.end()
    out.append(cur[last:])
    final = "".join(out)

    # 按出现顺序重编号: 引用那条是全场先抽的, 编号会跳(001/003/004…), 排 prompt 时
    # 人一眼看不出对应关系。单次 sub 完成, 避免 002->001 与 001->003 互相覆盖。
    seq = []
    for m in PH_RE.finditer(final):
        if m.group(0) != PAGE_MARK and m.group(0) not in seq:
            seq.append(m.group(0))
    mapping = {old: "[[F_%03d]]" % (i + 1) for i, old in enumerate(seq)}
    final = PH_RE.sub(lambda m: mapping.get(m.group(0), m.group(0)), final)
    return final, [(mapping.get(ph, ph), orig) for ph, orig in table]


def marker_issue(masked,reply,table,identifiers=()):
    """Compare movable variables within intervals bounded by fixed tokens."""
    from collections import Counter
    names={name for _,_,name in identifiers}
    movable={ph for ph,value in table if value in names}
    expected=PH_RE.findall(masked)
    actual=PH_RE.findall(reply)
    if expected==actual:return ''
    missing=Counter(expected)-Counter(actual)
    extra=Counter(actual)-Counter(expected)
    if missing or extra:
        return '标记核对失败 '+' '.join(
            label+' '+','.join(counts) for label,counts in [('缺少',missing),('多出',extra)] if counts)
    def signature(tags):
        result=[Counter()]
        for tag in tags:
            if tag in movable:result[-1][tag]+=1
            else:result.extend([tag,Counter()])
        return result
    if signature(expected)!=signature(actual):
        return '公式或分页标记顺序改变，变量不得跨越公式或分页符'
    return ''


def restore(text, table):
    """把占位符换回原文片段; 返回 (还原后文本, 数量不足的占位符列表)。

    按**出现次数**比, 不按"是否存在": [[PG]] 一段里可能出现多次, 只留一个也算丢。
    """
    need = {}
    for ph, _ in table:
        need[ph] = need.get(ph, 0) + 1
    missing = [ph for ph, n in need.items() if text.count(ph) < n]
    for ph, orig in table:
        text = text.replace(ph, orig)
    return text, missing


def ph_stats(masked):
    return len(PH_RE.findall(masked))


# ------------------------------------------------------------------ 路由
def is_table(text):
    """表格段判定。表格在载荷里是独立段(与正文分开), 所以按段判定即可。

    不能只靠制表符/多空格: 载荷里的表多被抽成 "ModelFamilyΓA(Oracle) DeepSeek..." 这种
    单空格长串。改用三个稳定特征: 数字密度高、没有句级标点、连续小写英文成词少。
    """
    if "\t" in text:
        return True
    if re.search(r"\S {2,}\S[^\n]*\n\S {2,}\S", text):
        return True
    s = " ".join(text.split())
    if len(s) < 30:
        return False
    if sum(c.isdigit() for c in s) / float(len(s)) < 0.10:
        return False
    if s.count(". ") + s.count("。") + s.count("？") + s.count("；") >= 2:
        return False
    # 必须用词边界: 否则 "ModelFamily" 里的 "odelamily"、"ChatDeepSeek" 里的 "hat"
    # 都会被当成小写成词, 表格段反而判不出来
    return len(re.findall(r"\b[a-z]{3,}\b", s)) <= 2


def route(k, text):
    if is_table(text):
        return "table"
    if len(text) <= 110 and "\n" not in text and not text.rstrip().endswith((".", ":", "。", "：")):
        return "title"
    head = text[:200].lower()
    if "abstract" in head or head.lstrip().startswith(("摘要", "关键词")):
        return "abstract"
    if ph_stats(text) >= 4 or _math_ratio(text) > 0.06:
        return "math"
    return "body"


def _math_ratio(text):
    if not text:
        return 0.0
    return sum(1 for c in text if c in MATH_CHARS) / float(len(text))


# ------------------------------------------------------------------ 术语
PH_TEXT_RE = re.compile(r"\{v\d+\}|\[\[F_\d+\]\]|\[\[PG\]\]|⋮")


def _term_norm(s):
    """术语匹配归一化: 占位符换成空格, 只留字母数字。

    与引擎侧 patches/pdf2zh_translator.py:710 的 _norm 同口径 ——
    In{v3}Silico / in-silico / in silico 归一后都是 insilico, 否则「硅基准事故」
    (术语表没进初译 prompt)会在这条通道上重演。
    """
    return re.sub(r"[^a-z0-9]", "", PH_TEXT_RE.sub(" ", (s or "").lower()))


def load_glossary(path):
    """terms.csv -> {en_lower: (en, zh)}; `#` 开头为注释, 无表头。

    第三列是 verify.py 的 strict 标记(**校验**口径), 这里只读前两列: 忽略它既保证
    两列老表行为逐字不变, 也避免把 "zh,strict" 整串当译名塞进 prompt。
    """
    out = {}
    if path and os.path.isfile(path):
        with io.open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("#") or "," not in line:
                    continue
                parts = line.split(",", 2)
                en, zh = parts[0].strip(), (parts[1].strip() if len(parts) > 1 else "")
                if en and zh:
                    out[en.lower()] = (en, zh)
    return out


def pick_terms(texts, glossary, pack_terms):
    """只注入**这一批真的出现**的术语 —— 整张表塞进去既费 token 又会被模型当成"必须都用到"。

    先按词边界在原文里找; 找不到再用归一化串兜底(被占位符/连字符打断的词)。
    """
    raw = "\n".join(texts).lower()
    blob = _term_norm(raw)

    def hit(en):
        low = en.lower()
        if re.search(r"(?<![a-z])" + re.escape(low) + r"(?![a-z])", raw):
            return True
        n = _term_norm(en)
        return len(n) >= 3 and n in blob

    hits = [(en, zh, "") for low, (en, zh) in glossary.items() if hit(en)]
    seen = set(t[0].lower() for t in hits)
    for it in pack_terms:
        low = it["en"].lower()
        if low in seen:
            continue
        if hit(it["en"]):
            hits.append((it["en"], it["zh"], "画像"))
            seen.add(low)
    return hits[:TERM_MAX]


# ------------------------------------------------------------------ prompt
def pack_block(pack):
    if not pack:
        return "【文档画像】\n(未生成本篇画像, 按通用学术写作处理)\n"
    pol = pack.get("translation_policy") or {}
    lines = ["【文档画像】",
             "领域: %s / %s" % (pack.get("domain", ""), pack.get("subfield", "")),
             "体裁: %s | 语域: %s" % (pack.get("document_type", ""), pack.get("register", "")),
             "读者: %s" % pack.get("reader", ""),
             "翻译口径: 语态 %s; 断句 %s; 术语 %s; 公式 %s"
             % (pol.get("voice", "-"), pol.get("sentence_split", "-"),
                pol.get("term_handling", "-"), pol.get("math_handling", "-"))]
    notes = pack.get("style_notes") or []
    if notes:
        lines.append("写法约定: " + "; ".join(notes))
    pits = pack.get("pitfalls") or []
    if pits:
        lines.append("本篇易错: " + "; ".join(pits))
    return "\n".join(lines) + "\n"


def make_prompt(batch, window, pack, terms, route_name, lessons_text=""):
    """固定前缀(绝对约束/实测反例/文档画像)在前, 每批变化的内容在后。

    供应商隐式前缀缓存只认「从第 0 个 token 起逐字节相同」的前缀。旧顺序把按批
    变的 ROUTE_HINT 放在第 3 段, 于是全篇固定、通常最长的画像永远进不了缓存。
    输出格式说明与段号列表保持原位置, <<<SEG n>>> 回包契约一行不动。
    """
    parts = [BASE_RULES, TM.RULES,"领域："+DT.saved_plan()["domain"],""]
    if lessons_text:
        parts += [lessons_text.rstrip("\n"), ""]
    parts += [pack_block(TM.bounded_profile(pack)), "",
              ROUTE_HINT.get(route_name, ROUTE_HINT["body"]), ""]
    parts += ["【术语表】优先于画像推测，按段号对应，勿将提示写入译文。", DT.api_hints(batch,pack), ""]
    if _SOURCE:
        parts.append(TM.hints(batch,_SOURCE,_LOCKED))
    parts.append("跨页段按完整句子理解，[[PG]] 留在对应的语义分界，勿另起段。")
    parts.append("【待译段落】")
    for k, masked in batch:
        parts.append("<<<SEG %s>>>" % k)
        parts.append(masked)
    parts.append("")
    parts.append("【输出格式】逐段输出, 严格按下面的形状, 段号照抄, 不要在段号外写任何文字:")
    for k, _ in batch:
        parts.append("<<<SEG %s>>>" % k)
        parts.append("<该段译文>")
    return "\n".join(parts) + "\n"


def parse_reply(text, keys):
    """-> ({k: 译文}, 问题串)。段号缺失/多余都算问题 —— 错位比漏译更危险。"""
    pos = [(m.start(), m.group(1)) for m in SEG_MARK_RE.finditer(text)]
    if not pos:
        return {}, "回包里没有 <<<SEG n>>> 标记"
    got = {}
    for i, (start, key) in enumerate(pos):
        end = pos[i + 1][0] if i + 1 < len(pos) else len(text)
        body = text[start:end]
        body = body[body.find(">>>") + 3:].strip()
        if key in got:
            return {}, "段号 %s 重复" % key
        got[key] = body
    missing = [k for k in keys if k not in got]
    extra = [k for k in got if k not in keys]
    if missing or extra or list(got)!=keys:
        return got, "段号或顺序异常: 缺 %s 多 %s" % (missing or "-", extra or "-")
    return got, ""


# ------------------------------------------------------------------ 主流程
def load_payload(path):
    with io.open(path, encoding="utf-8") as f:
        blocks = SI.parse_blocks(f.read())
    return [(k, blocks[k]) for k in sorted(blocks) if blocks[k].strip()]


def load_existing(path):
    if not os.path.isfile(path):
        return {}
    with io.open(path, encoding="utf-8") as f:
        return SI.parse_blocks(f.read())


def out_meta(path):
    """读交件抬头里的模型/端点标记 -> dict; 老交件没端点字段时只返回 model。

    --resume 只按段号复用译文, 不校验抬头。换厂商后静默沿用旧模型的译文既省钱
    也有口径风险, 故给一条 note 级提示(默认不阻断、不强制重译)。
    """
    meta = {}
    if not os.path.isfile(path):
        return meta
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            if not line.startswith("#"):
                break
            m = re.search(r"模型:\s*([^;]+)", line)
            if m:
                meta["model"] = m.group(1).strip()
            m = re.search(r"端点:\s*([^;]+)", line)
            if m:
                meta["provider"] = m.group(1).strip()
    return meta


def chunk(segs):
    return list(PR.groups(segs,BATCH_SEGS,BATCH_CHARS))


def translate_seg(key, masked, table, pack, terms, window, rname, cfg, attempt_note="",
                  lessons_text="", identifiers=()):
    """单段调用(整批格式坏或段内修复时用)。返回 (还原后的译文, 是否成功, 备注)。"""
    prompt = make_prompt([(key, masked)], window, pack, terms, rname, lessons_text)
    if attempt_note:
        prompt += "\n【上一版的问题, 必须改掉】\n" + attempt_note + "\n"
    text = L.chat(prompt, cfg=cfg, temperature=TEMP_REPAIR, thinking=False)
    body = PR.markers(text.strip())
    m = SEG_MARK_RE.search(body)
    if m:
        body = body[m.end():].strip()
    body = re.sub(r"^```[a-z]*|```$", "", body).strip()
    if not body:
        return "", False, "空译文"
    if (m and m.group(1)!=str(key)) or SEG_MARK_RE.search(body):
        return "",False,"单段回复编号异常"
    issue=marker_issue(masked,body,table,identifiers)
    if issue:return "",False,issue
    body, missing = restore(body, table)
    if missing:
        return body, True, "占位符丢失 %s" % ",".join(missing)
    return body, True, ""


def run(payload, args):
    all_segs = load_payload(payload)          # 写文件用全集: --limit 试跑也不能把别的段写丢
    segs = all_segs
    stem = os.path.splitext(os.path.basename(payload))[0]
    out_path = args.out or os.path.join(OUT_DIR, stem + ".api.txt")
    logdir = os.path.join(REVIEW_DIR, "api_" + re.sub(r"[^\w\-]+", "_", stem)[:40])
    os.makedirs(logdir, exist_ok=True)

    if args.from_k:
        segs = [(k, t) for k, t in segs if k >= args.from_k]
    if args.to_k:
        segs = [(k, t) for k, t in segs if k <= args.to_k]
    if args.limit:
        segs = segs[:args.limit]
    if not segs:
        print("没有要译的段(检查 --from-k/--to-k/--limit)", file=sys.stderr)
        return 1

    pack = None
    if args.context and os.path.isfile(args.context):
        with io.open(args.context, encoding="utf-8") as f:
            pack = json.load(f)

    glossary = DT.saved_plan()['rows']
    repair = {}
    if args.repair:
        with io.open(args.repair, encoding="utf-8") as f:
            raw = json.load(f)
        repair = {int(k): (v if isinstance(v, list) else [str(v)]) for k, v in raw.items()}
        args.resume = True                       # 只换坏段, 其余原样保留
        segs = [(k, t) for k, t in all_segs if k in repair]
        if not segs:
            print("repair.json 里的段号在载荷里找不到", file=sys.stderr)
            return 2
        print("修复模式: %d 段(原因来自 verify repair.json)" % len(segs))
    done = load_existing(out_path) if args.resume else {}
    if args.repair and not done:
        print("修复模式找不到底稿，已停止",file=sys.stderr)
        return 2
    with open(os.path.join(os.environ["P2Z_INBOX"],"paper.manifest.json"),encoding="utf8") as f:
        locked = {int(it["key"][1:]) for it in json.load(f)["items"] if it.get("dnt")}
    original=dict(all_segs)
    identifiers=PR.identifiers(TM.base(),original)
    codes=PR.current(TM.base(),original)
    mixed=PR.mixed_map(TM.base(),original)
    done.update({k:v for k,v in all_segs if k in locked})
    locked.update(codes)
    done.update(codes)
    segs = [(k,t) for k,t in segs if k not in locked]
    todo = [(k, t) for k, t in segs if not str(done.get(k, "")).strip() or k in repair]
    if len(todo) < len(segs):
        print("--resume: 跳过已译 %d 段, 待译 %d 段" % (len(segs) - len(todo), len(todo)))

    global _SOURCE,_LOCKED
    _SOURCE=dict(all_segs) if not args.no_window else {}
    _LOCKED=locked
    cfg = L.config()
    lessons_text = LES.glyph_block()      # 全篇固定, 放固定前缀; 不随批变化
    if not args.repair and not args.dry_run:
        memory=TM.Memory(cfg,all_segs,pack,lessons_text,DT.saved_plan())
        done.update({k:v for k,v in memory.reuse().items() if k not in locked})
        todo=[(k,t) for k,t in todo if k not in memory.hits]
        print("本地复用 %d/%d 段"%(len(memory.hits),len(memory.keys)))
    # Keep the original batch boundaries even when only a single term changed.
    dupes={} if args.repair else PR.aliases(todo,original,DT.saved_plan(),locked)
    want={k for k,_ in todo if k not in dupes}
    batches=[]
    for group in chunk([(k,t) for k,t in all_segs if k not in locked]):
        partial=[pair for pair in group if pair[0] in want]
        if partial:
            if args.repair:batches.extend([[pair] for pair in partial])
            else:batches.append(partial)
    usage_log = []                        # 观测型: 主批调用的原样 usage, 不设阈值/不排名
    if args.resume:
        old = out_meta(out_path)
        if old and (old.get("model", cfg["model"]) != cfg["model"]
                    or old.get("provider", cfg["provider"]) != cfg["provider"]):
            print("[note] --resume: 底稿 模型=%s / 端点=%s, 本次 模型=%s / 端点=%s; "
                  "旧译文按原样复用(不阻断), 需重译请用 --repair 或删掉对应段"
                  % (old.get("model", "?"), old.get("provider", "?"),
                     cfg["model"], cfg["provider"]), file=sys.stderr)
    print("模型 %s @ %s | %d 段 / %d 批 | 术语表 %d 条%s%s"
          % (cfg["model"], cfg["provider"], len(todo), len(batches), len(glossary),
             " | 已注入画像" if pack else "",
             " | 已注入字形约束" if lessons_text else ""))

    if args.dry_run:
        if not batches:return 0
        b = batches[0]
        masked = [(k, protect(t, is_table(t), identifiers.get(k,()))[0]) for k, t in b]
        p = make_prompt(masked, [], pack, [],
                        route(b[0][0], b[0][1]), lessons_text)
        print(p)
        print("\n[dry-run] 共 %d 批, 上面是第 1 批 prompt" % len(batches), file=sys.stderr)
        return 0

    results, logs = dict(done), {str(k): {"route": route(k, t), "ph": 0, "repairs": 0}
                                 for k, t in todo}
    lock_note = []

    def do_batch(idx_batch):
        idx, batch = idx_batch
        if args.repair:
            out={}
            for k,t in batch:
                prior=str(done.get(k,''))
                reason='; '.join(repair[k])
                try:
                    body,note=fix(k,t,prior,reason)
                except L.LlmError as exc:
                    body,note=prior,'修复请求失败: '+str(exc)
                import verify as V
                pair={k:PR.restore_inline(t,mixed.get(k,[]))}
                body=PR.format_local(t,PR.restore_inline(body,mixed.get(k,[])))
                target={k:body}
                plan=DT.saved_plan()
                subplan=dict(plan,segments={str(k):plan['segments'].get(str(k),[])})
                bad=(PR.identifier_errors({k:identifiers.get(k,[])},target)+V.v1_structure(pair,target)+V.v2_symbols(pair,target)+V.v3_numbers(pair,target)[0]+
                     V.v4_completeness(pair,target)[0]+V.v6_untranslated(pair,target)+
                     DT.check(subplan,target)[0]+TM.seam_checks(pair,target)[0])
                if prior and (bad or note):body,note=prior,'未通过复查，保留修复前内容'
                out[k]=body,note
            return out
        masked_pairs, tables = [], {}
        for k, t in batch:
            m, tb = protect(t, is_table(t), identifiers.get(k,()))
            masked_pairs.append((k, m))
            tables[k] = tb
            logs[str(k)]["ph"] = ph_stats(m)
        rnames = {k: route(k, t) for k, t in batch}
        # 一批只用一个路由模板: 按风险优先级取(表格错位 > 公式搬符号 > 摘要拔高 > 标题 > 正文)
        rname = min(rnames.values(), key=lambda r: ROUTE_PRIORITY.index(r)
                    if r in ROUTE_PRIORITY else 99)
        win = []
        terms = []
        prompt = make_prompt(masked_pairs, win, pack, terms, rname, lessons_text)
        with io.open(os.path.join(logdir, "prompt_%03d.txt" % idx), "w", encoding="utf-8") as f:
            f.write(prompt)
        try:
            reply, usage = L.chat(prompt, cfg=cfg,
                                  temperature=TEMP_MATH if rname == "math" else TEMP,
                                  thinking=False, return_usage=True)
            # 厂商无关: 只原样落盘, 不假设 cached_tokens / prompt_cache_hit_tokens 等字段名
            usage_log.append({"batch": idx, "usage": usage})
        except L.LlmError as e:
            return {k: ("", "调用失败: %s" % e) for k, _ in batch}
        got, problem = parse_reply(reply, [str(k) for k, _ in batch])
        if problem:                                # 格式坏了: 退化成逐段调用, 不再整批重试
            lock_note.append("批 %d %s -> 改为逐段" % (idx, problem))
            out = {}
            for k, t in batch:
                try:
                    body, ok, note = translate_seg(k, protect(t, is_table(t), identifiers.get(k,()))[0], tables[k], pack, terms,
                                                   win, rnames[k], cfg, lessons_text=lessons_text, identifiers=identifiers.get(k,()))
                except L.LlmError as exc:
                    body,note='',f'调用失败: {exc}'
                out[k] = (body, note)      # ok=False 时 note 就是失败原因; 交给 fix 再试一次
            return out
        out = {}
        for k, t in batch:
            body = PR.markers(got.get(str(k), ""))
            issue=marker_issue(dict(masked_pairs)[k],body,tables[k],identifiers.get(k,()))
            if issue:
                out[k]=("",issue)
                continue
            body, missing = restore(body, tables[k])
            note = ""
            if missing:
                note = "占位符丢失 %s" % ",".join(missing)
            elif not body.strip():
                note = "空译文"
            elif len(CJK_RE.findall(body)) < 4 and len(t) > 60:
                note = "疑似未译(中文过少)"
            out[k] = (body, note)
        return out

    def fix(k, t, body, note):
        """段内修复: 把失败原因写回 prompt 再译一次。只修一次, 剩下的交人工。"""
        masked, tb = protect(t, is_table(t), identifiers.get(k,()))
        prev = []
        terms = []
        body2, ok, why = translate_seg(k, masked, tb, pack, terms, prev, route(k, t), cfg,
                                       attempt_note=note, lessons_text=lessons_text, identifiers=identifiers.get(k,()))
        if not ok or not body2:
            return body, (note + "(修复失败: %s)" % why).strip()
        if why:                                   # 占位符仍缺: 保留上一版(至少完整), 交人工
            return body, note + "(修复后仍未过: %s)" % why
        return body2, ""

    work = list(enumerate(batches))
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = [ex.submit(do_batch, item) for item in work] if args.workers > 1 else None
        for i, (idx, batch) in enumerate(work):
            out = futs[i].result() if futs else do_batch((idx, batch))
            for k, t in batch:
                body, note = out.get(k, ("", "无输出"))
                if k in repair:                   # 校验判废的段: 原因写回 prompt 直接重译
                    logs[str(k)]["repairs"] = 1
                    # Repaired and checked by the worker before ordered merge.
                elif note and REPAIR_LIMIT and not note.startswith('调用失败'):
                    logs[str(k)]["repairs"] = 1
                    try:body, note = fix(k, t, body, note)
                    except L.LlmError:note='段内修复请求失败，保留已有结果'
                if not body and k in repair:body=done.get(k,"")
                results[k] = body
                logs[str(k)]["note"] = note
            print("  批 %d/%d 完成 (%d 段)" % (i + 1, len(work), len(batch)))

    # Never fabricate a missing page boundary. Failed segments remain empty for review.
    for k,leader in dupes.items():
        results[k]=results.get(leader,'')
        logs[str(k)]=dict(logs[str(leader)],reused_from=leader)
    results,changes=PR.local_pass(original,results,codes,mixed,locked-set(codes))
    TM.write(Path(out_path).with_suffix('.local.json'),dict(protected=sorted(codes),changes=changes,duplicates=dupes))
    marks_fixed=[]
    write_out(out_path, all_segs, results, payload, pack)
    bad = [k for k in results if logs.get(str(k), {}).get("note")]
    with io.open(os.path.join(logdir, "translate_log.json"), "w", encoding="utf-8") as f:
        json.dump({"payload": os.path.abspath(payload), "out": out_path,
                   "model": cfg["model"], "provider": cfg["provider"],
                   "generated_at": datetime.datetime.now().strftime("%Y%m%d_%H%M%S"),
                   "batches": len(batches), "segments": logs, "notes": lock_note,
                   "page_marks_fixed": marks_fixed,
                   "usage_batches": usage_log,
                   "usage_note": "各厂商 usage 字段名不同, 这里原样落盘, 不解析不假设; "
                                 "仅覆盖主批调用(逐段退化/段内修复不计入)。观测型, 不设阈值、不排名。",
                   "unresolved": sorted(bad)}, f, ensure_ascii=False, indent=2)
    print("-> %s" % out_path)
    if bad:
        print("[warn] %d 段修复后仍有问题(见 translate_log.json 的 unresolved): %s"
              % (len(bad), sorted(bad)[:20]), file=sys.stderr)
    return 0


def write_out(path, segs, results, payload, pack):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    _cfg = L.config(need_key=False)
    lines = ["# tools/translate_batch.py 产物; 原文载荷: %s" % os.path.basename(payload),
             "# 模型: %s; 端点: %s; 画像: %s"
             % (_cfg["model"], _cfg["provider"], (pack or {}).get("domain", "(无)")),
             ""]
    for k, _ in segs:
        lines.append("#S%d" % k)
        lines.append(str(results.get(k, "")).strip())
    with io.open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main():
    ap = argparse.ArgumentParser(description="分段翻译(占位符保护 + 路由 + 上文窗口)")
    ap.add_argument("payload", help="inbox/<篇名>.txt")
    ap.add_argument("--out", default=None, help="缺省 out/<篇名>.api.txt")
    ap.add_argument("--context", default=None, help="context_pack.json(缺省按篇名自动找)")
    ap.add_argument("--glossary", default=GLOSSARY_DEFAULT)
    ap.add_argument("--from-k", type=int, default=0, help="从某段号起(含)")
    ap.add_argument("--to-k", type=int, default=0, help="到某段号止(含)")
    ap.add_argument("--limit", type=int, default=0, help="只译前 N 段(试跑)")
    ap.add_argument("--workers", type=int, default=1,
                    help="并行批数，前后文只读原文，默认 1")
    ap.add_argument("--no-window", action="store_true", help="不带上文(消融对比用)")
    ap.add_argument("--resume", action="store_true", help="复用输出文件里已译好的段")
    ap.add_argument("--repair", default=None,
                    help="verify.py 产出的 repair.json; 只重译判废段, 其余段原样保留")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    stem = os.path.splitext(os.path.basename(args.payload))[0]
    if not args.context and not os.environ.get("P2Z_PROJ"):
        cand = os.path.join(REVIEW_DIR, "context_pack_"
                            + re.sub(r"[^\w\-]+", "_", stem)[:40], "context_pack.json")
        args.context = cand if os.path.isfile(cand) else None
    if not os.path.isfile(args.payload):
        print("找不到载荷: %s" % args.payload, file=sys.stderr)
        return 2
    return run(args.payload, args)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
