#!/usr/bin/env python3
"""高实用打分与噪音过滤：读取 data/raw.json，输出 data/latest.json。

utility_score（0-100）= 维护活跃度 25 + 开源协议 10 + 实用信号 30 + 增速潜力 25 + 人气底分 10；新项目且无发布版本扣 15
环境变量（可选）：PRACTICAL_LIMIT（精选条数，默认 60）、PRACTICAL_MIN_SCORE（入选最低分，默认 40）
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import sys
from pathlib import Path

from summarizer import rule_summary

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
RAW_FILE = DATA_DIR / "raw.json"
LATEST_FILE = DATA_DIR / "latest.json"
CACHE_FILE = DATA_DIR / "summary_cache.json"
HISTORY_FILE = DATA_DIR / "history.json"
HISTORY_DAYS = 14

PRACTICAL_LIMIT = int(os.getenv("PRACTICAL_LIMIT", "60"))
PRACTICAL_MIN_SCORE = int(os.getenv("PRACTICAL_MIN_SCORE", "40"))
NEW_PROJECT_DAYS, NEW_PROJECT_PENALTY = 30, 15
WINDOW, MAX_SAME = 9, 4

# 合集 / 教程类关键词
NOISE_PATTERNS = re.compile(
    r"awesome|roadmap|interview|prompts?\b|tutorial|cheat-?sheet|leetcode|"
    r"free-programming-books|books?\b|course|learning-path|study-notes|面试|教程|学习路线",
    re.I,
)
# 不算「实际代码」的主语言
NON_CODE_LANGS = {None, "", "Markdown", "TeX", "HTML", "Jupyter Notebook"}

CLI_RE = re.compile(r"\b(cli|command[- ]line|terminal|tui|shell)\b", re.I)
DOCKER_RE = re.compile(r"\b(docker|self[- ]hosted|selfhosted|docker-compose|kubernetes|helm)\b", re.I)
INSTALL_RE = re.compile(r"\b(brew install|pip install|npm i|cargo install|go install|binary|executable)\b", re.I)


def log(msg: str) -> None:
    print(f"[scorer] {msg}", flush=True)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        log(f"读取 {path.name} 失败：{e}")
        return default


def days_since(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        t = dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, (dt.datetime.now(dt.timezone.utc) - t).total_seconds() / 86400)


def text_of(it: dict) -> str:
    return " ".join([it.get("name", ""), it.get("description") or "", " ".join(it.get("topics") or [])])


# ---------------------------------------------------------------- 噪音过滤
def noise_reason(it: dict) -> str | None:
    if it.get("archived"):
        return "已归档"
    if it.get("fork"):
        return "Fork 仓库"
    has_code = it.get("language") not in NON_CODE_LANGS
    has_release = bool(it.get("has_releases"))
    if NOISE_PATTERNS.search(it.get("name", "")) and not has_release:
        return "合集/教程类仓库名"
    desc = (it.get("description") or "") + " " + " ".join(it.get("topics") or [])
    if NOISE_PATTERNS.search(desc) and not has_release and not has_code:
        return "合集/教程类且无代码或 Release"
    return None


# ---------------------------------------------------------------- 打分
def daily_growth(it: dict) -> float:
    """估算每天新增 Star：Trending 数据 > 与上次快照对比 > 新项目平均值。"""
    if it.get("stars_period"):
        return it["stars_period"] / max(1, it.get("period_days") or 1)
    prev = it.get("stars_prev")
    if isinstance(prev, int) and it.get("stars", 0) > prev:
        return it["stars"] - prev
    age = days_since(it.get("created_at"))
    if age is not None and age <= 90:
        return it.get("stars", 0) / max(age, 1)
    return 0.0


def reputation(it: dict) -> float:
    """口碑综合分：Star、Fork、Watch 取对数后加权（Watch 未知时按 Star 的 1/20 估算）。"""
    stars = it.get("stars") or 0
    w = it.get("watchers")
    if w is None:
        w = stars / 20
    return 0.4 * math.log10(1 + stars) + 0.35 * math.log10(1 + (it.get("forks") or 0)) + 0.25 * math.log10(1 + w)


def score(it: dict) -> tuple[int, dict]:
    detail: dict[str, float] = {}

    # 维护活跃度 25
    d = days_since(it.get("pushed_at"))
    if d is None:
        detail["activity"] = 8  # 未知时给保守分
    else:
        detail["activity"] = 25 if d <= 7 else 18 if d <= 30 else 10 if d <= 90 else 4 if d <= 365 else 0

    # 开源协议 10
    lic = it.get("license")
    detail["license"] = 0 if not lic else (5 if lic in ("NOASSERTION", "Other") else 10)

    # 实用信号 30：Release 12 + Docker/自托管 9 + CLI/易安装 9
    t = text_of(it) + " " + (it.get("homepage") or "")
    detail["release"] = 12 if it.get("has_releases") else 0
    detail["docker"] = 9 if DOCKER_RE.search(t) else 0
    detail["cli"] = 9 if CLI_RE.search(t) else (5 if INSTALL_RE.search(t) else 0)

    # 增速潜力 25：绝对增速 15 + 相对总 Star 的增速 10
    stars = max(1, it.get("stars", 0))
    g = daily_growth(it)
    absolute = 15 * min(1.0, math.log10(1 + g) / math.log10(1001))
    relative = 10 * min(1.0, (g / stars) / 0.02)  # 一天涨 2% 即满分
    detail["growth"] = round(absolute + relative, 1)

    # 人气底分 10：Star 4（10 万满分）+ Fork 3（1 万满分）+ Watch 3（3000 满分）；Watch 未知时按 Star 比例估算
    star_part = min(1.0, math.log10(stars) / 5)
    fork_part = min(1.0, math.log10(1 + (it.get("forks") or 0)) / 4)
    w = it.get("watchers")
    watch_part = star_part if w is None else min(1.0, math.log10(1 + w) / math.log10(3001))
    detail["popularity"] = round(4 * star_part + 3 * fork_part + 3 * watch_part, 1)

    # 新项目观察期：创建不足 30 天又没发布过版本，扣分并标记（has_releases 为 None 表示未知，不扣）
    it["unverified"] = is_unverified(it)
    if it["unverified"]:
        detail["unverified"] = -NEW_PROJECT_PENALTY

    total = int(round(max(0, min(100, sum(detail.values())))))
    return total, detail


def is_unverified(it: dict) -> bool:
    age = days_since(it.get("created_at"))
    return age is not None and age < NEW_PROJECT_DAYS and it.get("has_releases") is False


# ---------------------------------------------------------------- 同类限量
def category_of(it: dict, cache: dict) -> str:
    c = cache.get(it["full_name"])
    return (c or {}).get("category") or rule_summary(it)["category"]


def diversify(items: list[dict], cache: dict) -> list[dict]:
    """按分数从高到低排，但任意连续 9 个（约 3 行卡片）里同一分类最多 4 个；超出的往后顺延。"""
    rest = [(category_of(it, cache), it) for it in items]
    out, recent = [], []
    while rest:
        window = recent[-(WINDOW - 1):]
        i = next((i for i, (c, _) in enumerate(rest) if window.count(c) < MAX_SAME), 0)
        cat, it = rest.pop(i)
        out.append(it)
        recent.append(cat)
    return out


# ---------------------------------------------------------------- 历史：连续上榜与本周榜
HISTORY_KEYS = ["rank", "full_name", "owner", "name", "html_url", "description", "stars", "stars_period",
                "forks", "watchers", "language", "topics", "license", "utility_score", "unverified"]


def update_history(history: dict, date: str, trending: list[dict], stale: bool) -> dict:
    """按天记录热榜；抓取失败（stale）的那天不记，避免把旧榜单当成新的一天。"""
    if not stale and trending:
        history[date] = {it["full_name"]: {k: it[k] for k in HISTORY_KEYS if k in it} for it in trending}
    return {d: history[d] for d in sorted(history)[-HISTORY_DAYS:]}


def streak(history: dict, name: str, date: str) -> int:
    """到 date 为止连续上榜的天数。中间缺一天记录不算断，缺两天以上算断。"""
    count, prev = 0, dt.date.fromisoformat(date)
    for d in sorted((x for x in history if x <= date), reverse=True):
        day = dt.date.fromisoformat(d)
        if (prev - day).days > 2 or name not in history[d]:
            break
        count, prev = count + 1, day
    return count


def weekly_board(history: dict, date: str) -> list[dict]:
    """最近 7 天上过热榜的项目：先按上榜天数，再按期间新增 Star 排。"""
    start = (dt.date.fromisoformat(date) - dt.timedelta(days=6)).isoformat()
    board: dict[str, dict] = {}
    for d in sorted(x for x in history if start <= x <= date):
        for name, it in history[d].items():
            old = board.get(name, {})
            board[name] = {
                **it,
                "days_on_board": old.get("days_on_board", 0) + 1,
                "best_rank": min(old.get("best_rank", 999), it.get("rank") or 999),
                "stars_period": old.get("stars_period", 0) + (it.get("stars_period") or 0),
            }
    out = sorted(board.values(), key=lambda x: (x["days_on_board"], x["stars_period"]), reverse=True)
    for i, it in enumerate(out, 1):
        it["rank"] = i
    return out


# ---------------------------------------------------------------- 输出
PUBLIC_KEYS = [
    "rank", "rank_change", "rank_delta", "full_name", "owner", "name", "html_url", "description",
    "stars", "stars_period", "growth", "forks", "watchers", "language", "topics", "license", "archived", "pushed_at",
    "created_at", "has_releases", "utility_score", "score_detail", "unverified", "streak", "days_on_board", "best_rank", "sources", "stale",
    "category", "one_liner", "who_needs_it", "ai_summary",
]


def public(it: dict) -> dict:
    return {k: it[k] for k in PUBLIC_KEYS if k in it}


def attach_cached_summary(it: dict, cache: dict) -> None:
    c = cache.get(it["full_name"])
    if c:
        it.update(category=c.get("category"), one_liner=c.get("one_liner"),
                  who_needs_it=c.get("who_needs_it") or [], ai_summary=True)


def main() -> int:
    raw = load_json(RAW_FILE, None)
    if not raw:
        log("找不到 data/raw.json，请先运行 scraper.py")
        return 1
    prev = load_json(LATEST_FILE, {})
    cache = load_json(CACHE_FILE, {})

    pool: dict[str, dict] = {it["full_name"]: it for it in raw.get("candidates", [])}
    for it in pool.values():
        it["utility_score"], it["score_detail"] = score(it)
        it["noise"] = noise_reason(it)

    # 今日热榜：保持 Trending 原始顺序，只剔除已归档
    trending = []
    for t in raw.get("trending", []):
        it = pool.get(t["full_name"], t)
        if "utility_score" not in it:
            it["utility_score"], it["score_detail"] = score(it)
        for k in ("rank", "rank_change", "rank_delta", "stale"):
            if k in t:
                it[k] = t[k]
        if not it.get("archived"):
            trending.append(it)

    # 高实用精选
    filtered = [it for it in pool.values() if not it["noise"]]
    dropped = len(pool) - len(filtered)
    filtered.sort(key=lambda x: (x["utility_score"], x.get("stars", 0)), reverse=True)
    practical = [dict(it) for it in filtered if it["utility_score"] >= PRACTICAL_MIN_SCORE][:PRACTICAL_LIMIT]
    practical = diversify(practical, cache)
    for i, it in enumerate(practical, 1):
        it["rank"] = i
        it.pop("stale", None)

    # 排名变化（复用 scraper 里的对比逻辑）
    from scraper import rank_changes, today_cn
    baseline = raw.get("baseline") or {}
    rank_changes(practical, baseline.get("practical"))

    stale = not raw.get("trending_ok", True)
    date = today_cn(raw.get("generated_at"))
    history = update_history(load_json(HISTORY_FILE, {}), date, trending, stale)
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for it in trending + practical:
        it["streak"] = streak(history, it["full_name"], date)
    weekly = weekly_board(history, date)

    # 新星榜（日均新增星星最多）与口碑榜（Star/Fork/Watch 综合最高），都沿用噪音过滤
    for it in pool.values():
        it["growth"] = round(daily_growth(it), 1)
    rising = sorted((dict(it) for it in filtered if it["growth"] > 0), key=lambda x: x["growth"], reverse=True)[:30]
    acclaimed = sorted((dict(it) for it in filtered), key=reputation, reverse=True)[:30]
    for board in (rising, acclaimed):
        for i, it in enumerate(board, 1):
            it["rank"] = i
            for k in ("rank_change", "rank_delta", "stale"):
                it.pop(k, None)
    for it in trending + practical:
        it["growth"] = round(daily_growth(it), 1)

    for it in trending + practical + weekly + rising + acclaimed:
        attach_cached_summary(it, cache)

    notice = None
    if not raw.get("trending_ok"):
        notice = "今天 Trending 页面抓取失败，热榜显示的是上一次的数据。"
    elif raw.get("rate_limited"):
        notice = "GitHub API 额度不足，部分项目信息可能不完整。"

    latest = {
        "updated_at": raw.get("generated_at"),
        "trending_since": raw.get("trending_since", "daily"),
        "trending_stale": not raw.get("trending_ok", True),
        "notice": notice,
        "baseline": baseline,
        "stats": {
            "candidates": len(pool),
            "filtered_noise": dropped,
            "trending": len(trending),
            "practical": len(practical),
        },
        "trending": [public(it) for it in trending],
        "practical": [public(it) for it in practical],
        "weekly": [public(it) for it in weekly],
        "rising": [public(it) for it in rising],
        "acclaimed": [public(it) for it in acclaimed],
        "history_days": len(history),
    }
    LATEST_FILE.write_text(json.dumps(latest, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"完成：候选 {len(pool)} 个，过滤噪音 {dropped} 个，热榜 {len(trending)} 个，精选 {len(practical)} 个")
    return 0


if __name__ == "__main__":
    sys.exit(main())
