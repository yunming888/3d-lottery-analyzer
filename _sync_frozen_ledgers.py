# -*- coding: utf-8 -*-
"""一次性同步：用已核实开奖号结算三品种台账中残留的 pending 挂出记录，重算汇总。

口径：只结算、不重新选号（不新增 pending、不改动 3D）。复用各品种官方结算模块
的 _settle / _calc_summary / save_state，奖级判定与既有台账完全一致。
"""
from dlt.settle import load_state, save_state, _settle, _calc_summary
from ssq.settle import load_state as s_load, save_state as s_save, _settle as s_settle, _calc_summary as s_calc
from qlc.settle import load_state as q_load, save_state as q_save, _settle as q_settle, _calc_summary as q_calc

# 已核实开奖（官方/多源）：大乐透 26136 / 双色球 26137 / 七乐彩 2026138
DRAWS = {
    "dlt": {"issue": "26136", "date": "2026-11-28", "reds": [1, 12, 24, 28, 32], "blues": [1, 8]},
    "ssq": {"issue": "26137", "date": "2026-11-29", "reds": [2, 7, 9, 12, 18, 29], "blues": [12]},
    "qlc": {"issue": "2026138", "date": "2026-11-30", "reds": [3, 5, 11, 12, 21, 23, 29], "blues": [13]},
}


def run(load_fn, save_fn, settle_fn, calc_fn, game):
    st = load_fn()
    before = dict(st["summary"])
    pend_before = [r for r in st["records"] if r.get("status") == "pending"]
    print("=== %s === pending_before=%d" % (game, len(pend_before)))
    for r in pend_before:
        print("   pending target=%s date=%s cost=%d notes=%d" % (
            r.get("target_issue"), r.get("date"), r.get("cost"), len(r.get("notes", []))))
    hist = [DRAWS[game]]
    settled = settle_fn(st, hist)
    calc_fn(st)
    save_fn(st)
    print("  settled_this_run=%d" % len(settled))
    for r in settled:
        print("   -> target %s | draw %s(%s) | 红%s 蓝%s | 命中%d注 最高奖级%d 浮动%s | 奖金%d 成本%d 日盈亏%+d" % (
            r["target_issue"], r["draw_issue"], r["draw_date"],
            " ".join("%02d" % d for d in r["draw_reds"]),
            " ".join("%02d" % d for d in r["draw_blues"]),
            r["win_notes"], r["best_tier"], r["float_win"], r["prize"], r["cost"], r["daily_pnl"]))
    print("  summary before:", before)
    print("  summary after :", st["summary"])
    pend_after = [r for r in st["records"] if r.get("status") == "pending"]
    print("  pending_after=%d" % len(pend_after))


run(load_state, save_state, _settle, _calc_summary, "dlt")
run(s_load, s_save, s_settle, s_calc, "ssq")
run(q_load, q_save, q_settle, q_calc, "qlc")
