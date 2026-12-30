# -*- coding: utf-8 -*-
"""llm_api.py — OpenAI 兼容端点的最薄客户端(翻译流水线三件共用的唯一事实源)

为什么单独一件: build_context_pack / translate_batch / verify 三处都要发请求,
各写一套 key 读取与重试就必然漂 —— 一处读环境变量、一处读 config.json, 换台机器
就变成"某个脚本突然说没密钥"。

口径与 tools/table_pipe/reviewer.py **完全一致**(刻意对齐, 不是巧合): 先读
`<PROVIDER>_API_KEY / _MODEL / _BASE_URL` 环境变量, 否则读 server/config/config.json
的 translators[<provider>].envs。
provider 缺省 openailiked(DashScope 兼容端点, config 里唯一填了有效 key 的一家;
silicon 那把 key 已失效, 401)。换用别家: 设 P2Z_LLM_PROVIDER=silicon 即可,
不需要改代码 —— 三家都是 OpenAI 兼容 /chat/completions。
零依赖: urllib 直连, 不引 openai 包 —— 本件要被只装 stdlib 的环境 import。

与 reviewer 的分工: reviewer 是**审核者**(只审不改, 自带 prompt 与解析); 本件只负责
"把一段 prompt 发出去、把正文取回来", 不含任何翻译/审核语义。
"""
import io
import json
import os
import random
import time
import urllib.error
import urllib.request

PROJ = os.environ.get("P2Z_PROJ", r"D:\zotero-pdf2zh")
SRV_CFG = os.environ.get("P2Z_SRV_CFG",
                         os.path.join(PROJ, "server", "config", "config.json"))
PROVIDER_DEFAULT = "openailiked"
BASE_DEFAULT = "https://dashscope.aliyuncs.com/compatible-mode/v1"
MODEL_DEFAULT = "qwen-plus"
TIMEOUT = 300            # 单次调用超时(秒); 长段+大 max_tokens 时 120 不够
MAX_TOKENS = 8192
RETRIES = 3              # 429 / 5xx / 网络抖动重试次数(4xx 其余直接抛, 重试没有意义)
BACKOFF = (2, 4, 8)      # 退避基数(秒), 带 ±30% 抖动


class LlmError(RuntimeError):
    """调用失败。消息带 HTTP 正文前 300 字, 便于定位(密钥错/模型名错/额度不足)。"""


def config(need_key=True, provider=None):
    """-> {"provider","key","model","base"}; need_key=False 时缺密钥不抛(只读型调用用)。"""
    provider = provider or os.environ.get("P2Z_LLM_PROVIDER") or PROVIDER_DEFAULT
    prefix = provider.upper().replace("-", "_")
    key = (os.environ.get(prefix + "_API_KEY") or "").strip()
    model = (os.environ.get(prefix + "_MODEL") or "").strip()
    base = (os.environ.get(prefix + "_BASE_URL") or "").strip()
    cfg_path = SRV_CFG
    if (not key or not model) and os.path.exists(cfg_path):
        try:
            with io.open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f)
            for t in cfg.get("translators", []):
                if t.get("name") == provider:
                    envs = t.get("envs") or {}
                    key = key or (envs.get(prefix + "_API_KEY") or "").strip()
                    model = model or (envs.get(prefix + "_MODEL") or "").strip()
                    base = base or (envs.get(prefix + "_BASE_URL") or "").strip()
                    break
        except Exception:
            pass
    if need_key and not key:
        raise LlmError("未配置 %s_API_KEY: 请设环境变量, 或在 %s 的 "
                       "translators[%s].envs 里填。" % (prefix, cfg_path, provider))
    return {"provider": provider, "key": key, "model": model or MODEL_DEFAULT,
            "base": (base or BASE_DEFAULT).rstrip("/")}


def config_issues(cfg=None):
    """-> [问题串]; 不发请求, 只查四元组是否自洽。

    config() 的回落是**静默**的: 非默认 provider 若没配 <PROVIDER>_BASE_URL,
    base 会落到 DashScope 而 key 是另一家的 —— 表现为 401, 根因却不是密钥失效。
    这里把错配在调用前说出来, 由调用方决定 fail-closed 还是只警告。
    """
    cfg = cfg or config(need_key=False)
    prefix = cfg["provider"].upper().replace("-", "_")
    out = []
    if not cfg.get("key"):
        out.append("未配置 %s_API_KEY" % prefix)
    if cfg["provider"] != PROVIDER_DEFAULT and cfg["base"] == BASE_DEFAULT.rstrip("/"):
        out.append("provider=%s 但 base 回落到 %s; 请设 %s_BASE_URL"
                   % (cfg["provider"], BASE_DEFAULT, prefix))
    return out


