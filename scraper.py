#!/usr/bin/env python3
"""数据抓取：GitHub Trending 页面 + Search API 双通道，REST API 补全元数据。

输出 data/raw.json（中间文件），供 scorer.py 打分使用。
环境变量（都可选）：
  GITHUB_TOKEN        GitHub 令牌，没配也能跑，但每小时只有 60 次 API 额度
  TRENDING_SINCE      daily / weekly / monthly，默认 daily
  TRENDING_LANGUAGES  额外抓取的语言热榜，逗号分隔，默认 python,typescript,go,rust
  SEARCH_TOPICS       Search API 主题，默认 cli,self-hosted,developer-tools,productivity
  SEARCH_DAYS         近多少天活跃，默认 30
  SEARCH_MIN_STARS    主题搜索的最低 Star 数，默认 100
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
RAW_FILE = DATA_DIR / "raw.json"
LATEST_FILE = DATA_DIR / "latest.json"

TRENDING_URL = "https://github.com/trending"
API = "https://api.github.com"
TIMEOUT = 20
RETRIES = 3


def env_list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
TRENDING_SINCE = os.getenv("TRENDING_SINCE", "daily").strip() or "daily"
TRENDING_LANGUAGES = env_list("TRENDING_LANGUAGES", "python,typescript,go,rust")
SEARCH_TOPICS = env_list("SEARCH_TOPICS", "cli,self-hosted,developer-tools,productivity")
SEARCH_DAYS = int(os.getenv("SEARCH_DAYS", "30"))
SEARCH_MIN_STARS = int(os.getenv("SEARCH_MIN_STARS", "100"))
PERIOD_DAYS = {"daily": 1, "weekly": 7, "monthly": 30}.get(TRENDING_SINCE, 1)


def log(msg: str) -> None:
    print(f"[scraper] {msg}", flush=True)


def warn(msg: str) -> None:
    # ::warning:: 会在 GitHub Actions 页面上显示成黄色提示
    prefix = "::warning::" if os.getenv("GITHUB_ACTIONS") else "[scraper] 警告："
    print(f"{prefix}{msg}", flush=True)


# ---------------------------------------------------------------- HTTP 层
class RateState:
    core_remaining: int | None = None
    exhausted = False


RATE = RateState()
session = requests.Session()
session.headers["User-Agent"] = "github-radar-bot/1.0"


def api_headers() -> dict:
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if TOKEN:
        h["Authorization"] = f"Bearer {TOKEN}"
    return h


def http_get(url: str, *, params: dict | None = None, api: bool = False) -> requests.Response | None:
    """带重试的 GET。成功或 404 返回 Response；彻底失败返回 None，绝不抛异常。"""
    headers = api_headers() if api else {"Accept": "text/html"}
    for attempt in range(1, RETRIES + 1):
        try:
            r = session.get(url, params=params, headers=headers, timeout=TIMEOUT)
        except requests.RequestException as e:
            log(f"请求异常（第 {attempt}/{RETRIES} 次）{url}：{e}")
        else:
            if api and "/search/" not in url and "X-RateLimit-Remaining" in r.headers:
                RATE.core_remaining = int(r.headers["X-RateLimit-Remaining"])
            if r.status_code in (200, 404):
                return r
            if api and r.status_code in (403, 429):
                if r.headers.get("X-RateLimit-Remaining") == "0":
                    wait = int(r.headers.get("X-RateLimit-Reset", "0")) - time.time()
                    if 0 < wait <= 70:  # 搜索接口按分钟重置，等一下就好
                        log(f"触发限流，等待 {int(wait) + 1} 秒后重试")
                        time.sleep(wait + 1)
                        continue
                    if "/search/" not in url:
                        RATE.exhausted = True
                    warn("GitHub API 额度已用完，剩余请求跳过。配置 GITHUB_TOKEN 可提升到每小时 5000 次。")
                    return None
                retry_after = int(r.headers.get("Retry-After", "0") or 0)
                if 0 < retry_after <= 70:
                    time.sleep(retry_after)
                    continue
            log(f"HTTP {r.status_code}（第 {attempt}/{RETRIES} 次）{url}")
            if 400 <= r.status_code < 500 and r.status_code not in (403, 429):
                return None  # 参数错误之类，重试也没用
        time.sleep(2 ** attempt)
    return None


def api_get(path: str, params: dict | None = None):
    """调用 GitHub REST API，返回 JSON；额度不足或失败返回 None。"""
    is_search = path.startswith("/search/")
    if not is_search and (RATE.exhausted or (RATE.core_remaining is not None and RATE.core_remaining <= 2)):
        return None
    r = http_get(API + path, params=params, api=True)
    if r is None or r.status_code != 200:
        return None
    try:
        return r.json()
    except ValueError:
        log(f"API 返回的不是 JSON：{path}")
        return None


# ---------------------------------------------------------------- Trending 页面
class TrendingParseError(RuntimeError):
    pass


def to_int(text: str | None) -> int:
    if not text:
        return 0
    m = re.search(r"[\d,]+", text)
    return int(m.group(0).replace(",", "")) if m else 0


def parse_trending(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    rows = soup.select("article.Box-row") or soup.select("article")
    items: list[dict] = []
    for row in rows:
        a = row.select_one("h2 a[href]") or row.select_one("h1 a[href]")
        if not a:
            continue
        full_name = re.sub(r"\s+", "", a["href"]).strip("/")
        if full_name.count("/") != 1:
            continue
        desc_el = row.select_one("p")
        lang_el = row.select_one('[itemprop="programmingLanguage"]')
        stars_el = row.select_one('a[href$="/stargazers"]')
        forks_el = row.select_one('a[href$="/forks"]')
        period_el = row.find(string=re.compile(r"stars?\s+(today|this week|this month)", re.I))
        owner, name = full_name.split("/")
        items.append({
            "full_name": full_name,
            "owner": owner,
            "name": name,
            "html_url": f"https://github.com/{full_name}",
            "description": desc_el.get_text(" ", strip=True) if desc_el else "",
            "language": lang_el.get_text(strip=True) if lang_el else None,
            "stars": to_int(stars_el.get_text() if stars_el else None),
            "forks": to_int(forks_el.get_text() if forks_el else None),
            "stars_period": to_int(str(period_el)) if period_el else 0,
            "period_days": PERIOD_DAYS,
        })
    if not items:
        raise TrendingParseError("页面里没有解析到任何仓库（GitHub 可能改了页面结构，或返回了验证页）")
    for i, it in enumerate(items, 1):
        it["rank"] = i
    return items


def fetch_trending(language: str | None = None) -> list[dict]:
    url = TRENDING_URL + (f"/{language}" if language else "")
    r = http_get(url, params={"since": TRENDING_SINCE})
    if r is None or r.status_code != 200:
        raise TrendingParseError(f"打开 {url} 失败")
    return parse_trending(r.text)


# ---------------------------------------------------------------- Search API
def normalize_api_repo(d: dict) -> dict:
    lic = d.get("license") or {}
    return {
        "full_name": d["full_name"],
        "owner": d["full_name"].split("/")[0],
        "name": d.get("name") or d["full_name"].split("/")[1],
        "html_url": d.get("html_url") or f"https://github.com/{d['full_name']}",
        "description": d.get("description") or "",
        "stars": d.get("stargazers_count", 0),
        "forks": d.get("forks_count", 0),
        "watchers": d.get("subscribers_count"),  # 仅 /repos 接口有；搜索接口没有，后面补
        "language": d.get("language"),
        "topics": d.get("topics") or [],
        "license": lic.get("spdx_id") or lic.get("name"),
        "archived": bool(d.get("archived")),
        "fork": bool(d.get("fork")),
        "pushed_at": d.get("pushed_at"),
        "created_at": d.get("created_at"),
        "homepage": d.get("homepage") or "",
        "size": d.get("size", 0),
        "enriched": True,
    }


def search_topic(topic: str) -> list[dict]:
    since = (dt.date.today() - dt.timedelta(days=SEARCH_DAYS)).isoformat()
    queries = [
        # 近 N 天仍在维护、有一定人气的老项目
        (f"topic:{topic} pushed:>={since} stars:>={SEARCH_MIN_STARS} archived:false", 20),
        # 近 N 天新建、涨得快的新项目
        (f"topic:{topic} created:>={since} stars:>=30 archived:false", 10),
    ]
    out: list[dict] = []
    for q, n in queries:
        data = api_get("/search/repositories", {"q": q, "sort": "stars", "order": "desc", "per_page": n})
        if data is None:
            log(f"主题 {topic} 搜索失败，跳过：{q}")
            continue
        out.extend(normalize_api_repo(d) for d in data.get("items", []))
    return out


# ---------------------------------------------------------------- 补全与排名对比
def enrich(item: dict) -> dict:
    """用 REST API 补全仓库元数据；失败时保留页面抓到的数据。"""
    if item.get("enriched"):
        return item
    data = api_get(f"/repos/{item['full_name']}")
    if not data:
        item.setdefault("topics", [])
        item.setdefault("archived", False)
        item["enriched"] = False
        return item
    merged = normalize_api_repo(data)
    for k in ("rank", "stars_period", "period_days", "sources"):
        if k in item:
            merged[k] = item[k]
    return merged


def fill_watchers(item: dict) -> None:
    """搜索接口不返回 Watch 数，额度够时单独补一次；失败保持 None（未知）。"""
    if item.get("watchers") is not None:
        return
    data = api_get(f"/repos/{item['full_name']}")
    if data:
        item["watchers"] = data.get("subscribers_count")


def check_releases(item: dict) -> None:
    data = api_get(f"/repos/{item['full_name']}/releases", {"per_page": 1})
    if data is None:
        item["has_releases"] = None  # 未知（额度不足或请求失败）
    else:
        item["has_releases"] = bool(data)
        item["latest_release_at"] = data[0].get("published_at") if data else None


def rank_changes(items: list[dict], prev_items: list[dict] | None) -> None:
    """对比上一次快照：标记 NEW、↑3、↓2 或 —。"""
    prev = {x["full_name"]: x.get("rank") for x in (prev_items or []) if x.get("rank")}
    for it in items:
        old = prev.get(it["full_name"])
        if old is None:
            it["rank_change"], it["rank_delta"] = "NEW", None
        else:
            d = old - it["rank"]
            it["rank_delta"] = d
            it["rank_change"] = f"↑{d}" if d > 0 else (f"↓{-d}" if d < 0 else "—")


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        log(f"读取 {path.name} 失败，按空数据处理：{e}")
        return default


def today_cn(iso: str | None = None) -> str:
    """北京时间日期（默认今天）。"""
    t = dt.datetime.fromisoformat(iso) if iso else dt.datetime.now(dt.timezone.utc)
    return t.astimezone(dt.timezone(dt.timedelta(hours=8))).date().isoformat()


def make_baseline(prev: dict, today: str) -> dict:
    """排名对比基准：固定为「上一天最后一次」的榜单，同一天重复运行不会覆盖它。"""
    old = prev.get("baseline")
    if old and old.get("date") == today:
        return old
    return {"date": today, **{
        key: [{"full_name": x["full_name"], "rank": x.get("rank")} for x in prev.get(key, [])]
        for key in ("trending", "practical")
    }}


# ---------------------------------------------------------------- 主流程
def main() -> int:
    DATA_DIR.mkdir(exist_ok=True)
    if not TOKEN:
        warn("没有配置 GITHUB_TOKEN：API 每小时只有 60 次，部分项目只能用页面数据，Release 检查会跳过。")

    prev = load_json(LATEST_FILE, {})
    prev_stars = {x["full_name"]: x.get("stars") for k in ("trending", "practical") for x in prev.get(k, [])}
    candidates: dict[str, dict] = {}

    def add(item: dict, source: str) -> dict:
        cur = candidates.get(item["full_name"])
        if cur is None:
            item["sources"] = [source]
            candidates[item["full_name"]] = item
            return item
        if source not in cur["sources"]:
            cur["sources"].append(source)
        if item.get("stars_period", 0) > cur.get("stars_period", 0):
            cur["stars_period"] = item["stars_period"]
            cur["period_days"] = item.get("period_days", PERIOD_DAYS)
        return cur

    # 1) 总热榜
    trending_ok, trending_error = True, None
    try:
        trending = fetch_trending()
        log(f"总热榜解析到 {len(trending)} 个项目")
    except TrendingParseError as e:
        trending_ok, trending_error = False, str(e)
        warn(f"Trending 抓取失败：{e}。保留上一次的热榜快照。")
        trending = []

    for it in trending:
        add(it, "trending")

    # 2) 分语言热榜（只作为候选池，补充「高实用精选」）
    for lang in TRENDING_LANGUAGES:
        try:
            items = fetch_trending(lang)
            log(f"{lang} 热榜解析到 {len(items)} 个项目")
        except TrendingParseError as e:
            warn(f"{lang} 热榜抓取失败，跳过：{e}")
            continue
        for it in items:
            it.pop("rank", None)
            add(it, f"trending:{lang}")

    # 3) Search API 按主题拉取
    for topic in SEARCH_TOPICS:
        items = search_topic(topic)
        log(f"主题 {topic} 拿到 {len(items)} 个项目")
        for it in items:
            add(it, f"topic:{topic}")

    if not candidates and not prev.get("trending"):
        warn("所有通道都失败了，本次不写入数据。")
        return 1

    # 4) 补全元数据（总热榜优先，额度不够时后面的保留页面数据）
    order = sorted(candidates.values(), key=lambda x: (x.get("rank") is None, x.get("rank") or 0))
    for it in order:
        candidates[it["full_name"]] = enrich(it)
    trending = [candidates[it["full_name"]] for it in trending]

    # 5) Release 检查（额度够才做）
    for it in sorted(candidates.values(), key=lambda x: (x.get("rank") is None, -x.get("stars", 0))):
        check_releases(it)
        fill_watchers(it)

    for name, it in candidates.items():
        it["stars_prev"] = prev_stars.get(name)

    # 6) 排名对比
    baseline = make_baseline(prev, today_cn())
    if trending_ok:
        rank_changes(trending, baseline["trending"])
    else:
        trending = prev.get("trending", [])
        for it in trending:
            it["stale"] = True

    unknown = sum(1 for x in candidates.values() if x.get("has_releases") is None)
    raw = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "trending_since": TRENDING_SINCE,
        "baseline": baseline,
        "trending_ok": trending_ok,
        "trending_error": trending_error,
        "rate_limited": RATE.exhausted,
        "trending": trending,
        "candidates": list(candidates.values()),
    }
    RAW_FILE.write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"完成：热榜 {len(trending)} 个，候选 {len(candidates)} 个，"
        f"未补全 {sum(1 for x in candidates.values() if not x.get('enriched'))} 个，"
        f"Release 未知 {unknown} 个 → {RAW_FILE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # 兜底：任何意外都不破坏旧快照
        warn(f"抓取脚本意外出错，保留旧数据：{type(e).__name__}: {e}")
        sys.exit(1)
