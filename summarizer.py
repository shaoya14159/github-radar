#!/usr/bin/env python3
"""AI 中文摘要：为 data/latest.json 里的项目生成 category / one_liner / intro / uses / who_needs_it。

兼容 OpenAI 格式的接口（OpenAI、DeepSeek、通义千问、Kimi、智谱、硅基流动等都可以）。
环境变量：
  LLM_API_KEY        必填才会调用 AI；不配时用规则兜底（不写缓存，之后配了 Key 会重新生成）
  LLM_BASE_URL       默认 https://api.openai.com/v1
  LLM_MODEL          默认 gpt-4o-mini
  MAX_NEW_SUMMARIES  单次最多新摘要多少个项目，默认 80（控制花费）
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
LATEST_FILE = DATA_DIR / "latest.json"
CACHE_FILE = DATA_DIR / "summary_cache.json"

API_KEY = os.getenv("LLM_API_KEY", "").strip()
BASE_URL = (os.getenv("LLM_BASE_URL", "").strip() or "https://api.openai.com/v1").rstrip("/")
MODEL = os.getenv("LLM_MODEL", "").strip() or "gpt-4o-mini"
MAX_NEW = int(os.getenv("MAX_NEW_SUMMARIES", "80"))
BATCH_SIZE = 5

CATEGORIES = ["命令行工具", "自托管", "AI效率", "开发工具", "网络调试", "文档转换",
              "数据处理", "安全", "前端UI", "运维部署", "学习资源", "其他"]

SYSTEM_PROMPT = f"""你是开源项目编辑，用简体中文为 GitHub 项目写让普通人看得懂的导读，只根据给出的资料写，不要编造。
对每个项目输出：
- category：只能从这些里选一个：{"、".join(CATEGORIES)}
- one_liner：一句话说清它解决什么痛点，30 字以内，不要以「这是」「一个」开头，不要写项目名
- intro：这是什么、解决什么问题，2~3 句、120 字以内，少用术语，英文术语后用括号写中文意思
- uses：能拿它干嘛，2~3 条具体使用场景，每条 30 字以内
- who_needs_it：适合人群，1~3 个短标签，每个 8 字以内，如「后端开发」「NAS 玩家」「运维」
只输出 JSON：{{"items":[{{"full_name":"...","category":"...","one_liner":"...","intro":"...","uses":["..."],"who_needs_it":["..."]}}]}}"""


def log(msg: str) -> None:
    print(f"[summarizer] {msg}", flush=True)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        log(f"读取 {path.name} 失败：{e}")
        return default


def fingerprint(it: dict) -> str:
    return hashlib.sha1((it.get("description") or "").encode("utf-8")).hexdigest()[:10]


# ---------------------------------------------------------------- 规则兜底
# 按「命中的不同关键词数」打分，名称和主题标签加倍；AI 权重调低，避免沾个 AI 字样就归为 AI
RULES = [
    ("自托管", r"self[- ]?hosted|selfhosted|homelab|\bnas\b|docker-compose"),
    ("命令行工具", r"\bcli\b|terminal|command[- ]line|\btui\b|\bshell\b"),
    ("网络调试", r"\bproxy\b|\bhttp\b|network|\bdns\b|\bvpn\b|\bpacket|\bcurl\b|api client|websocket|remote desktop|\bssh\b|tunnel"),
    ("文档转换", r"\bpdf\b|markdown|docx|\bepub\b|converter|\bocr\b|\bdocuments?\b"),
    ("安全", r"security|pentest|vulnerab|\bctf\b|exploit|password|encrypt|malware|privacy"),
    ("运维部署", r"kubernetes|\bk8s\b|devops|\bdeploy|monitoring|observability|ci/cd|infrastructure|\bcontainers?\b"),
    ("数据处理", r"database|\bsql\b|\betl\b|analytics|scraper|scraping|crawler|dataset"),
    ("前端UI", r"\breact\b|\bvue\b|\bcss\b|\bui\b|components?\b|frontend|svelte|tailwind"),
    ("学习资源", r"awesome|tutorial|\bcourse\b|roadmap|interview|\bbooks?\b"),
    ("开发工具", r"\bsdk\b|framework|library|\beditor\b|\bide\b|linter|compiler|debugger|\bgit\b|programming language"),
    ("AI效率", r"\bllms?\b|\bgpt\b|\bai\b|\bagents?\b|\brag\b|\bmcp\b|copilot|chatbot|openai|claude|diffusion|ollama"),
]
RULE_WEIGHT = {"AI效率": 0.6}


def rule_category(it: dict) -> str:
    strong = f"{it.get('name', '')} {' '.join(it.get('topics') or [])}".lower()
    desc = (it.get("description") or "").lower()
    best, best_score = "其他", 0.0
    for cat, pattern in RULES:
        hits = 2 * len(set(re.findall(pattern, strong))) + len(set(re.findall(pattern, desc)))
        hits *= RULE_WEIGHT.get(cat, 1.0)
        if hits > best_score:
            best, best_score = cat, hits
    return best


WHO = {
    "AI效率": ["AI 爱好者", "效率党"], "自托管": ["NAS 玩家", "自建服务"], "命令行工具": ["终端用户", "开发者"],
    "网络调试": ["后端开发", "网络排障"], "文档转换": ["办公人群", "内容创作者"], "安全": ["安全研究", "运维"],
    "运维部署": ["运维", "后端开发"], "数据处理": ["数据分析", "后端开发"], "前端UI": ["前端开发"],
    "学习资源": ["学生", "转行入门"], "开发工具": ["开发者"], "其他": ["开发者"],
}


def rule_summary(it: dict) -> dict:
    cat = rule_category(it)
    desc = (it.get("description") or "").strip()
    return {"category": cat, "one_liner": (desc[:80] + "…") if len(desc) > 80 else (desc or "暂无简介"),
            "who_needs_it": WHO[cat], "ai_summary": False}


# ---------------------------------------------------------------- LLM 调用
def readme_excerpt(full_name: str) -> str:
    """取 README 开头给 AI 当资料；拿不到就返回空串。"""
    try:
        r = requests.get(f"https://cdn.jsdelivr.net/gh/{full_name}/README.md", timeout=20)
    except requests.RequestException:
        return ""
    if r.status_code != 200:
        return ""
    text = r.content.decode("utf-8", "replace")
    text = re.sub(r"```.*?```|<!--.*?-->|<[^>]+>|!\[[^\]]*\]\([^)]*\)", " ", text, flags=re.S)
    return re.sub(r"\s+", " ", text)[:1500]


def parse_json_text(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()  # 去掉推理模型的思考内容
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("回复里没有 JSON")
    return json.loads(m.group(0))


def call_llm(batch: list[dict]) -> list[dict]:
    repos = [{
        "full_name": it["full_name"],
        "description": (it.get("description") or "")[:300],
        "language": it.get("language"),
        "topics": (it.get("topics") or [])[:8],
        "stars": it.get("stars"),
        "readme": readme_excerpt(it["full_name"]),
    } for it in batch]
    payload = {
        "model": MODEL,
        "temperature": 0.3,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(repos, ensure_ascii=False)},
        ],
        "response_format": {"type": "json_object"},
    }
    headers = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}
    last_err = ""
    for attempt in range(1, 4):
        try:
            r = requests.post(f"{BASE_URL}/chat/completions", json=payload, headers=headers, timeout=90)
        except requests.RequestException as e:
            last_err = str(e)
        else:
            if r.status_code == 400 and "response_format" in payload:
                payload.pop("response_format")  # 部分接口不支持 JSON 模式，去掉再试
                continue
            if r.status_code in (401, 403):
                raise RuntimeError(f"LLM 接口鉴权失败（HTTP {r.status_code}），请检查 LLM_API_KEY / LLM_BASE_URL")
            if r.status_code == 200:
                try:
                    content = r.json()["choices"][0]["message"]["content"]
                    return parse_json_text(content).get("items", [])
                except (KeyError, IndexError, ValueError) as e:
                    last_err = f"解析回复失败：{e}"
            else:
                last_err = f"HTTP {r.status_code}: {r.text[:200]}"
        log(f"LLM 调用失败（第 {attempt}/3 次）：{last_err}")
        time.sleep(3 * attempt)
    raise RuntimeError(last_err)


def clean(result: dict, it: dict) -> dict:
    cat = str(result.get("category") or "").strip()
    who = result.get("who_needs_it") or []
    if isinstance(who, str):
        who = re.split(r"[、,，/；;\s]+", who)
    who = [str(w).strip()[:10] for w in who if str(w).strip()][:3]
    one = str(result.get("one_liner") or "").strip() or rule_summary(it)["one_liner"]
    uses = result.get("uses") or []
    if isinstance(uses, str):
        uses = [uses]
    return {"category": cat if cat in CATEGORIES else "其他", "one_liner": one[:60],
            "intro": str(result.get("intro") or "").strip()[:200],
            "uses": [str(u).strip()[:50] for u in uses if str(u).strip()][:3],
            "who_needs_it": who or ["开发者"]}


# ---------------------------------------------------------------- 主流程
def main() -> int:
    latest = load_json(LATEST_FILE, None)
    if not latest:
        log("找不到 data/latest.json，请先运行 scorer.py")
        return 1
    cache: dict = load_json(CACHE_FILE, {})

    items = [it for k in ("trending", "practical", "weekly", "rising", "acclaimed") for it in latest.get(k, [])]
    unique = {it["full_name"]: it for it in items}
    todo = [it for name, it in unique.items()
            if name not in cache or cache[name].get("fp") != fingerprint(it) or not cache[name].get("intro")]
    log(f"共 {len(unique)} 个项目，缓存命中 {len(unique) - len(todo)} 个，待摘要 {len(todo)} 个")

    if todo and not API_KEY:
        log("没有配置 LLM_API_KEY，未缓存的项目改用规则生成简介（不写入缓存）")
    elif todo:
        todo = todo[:MAX_NEW]
        log(f"调用 {MODEL} @ {BASE_URL}，本次处理 {len(todo)} 个")
        for i in range(0, len(todo), BATCH_SIZE):
            batch = todo[i:i + BATCH_SIZE]
            try:
                results = {r.get("full_name"): r for r in call_llm(batch) if isinstance(r, dict)}
            except RuntimeError as e:
                log(f"本批失败，改用规则兜底：{e}")
                if "鉴权失败" in str(e):
                    break
                continue
            for it in batch:
                if it["full_name"] in results:
                    cache[it["full_name"]] = {**clean(results[it["full_name"]], it), "fp": fingerprint(it)}
            CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")

    ai_count = 0
    for it in items:
        c = cache.get(it["full_name"])
        if c:
            it.update(category=c["category"], one_liner=c["one_liner"], who_needs_it=c["who_needs_it"], ai_summary=True,
                      intro=c.get("intro", ""), uses=c.get("uses", []))
            ai_count += 1
        else:
            it.update(rule_summary(it))

    LATEST_FILE.write_text(json.dumps(latest, ensure_ascii=False, indent=1), encoding="utf-8")
    if cache:
        CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    log(f"完成：AI 摘要 {ai_count} 条，规则兜底 {len(items) - ai_count} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