def _post(cfg, payload, timeout):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        cfg["base"] + "/chat/completions", data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + cfg["key"]})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def chat(prompt, cfg=None, temperature=0.25, max_tokens=MAX_TOKENS,
         timeout=TIMEOUT, retries=RETRIES, thinking=None, system=None,
         return_usage=False):
    """发一条 prompt, 返回正文(str)。失败抛 LlmError。

    thinking: None = 不发该字段(换端点时不会因为不认这个参数被 400);
              False = 显式关掉思考(硅基流动的 DeepSeek 会吐大量思考 token,
              既慢又容易把 max_tokens 吃光导致正文被截断)。
    return_usage: True 时返回 (正文, usage dict)。**各厂商 usage 字段名不同**
              (cached_tokens / prompt_cache_hit_tokens / ...), 故这里只原样带出,
              不解析、不假设、不参与任何判定; 调用方落盘即可。缺省 False,
              既有三处调用方行为逐字不变。
    """
    cfg = cfg or config()
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": prompt})
    payload = {"model": cfg["model"], "messages": msgs,
               "temperature": temperature, "max_tokens": max_tokens}
    if thinking is not None:
        payload["enable_thinking"] = bool(thinking)

    last = None
    for i in range(max(0, retries) + 1):
        try:
            import translation_memory as TM
            try:
                data = _post(cfg, payload, timeout)
            except Exception:
                TM.record()
                raise
            TM.record(data.get('usage') if isinstance(data,dict) else None,True)
            ch0 = (data.get("choices") or [{}])[0]
            # finish_reason=="length" = 被 max_tokens 截断。截断的正文**不能**当结果用:
            # 半截 JSON 有可能还能解析出前几项, 会被当成"这一段没问题"。
            if str(ch0.get("finish_reason") or "") == "length":
                raise LlmError("回包被 max_tokens(%d) 截断" % max_tokens)
            content = ch0.get("message", {}).get("content") or ""
            if return_usage:
                return content, (data.get("usage") or {})
            return content
        except LlmError:
            raise
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            # 端点不认 enable_thinking(DashScope 的 qwen-plus 就是)时摘掉立即重发:
            # 参数不兼容不是服务不稳, 退避等待纯属浪费。
            if e.code == 400 and "enable_thinking" in detail and "enable_thinking" in payload:
                payload.pop("enable_thinking", None)
                continue
            last = LlmError("HTTP %s" % e.code)
            if e.code not in (408, 409, 429) and e.code < 500:
                raise last
        except Exception as e:                      # 超时/连接重置
            last = LlmError("%s: %s" % (type(e).__name__, e))
        if i < retries:
            wait = BACKOFF[min(i, len(BACKOFF) - 1)] * (0.7 + random.random() * 0.6)
            time.sleep(wait)
    raise last or LlmError("未知失败")


def parse_json_array(text):
    """从回包里抠出第一个 JSON 数组; 抠不到/解析失败返回 (None, 错误串)。

    宽容: 围栏与前后废话都容忍(reviewer._parse_items 同一策略)。**失败必须返回
    错误串而不是 []** —— "解析失败"与"结论为空"是两回事, 上层据此决定是否重试。
    """
    import re
    m = re.search(r"\[.*\]", text or "", flags=re.S)
    if not m:
        return None, "回包里找不到 JSON 数组"
    try:
        arr = json.loads(m.group(0))
    except Exception as e:
        return None, "JSON 解析失败: %s" % e
    if not isinstance(arr, list):
        return None, "JSON 不是数组"
    return arr, ""


def parse_json_object(text):
    """从回包里抠出第一个 JSON 对象; 失败返回 (None, 错误串)。"""
    import re
    m = re.search(r"\{.*\}", text or "", flags=re.S)
    if not m:
        return None, "回包里找不到 JSON 对象"
    try:
        obj = json.loads(m.group(0))
    except Exception as e:
        return None, "JSON 解析失败: %s" % e
    if not isinstance(obj, dict):
        return None, "JSON 不是对象"
    return obj, ""
