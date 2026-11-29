# -*- coding: utf-8 -*-
"""
钟摆v2 候选池修法（O3）效果回顾 —— 只读统计脚本
================================================
用途：统计指定日期区间内 3D 主线（钟摆v2）的注数分布、成本与结算结果，
      并可用备份模块**重算同窗口 O1（修法前）反事实**做公平对照。
**只读 profit_loss.json / 3d_history.json，不写台账、不改出号、不结算。**

口径说明：
- 主线注数 = len(recommendations) - 16（push_type 含「大小形态」且注数 > 16 时）
- 「静默 0 注」= 台账该日 0 注且 draw 为「数据未更新」（数据滞后所致），与引擎行为无关，
  统计均值时单列，不混入。
- 成本/命中/奖金/PnL 直接累加台账字段，不重算，避免与结算层口径分叉。

用法：
    python pool_effect_review.py --from 2026-12-01 --to 2026-12-30 --compare-o1
    python pool_effect_review.py                     # 最近 30 条挂出记录

⚠️ 性质：号码均为随机采样，等同机选、无预测力。注数变化不改变期望值（ROI 恒 52%）。
"""
from __future__ import annotations

import argparse
import datetime
import importlib.machinery
import importlib.util
import io
import json
import os
import statistics as st
import sys

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)
LEDGER = os.path.join(BASE_DIR, "data", "profit_loss.json")
HISTORY = os.path.join(BASE_DIR, "data", "3d_history.json")
REPORT_DIR = os.path.join(BASE_DIR, "data", "reports")
O1_BACKUP = os.path.join(BASE_DIR, "data", "backup", "pendulum_v2.py.bak_20261130_o3")

SIZE_NOTES = 16
MAIN_MIN, MAIN_MAX = 8, 13
import trading_day as TD  # noqa: E402


def load_json(path):
    with io.open(path, encoding="utf-8") as f:
        return json.load(f)


def main_count(rec):
    notes = rec.get("recommendations") or []
    total = len(notes)
    push = str(rec.get("push_type") or "")
    if "大小形态" in push and total > SIZE_NOTES:
        return total - SIZE_NOTES, total
    return total, total


def is_silent(rec):
    return (not rec.get("recommendations")) and ("未更新" in str(rec.get("draw") or ""))


def collect(records, d_from, d_to):
    rows = [r for r in records
            if (r.get("date") or "") >= (d_from or "0000-00-00")
            and (r.get("date") or "") <= (d_to or "9999-99-99")]
    rows.sort(key=lambda r: r["date"])
    if not d_from and not d_to:
        rows = rows[-30:]
    return rows


def trading_days(d_from, d_to):
    d0 = datetime.date.fromisoformat(d_from)
    d1 = datetime.date.fromisoformat(d_to)
    out, cur = [], d0
    while cur <= d1:
        if TD.is_trading_day(cur):
            out.append(cur.isoformat())
        cur += datetime.timedelta(days=1)
    return out


def summarize(rows, d_from, d_to):
    mains, totals, valid_rows, silent_rows = [], [], [], []
    cost = hits = prize = pnl = 0
    for r in rows:
        m, t = main_count(r)
        if is_silent(r):
            silent_rows.append(r)
            continue
        valid_rows.append(r)
        mains.append(m)
        totals.append(t)
        cost += int(r.get("cost") or 0)
        hits += int(r.get("hits") or 0)
        prize += int(r.get("prize") or 0)
        pnl += int(r.get("daily_pnl") or 0)
    n = len(valid_rows) or 1
    have = {r["date"] for r in rows}
    expect = trading_days(d_from, d_to) if (d_from and d_to) else []
    missing = [d for d in expect if d not in have]
    return {
        "days": len(rows), "valid_days": len(valid_rows), "silent_days": len(silent_rows),
        "silent_dates": [r["date"] for r in silent_rows], "missing_dates": missing,
        "mains": mains, "totals": totals, "valid_rows": valid_rows,
        "mean": round(st.mean(mains), 1) if mains else 0,
        "median": st.median(mains) if mains else 0,
        "lo": min(mains) if mains else 0, "hi": max(mains) if mains else 0,
        "below8": sum(1 for x in mains if x < MAIN_MIN),
        "above13": sum(1 for x in mains if x > MAIN_MAX),
        "in_range": sum(1 for x in mains if MAIN_MIN <= x <= MAIN_MAX),
        "total_cost": cost, "total_hits": hits, "total_prize": prize, "total_pnl": pnl,
        "daily_cost": round(cost / n, 0), "daily_notes": round(sum(totals) / n, 1),
        "first": rows[0]["date"] if rows else "-", "last": rows[-1]["date"] if rows else "-",
    }


