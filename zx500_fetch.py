# -*- coding: utf-8 -*-
"""
zx500_fetch.py —— 抓取竞彩足球数据三件套（不涉及任何购彩操作，仅供数据研究）

  A. 官方赔率 API    体彩官方 webapi.sporttery.cn（免验证，requests 直抓）
  B. trade 页        500彩票网 trade.500.com/jczq/（免验证，requests 直抓，GBK 编码）
  C. zx 资讯页       zx.500.com/jczq/（EdgeOne 人机验证，需人工点验证码 → 有头浏览器）

用法:
    python zx500_fetch.py                # A+B+C 全抓（C 默认 zx.500.com/jczq/）
    python zx500_fetch.py URL1 ...       # 自定义浏览器抓取页（A/B 照抓）
    python zx500_fetch.py --no-browser   # 只抓 A+B（requests，不弹浏览器）

产物（全部存 data/zx500/）:
    official_odds_<date>.json   官方 API 原始响应
    official_odds_summary.csv   每场 胜平负赔率 + 反推返还率
    trade_jczq_<date>.html/.txt trade 页原始 HTML + 提取正文
    zx_500_com_*.html/.txt/.png 浏览器抓取页
    cookies.json                验证通过后的浏览器 cookie（供复用）

提示: profile 持久化在 data/zx500/profile，验证码通过一次后下次大概率免验证。
"""
import csv
import io
import json
import os
import re
import sys
import time
import datetime

import requests
from playwright.sync_api import sync_playwright

BASE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE, "data", "zx500")
PROFILE_DIR = os.path.join(OUT_DIR, "profile")
DEFAULT_URLS = ["https://zx.500.com/jczq/"]
WAIT_CAPTCHA_MAX = 300   # 人工点验证码最长等待秒数
POLL_SEC = 2
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
HEADERS = {"User-Agent": UA}

OFFICIAL_API = ("https://webapi.sporttery.cn/gateway/jc/football/"
                "getMatchCalculatorV1.qry?poolCode=had,hadhhad&channel=c")
TRADE_URL = "https://trade.500.com/jczq/"
TODAY = datetime.date.today().isoformat()


# ────────────────────────── A. 官方赔率 API ──────────────────────────

def fetch_official_api():
    """体彩官方竞彩赔率。返回统计 dict；失败返回 None。"""
    print(f"== [A] 官方赔率 API: {OFFICIAL_API}")
    try:
        r = requests.get(OFFICIAL_API, headers={**HEADERS,
                         "Referer": "https://www.sporttery.cn/"}, timeout=20)
        r.raise_for_status()
        d = r.json()
        ms = d["value"]["matchInfoList"]
    except Exception as e:
        print(f"  ❌ 官方 API 失败: {e!r}")
        return None

    rows = []
    for day in ms:
        for m in day.get("subMatchList") or []:
            had = m.get("had") or {}
            o = [had.get("h"), had.get("d"), had.get("a")]
            if not all(o):
                continue
            o = [float(x) for x in o]
            ret = 1.0 / sum(1.0 / x for x in o)   # 反推返还率 = 1/Σ(1/odds)
            rows.append({
                "场次": m.get("matchNumStr"),
                "联赛": m.get("leagueAbbName"),
                "开赛": (m.get("matchDate") or "") + " " + (m.get("matchTime") or ""),
                "主队": m.get("homeTeamAbbName"),
                "客队": m.get("awayTeamAbbName"),
                "胜": o[0], "平": o[1], "负": o[2],
                "让球": had.get("goalLine"),
                "返还率": round(ret, 4),
            })

    if not rows:
        print("  ⚠️ 官方 API 无含胜平负赔率的场次")
        return None

    json_path = os.path.join(OUT_DIR, f"official_odds_{TODAY}.json")
    io.open(json_path, "w", encoding="utf-8").write(
        json.dumps(d, ensure_ascii=False))
    csv_path = os.path.join(OUT_DIR, "official_odds_summary.csv")
    with io.open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    rets = [r["返还率"] for r in rows]
    print(f"  ✅ {len(rows)} 场，返还率 min={min(rets):.4f} / max={max(rets):.4f}")
    print(f"  💾 official_odds_{TODAY}.json（原始响应）+ official_odds_summary.csv（{len(rows)} 行）")
    return {"n": len(rows), "return_min": min(rets), "return_max": max(rets)}


# ────────────────────────── B. trade 赛程赔率页 ──────────────────────────

def strip_tags(html):
    t = re.sub(r"<script[\s\S]*?</script>", "", html)
    t = re.sub(r"<style[\s\S]*?</style>", "", t)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", t)