def o1_counterfactual(dates):
    """用备份的 O1 模块，对同窗口每个挂出日重算主线注数（历史截至该日前一天）。"""
    if not os.path.exists(O1_BACKUP):
        return None
    loader = importlib.machinery.SourceFileLoader("_o1_pv2", O1_BACKUP)
    spec = importlib.util.spec_from_loader("_o1_pv2", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)

    hist = load_json(HISTORY)
    if isinstance(hist, dict):
        hist = hist.get("records") or hist.get("list") or []
    asc = sorted(hist, key=lambda r: str(r.get("date") or r.get("qihao")))
    out = {}
    for d in dates:
        sub = [r for r in asc if str(r.get("date") or "") < d]
        if len(sub) < 4:
            out[d] = None
            continue
        try:
            res = mod.analyze_v2(sub, per_pos=mod.PER_POS, max_notes=20)
            out[d] = res["note_count"]
        except Exception:
            out[d] = None
    return out


def render_md(s, o1=None):
    L = ["# 钟摆v2 候选池 O3 效果回顾", ""]
    L.append(f"> 区间：{s['first']} ~ {s['last']}｜有号 {s['valid_days']} 天｜静默 0 注 {s['silent_days']} 天"
             f"｜缺记录 {len(s['missing_dates'])} 天｜生成：{datetime.datetime.now():%Y-%m-%d %H:%M}")
    L.append("")
    L.append("> ⚠️ 号码均为随机采样，等同机选、无预测力；注数变化不改变命中率口径（恒 = 注数/1000）与期望值。")
    L.append("")
    L.append("## 一、主线注数分布")
    L.append("")
    if o1:
        L.append("| 指标 | O3（本期实测） | O1（同窗口反事实重算） |")
        L.append("|---|---|---|")
        o1v = [v for v in o1.values() if v is not None]
        L.append(f"| 均值 | {s['mean']} | {round(st.mean(o1v),1) if o1v else '-'} |")
        L.append(f"| 中位 | {s['median']} | {st.median(o1v) if o1v else '-'} |")
        L.append(f"| 范围 | {s['lo']}~{s['hi']} | {min(o1v)}~{max(o1v)} |" if o1v else "| 范围 | - | - |")
        L.append(f"| <8 注天数 | {s['below8']}/{s['valid_days']} | {sum(1 for v in o1v if v<MAIN_MIN)}/{len(o1v)} |")
        L.append(f"| >13 注天数 | {s['above13']}/{s['valid_days']} | {sum(1 for v in o1v if v>MAIN_MAX)}/{len(o1v)} |")
        L.append(f"| 落在 8~13 区间 | {s['in_range']}/{s['valid_days']} | "
                 f"{sum(1 for v in o1v if MAIN_MIN<=v<=MAIN_MAX)}/{len(o1v)} |")
    else:
        L.append("| 指标 | 数值 |")
        L.append("|---|---|")
        L.append(f"| 均值 / 中位 | {s['mean']} / {s['median']} |")
        L.append(f"| 范围 | {s['lo']}~{s['hi']} |")
        L.append(f"| <8 注天数 | {s['below8']}/{s['valid_days']} |")
        L.append(f"| >13 注天数 | {s['above13']}/{s['valid_days']} |")
        L.append(f"| 落在 8~13 区间 | {s['in_range']}/{s['valid_days']} |")
    L.append("")
    if s["silent_dates"] or s["missing_dates"]:
        L.append("### 异常日")
        L.append("")
        if s["silent_dates"]:
            L.append(f"- 静默 0 注（数据未更新，非引擎行为）：{'、'.join(s['silent_dates'])}")
        if s["missing_dates"]:
            L.append(f"- 缺挂牌记录（应开奖日无记录）：{'、'.join(s['missing_dates'])}")
        L.append("")
    L.append("## 二、成本与结算")
    L.append("")
    L.append("| 项目 | 数值 |")
    L.append("|---|---|")
    L.append(f"| 总注数（含形态16注/期） | {sum(s['totals'])} |")
    L.append(f"| 总成本 | {s['total_cost']} 元 |")
    L.append(f"| 日均成本 | {s['daily_cost']:.0f} 元 |")
    L.append(f"| 命中注数 / 奖金 | {s['total_hits']} 注 / {s['total_prize']} 元 |")
    L.append(f"| 区间净盈亏 | {s['total_pnl']} 元 |")
    L.append("")
    L.append("## 三、逐期明细")
    L.append("")
    if o1:
        L.append("| 日期 | O3 主线 | O1 主线 | 差 | 总注数 | 成本 | 命中 | 日盈亏 |")
        L.append("|---|---|---|---|---|---|---|---|")
        for r in s["valid_rows"]:
            m, t = main_count(r)
            o = o1.get(r["date"])
            d = "-" if o is None else (m - o)
            L.append(f"| {r['date']} | {m} | {'-' if o is None else o} | {d} | {t} | "
                     f"{r.get('cost')} | {r.get('hits')} | {r.get('daily_pnl')} |")
    else:
        L.append("| 日期 | 主线注数 | 总注数 | 成本 | 命中 | 日盈亏 |")
        L.append("|---|---|---|---|---|---|")
        for r in s["valid_rows"]:
            m, t = main_count(r)
            L.append(f"| {r['date']} | {m} | {t} | {r.get('cost')} | {r.get('hits')} | {r.get('daily_pnl')} |")
    L.append("")
    L.append("## 四、结论口径")
    L.append("")
    L.append("- 8~13 达标率是「口径一致性」指标，**不是**胜率指标；命中率恒 = 注数/1000，ROI 恒 52%。")
    L.append("- O1 列为用备份模块对**同一批历史**重算的反事实值，两边数据条件一致，可直接比。")
    L.append("- 静默 0 注与缺记录日会单列，不计入均值，避免数据源问题被误读成引擎问题。")
    L.append("- 仅供学习研究，不构成投注建议。")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="钟摆v2 O3 效果回顾（只读）")
    ap.add_argument("--from", dest="d_from", default=None)
    ap.add_argument("--to", dest="d_to", default=None)
    ap.add_argument("--ledger", default=LEDGER)
    ap.add_argument("--out", default=None)
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--compare-o1", action="store_true", help="用备份模块重算同窗口 O1 反事实")
    args = ap.parse_args(argv)

    rows = collect(load_json(args.ledger).get("records") or [], args.d_from, args.d_to)
    if not rows:
        print(f"⚠️ 区间内无挂出记录（{args.d_from} ~ {args.d_to}）")
        return 1
    s = summarize(rows, args.d_from, args.d_to)

    o1 = None
    if args.compare_o1:
        dates = [r["date"] for r in s["valid_rows"]]
        o1 = o1_counterfactual(dates)

    md = render_md(s, o1)

    print("=" * 64)
    print(f"钟摆v2 O3 效果回顾  {s['first']} ~ {s['last']}｜有号 {s['valid_days']} 天")
    print("=" * 64)
    print(f"O3 主线：均值 {s['mean']} 中位 {s['median']} 范围 {s['lo']}~{s['hi']}")
    print(f"  8~13 命中 {s['in_range']}/{s['valid_days']}  <8 {s['below8']}  >13 {s['above13']}")
    if o1:
        o1v = [v for v in o1.values() if v is not None]
        if o1v:
            print(f"O1 反事实：均值 {round(st.mean(o1v),1)} 中位 {st.median(o1v)} 范围 {min(o1v)}~{max(o1v)}")
            print(f"  <8 {sum(1 for v in o1v if v<MAIN_MIN)}/{len(o1v)}  "
                  f">13 {sum(1 for v in o1v if v>MAIN_MAX)}/{len(o1v)}")
    print(f"成本：总 {s['total_cost']} 元 / 日均 {s['daily_cost']:.0f} 元")
    print(f"结算：{s['total_hits']} 命中 / 奖金 {s['total_prize']} 元 / 区间净盈亏 {s['total_pnl']} 元")
    if s["silent_dates"]:
        print(f"⚠️ 静默 0 注（数据未更新）：{'、'.join(s['silent_dates'])}")
    if s["missing_dates"]:
        print(f"⚠️ 缺挂牌记录：{'、'.join(s['missing_dates'])}")
    print(f"注数序列：{s['mains']}")
    print("⚠️ 随机采样·无预测力；注数变化不改变期望值（ROI 恒 52%）。")
    print("=" * 64)

    if not args.no_write:
        os.makedirs(REPORT_DIR, exist_ok=True)
        out = args.out or os.path.join(REPORT_DIR, f"pool_effect_{s['last']}.md")
        io.open(out, "w", encoding="utf-8", newline="\n").write(md)
        print(f"📄 报告：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