def fetch_trade_page():
    print(f"== [B] trade 赛程赔率页: {TRADE_URL}")
    try:
        r = requests.get(TRADE_URL, headers=HEADERS, timeout=20)
        r.raise_for_status()
        html = r.content.decode("gbk", errors="replace")  # 500 站为 GBK
    except Exception as e:
        print(f"  ❌ trade 页失败: {e!r}")
        return False
    if "EdgeOne" in html[:5000] or len(html) < 30000:
        print(f"  ⚠️ trade 页异常（疑似被拦或内容过短 {len(html)}B），仍照存")
    txt = strip_tags(html)
    io.open(os.path.join(OUT_DIR, f"trade_jczq_{TODAY}.html"), "w", encoding="utf-8").write(html)
    io.open(os.path.join(OUT_DIR, f"trade_jczq_{TODAY}.txt"), "w", encoding="utf-8").write(txt)
    # 粗提取胜平负赔率三元组行数（形如 x.xx x.xx x.xx）
    odds_rows = re.findall(r"\b(\d\.\d{2})\s+(\d\.\d{2})\s+(\d\.\d{2})\b", txt)
    print(f"  ✅ html {len(html)}B / 正文 {len(txt)} 字，疑似赔率三元组 {len(odds_rows)} 组")
    print(f"  💾 trade_jczq_{TODAY}.html / .txt")
    return True


# ────────────────────────── C. 浏览器抓取（验证码人工点） ──────────────────────────

def is_captcha_page(text):
    """EdgeOne 验证页特征：文本极短且含『验证』或 EdgeOne 字样。"""
    t = text.strip()
    if len(t) > 600:
        return False
    return ("验证" in t) or ("EdgeOne" in t) or ("uuid" in t)


def slug(url):
    s = re.sub(r"https?://", "", url)
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")
    return s[:60] or "page"


def wait_pass(page, url):
    """等待人工通过验证。返回 True=已通过（含本来就没拦）。"""
    for i in range(WAIT_CAPTCHA_MAX // POLL_SEC):
        try:
            txt = page.inner_text("body")
        except Exception:
            txt = ""
        if not is_captcha_page(txt):
            if i > 0:
                print("  ✅ 验证通过，继续")
            return True
        if i == 0:
            print("  ⚠️ 检测到 EdgeOne 人机验证 —— 请在弹出的浏览器窗口中手动点击验证码")
            print(f"     （最长等待 {WAIT_CAPTCHA_MAX} 秒，每 {POLL_SEC} 秒自动检测一次）")
        time.sleep(POLL_SEC)
    print("  ❌ 等待超时，未通过验证")
    return False


def save_page(page, url):
    name = slug(url)
    try:
        html = page.content()
        txt = page.inner_text("body")
        page.screenshot(path=os.path.join(OUT_DIR, name + ".png"), full_page=False)
        io.open(os.path.join(OUT_DIR, name + ".html"), "w", encoding="utf-8").write(html)
        io.open(os.path.join(OUT_DIR, name + ".txt"), "w", encoding="utf-8").write(txt)
        print(f"  💾 已保存 {name}.html / .txt / .png （html {len(html)}B, 正文 {len(txt)} 字）")
        return name
    except Exception as e:
        print(f"  ❌ 保存失败 {url}: {e!r}")
        return None


def run_browser(urls):
    saved = []
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            PROFILE_DIR,
            headless=False,  # 必须有头，人机验证需要真实交互
            user_agent=UA,
            locale="zh-CN",
            viewport={"width": 1380, "height": 920},
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        for url in urls:
            print(f"== [C] 打开 {url}")
            try:
                page.goto(url, timeout=60000, wait_until="domcontentloaded")
            except Exception as e:
                print(f"  goto 异常（可能验证中自动刷新，继续等待）: {e!r:.200}")
            page.wait_for_timeout(3000)
            if wait_pass(page, url):
                page.wait_for_timeout(1500)  # 等动态内容渲染
                if save_page(page, url):
                    saved.append(url)
        # 通过验证后把 cookie 落盘一份，供 requests 直接复用（可选）
        try:
            cookies = ctx.cookies(urls[0])
            io.open(os.path.join(OUT_DIR, "cookies.json"), "w", encoding="utf-8").write(
                str(cookies))
            print(f"  💾 cookies 已存 {OUT_DIR}/cookies.json（{len(cookies)} 条）")
        except Exception:
            pass
        print("== 浏览器抓取完成，5 秒后自动关闭（Ctrl+C 可立即关闭）")
        time.sleep(5)
        ctx.close()
    return saved


def main():
    argv = sys.argv[1:]
    no_browser = "--no-browser" in argv
    urls = [a for a in argv if not a.startswith("--")] or DEFAULT_URLS
    os.makedirs(OUT_DIR, exist_ok=True)

    api_stat = fetch_official_api()          # A：官方 API
    fetch_trade_page()                        # B：trade 页
    if not no_browser:                        # C：浏览器抓取
        run_browser(urls)

    if api_stat:
        print(f"== 全部完成。官方 API: {api_stat['n']} 场, "
              f"返还率 {api_stat['return_min']*100:.2f}%~{api_stat['return_max']*100:.2f}%")
    else:
        print("== 完成（官方 API 失败，其余见上方日志）")
    print(f"== 结果目录: {OUT_DIR}")
    return api_stat


if __name__ == "__main__":
    main()
