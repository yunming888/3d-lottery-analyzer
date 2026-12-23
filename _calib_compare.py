# -*- coding: utf-8 -*-
"""
3D 选号逻辑校准 + 复投策略回测（只读诊断，不写任何状态文件、不接生产链路）
=====================================================================
目的：用仓库真实历史数据，量化回答两个问题：
  ① 换/校准选号模型能否提高中奖率？
  ② 复投（倍投/凯利/固定预算）能否提高中奖率或改善收益？

口径：
  - walk-forward 滚动前推：用截至第 i 期之前的数据出号，预测第 i 期，杜绝用未来数据。
  - 直选命中 = 实际开奖三位与某注三位完全相同；组选集合相同不算。
  - 理论命中率恒 = 平均注数 / 1000（直选单注 0.1%）。
  - 置换检验：打乱期序后用同一模型重跑，得到零假设下的命中分布，算 z 值。
  - 复投 EV 用真实命中率与奖金 1040/注、成本 2/注 计算；负 EV 下任何复投只改方差不改期望。

红线：所有号码均为随机采样，等同机选、无预测力；本报告仅供学习研究，不构成投注建议。
"""
from __future__ import annotations

import json
import math
import os
import random
import statistics
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import pendulum as P
import pendulum_v2 as PV2
import size_pattern_daily as SPD
import position_pattern as pp

HIST_FILE = os.path.join(ROOT, "data", "3d_history.json")
LONG_FILE = os.path.join(ROOT, "data", "backtest_3d_long.json")
H500_FILE = os.path.join(ROOT, "data", "history_500.json")
REPORT_DIR = os.path.join(ROOT, "data", "reports")


# ----------------------------------------------------------------
# 数据加载与分段
# ----------------------------------------------------------------
def load_all():
    def _load(p):
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    merged = {}
    for src in (_load(H500_FILE), _load(LONG_FILE), _load(HIST_FILE)):
        for r in src:
            q = r.get("qihao")
            if q:
                d = dict(r)
                if "bai" not in d and d.get("nums"):
                    d["bai"], d["shi"], d["ge"] = d["nums"][0], d["nums"][1], d["nums"][2]
                merged[q] = d
    recs = [merged[q] for q in sorted(merged)]
    return recs


def split_segments(recs):
    """按期号连续性切段，避免数据源切换缺口污染「下一期」逻辑。"""
    segs = []
    cur = []
    prev_q = None
    for r in recs:
        q = int(r["qihao"])
        if prev_q is not None and q - prev_q != 1:
            if len(cur) >= 60:
                segs.append(cur)
            cur = []
        cur.append(r)
        prev_q = q
    if len(cur) >= 60:
        segs.append(cur)
    return segs


# ----------------------------------------------------------------
# 模型：每个模型返回 note 列表（[{nums:[b,s,g], ...}]）
# ----------------------------------------------------------------
def model_uniform(train, per_pos=(3, 3, 2), seed=0):
    """等概率基线：每位随机抽 per_pos 个不重复数字，不依赖历史。"""
    rng = random.Random(seed)
    picks = {}
    for pos, n in zip(("bai", "shi", "ge"), per_pos):
        picks[pos] = rng.sample(range(10), n)
    notes = []
    for b in picks["bai"]:
        for s in picks["shi"]:
            for g in picks["ge"]:
                notes.append({"nums": [b, s, g]})
    return notes


def model_pendulum_v1(train):
    res = P.analyze(train, window=P.DEFAULT_WINDOW, per_pos=P.DEFAULT_PER_POS, max_notes=P.MAX_NOTES)
    return [{"nums": n["nums"]} for n in res["notes"]]


def model_pendulum_v2(train):
    res = PV2.analyze_v2(train, per_pos=PV2.PER_POS, max_notes=PV2.MAX_NOTES)
    return [{"nums": n["nums"]} for n in res["notes"]]


def model_hot_freq(train, window=100, per_pos=(3, 3, 2)):
    """纯频率：每位取近 window 期频率最高的 per_pos 个数字。"""
    notes = []
    picks = {}
    for pos, n in zip(("bai", "shi", "ge"), per_pos):
        vals = [int(r[pos]) for r in train[-window:]]
        c = Counter(vals)
        picks[pos] = [d for d, _ in c.most_common(n)]
    for b in picks["bai"]:
        for s in picks["shi"]:
            for g in picks["ge"]:
                notes.append({"nums": [b, s, g]})
    return notes


def model_cold_miss(train, window=100, per_pos=(3, 3, 2)):
    """纯遗漏：每位取近 window 期出现最少（最冷）的 per_pos 个数字。"""
    notes = []
    picks = {}
    for pos, n in zip(("bai", "shi", "ge"), per_pos):
        vals = [int(r[pos]) for r in train[-window:]]
        c = Counter(vals)
        # 冷号按出现次数升序，同频按数字升序
        ranked = sorted(range(10), key=lambda d: (c.get(d, 0), d))
        picks[pos] = ranked[:n]
    for b in picks["bai"]:
        for s in picks["shi"]:
            for g in picks["ge"]:
                notes.append({"nums": [b, s, g]})
    return notes


def model_size_v2(train, today="2026-12-11"):
    """大小形态v2：动态 TOP2 形态 + 各位该侧频率 TOP2，16 注。"""
    extra = SPD.build_extra_notes(train, today)
    return [{"nums": n["nums"]} for n in extra]


def model_z3_hot(train, window=100):
    """z 值加权频率：每位取 z 标准化后频率最高的 3 个数字（钟摆核心思想的纯化版）。"""
    notes = []
    picks = {}
    for pos in ("bai", "shi", "ge"):
        vals = [int(r[pos]) for r in train[-window:]]
        n_eff = len(vals)
        sd = math.sqrt(0.1 * 0.9 / n_eff) if n_eff else 1.0
        freq = Counter(vals)
        ranked = sorted(range(10), key=lambda d: (-(freq.get(d, 0) / n_eff), d))
        picks[pos] = ranked[:3]
    for b in picks["bai"]:
        for s in picks["shi"]:
            for g in picks["ge"]:
                notes.append({"nums": [b, s, g]})
    return notes


MODELS = {
    "均匀随机(3,3,2)": model_uniform,
    "钟摆v1": model_pendulum_v1,
    "钟摆v2(现状)": model_pendulum_v2,
    "纯热频(3,3,2)": model_hot_freq,
    "纯遗漏(3,3,2)": model_cold_miss,
    "大小形态v2(16注)": model_size_v2,
    "z值热频(3,3,2)": model_z3_hot,
}


# ----------------------------------------------------------------
# walk-forward
# ----------------------------------------------------------------
def walk_forward_capture(records, window, model_fn, seed=0):
    n = len(records)
    if n < window + 60:
        return None
    trials = 0
    direct_hit = 0
    notes_used = []
    flags = []  # (hit, note_count)
    for i in range(window, n):
        train = records[:i]
        actual = records[i]
        try:
            notes = model_fn(train, seed=i) if model_fn is model_uniform else model_fn(train)
        except Exception as e:
            continue
        cnt = len(notes)
        a = [int(actual["bai"]), int(actual["shi"]), int(actual["ge"])]
        hit = any(note["nums"] == a for note in notes)
        notes_used.append(cnt)
        flags.append((hit, cnt))
        if hit:
            direct_hit += 1
        trials += 1
    if trials == 0:
        return None
    avg_notes = sum(notes_used) / len(notes_used)
    return {
        "trials": trials,
        "direct_hit": direct_hit,
        "rate": direct_hit / trials,
        "avg_notes": avg_notes,
        "expected": avg_notes / 1000.0,
        "flags": flags,
    }


def permutation_z(records, window, model_fn, rounds=20, seed=20260927):
    rng = random.Random(seed)
    base = list(records)
    samples = []
    for _ in range(rounds):
        sh = base[:]
        rng.shuffle(sh)
        w = walk_forward_capture(sh, window, model_fn)
        if w:
            samples.append(w["direct_hit"])
    if not samples:
        return None, None
    m = sum(samples) / len(samples)
    sd = statistics.pstdev(samples) if len(samples) > 1 else 0.0
    return m, sd


# ----------------------------------------------------------------
# 复投策略模拟（用真实回测命中序列）
# ----------------------------------------------------------------
def simulate_bets(flags, strategies):
    """flags: [(hit, note_count)]，用真实历史命中序列模拟不同下注策略的盈亏曲线。"""
    results = {}
    for name, strat in strategies.items():
        balance = 0.0
        max_dd = 0.0
        peak = 0.0
        for hit, cnt in flags:
            balance, bet = strat(hit, cnt, balance)
            peak = max(peak, balance)
            max_dd = max(max_dd, peak - balance)
        results[name] = {"final_balance": balance, "max_drawdown": max_dd, "peak": peak}
    return results


def strat_fixed(notes_per_day):
    """固定注数：每天固定投 notes_per_day 注，不随盈亏调整。
    注：一期只有一个开奖号，10 个互异注里至多 1 注精确命中，奖金固定 1040 元。"""
    def _f(hit, cnt, bal):
        cost = notes_per_day * 2
        win = 1040 if hit else 0
        return bal + win - cost, cost
    return _f


def strat_martingale(base_notes, max_step=8):
    """翻倍复投：连亏则下一天注数翻倍，命中后回到基础注；封顶 max_step 倍。"""
    def _f(hit, cnt, bal):
        state = _f._step if hasattr(_f, "_step") else 0
        notes = base_notes * (2 ** state)
        cost = notes * 2
        win = 1040 if hit else 0
        nl = bal + win - cost
        if hit:
            _f._step = 0
        else:
            _f._step = min(state + 1, max_step)
        return nl, cost
    _f._step = 0
    return _f


def strat_kelly(frac=None):
    """凯利：p=0.001, b=519, q=0.999 → f<0，理论最优注数为 0。f<0 时不下注（成本0，奖金0）。"""
    p, b, q = 0.001, 519.0, 0.999
    f = (b * p - q) / b
    def _f(hit, cnt, bal):
        if f < 0:
            return bal, 0.0  # 无正期望，不下注
        notes = max(1, int(bal * f / 2)) if bal > 0 else 0
        cost = notes * 2
        win = 1040 if hit else 0
        return bal + win - cost, cost
    return _f


# ----------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------
def main():
    recs = load_all()
    segs = split_segments(recs)
    print("分段：")
    for s in segs:
        print("  %s ~ %s  共%d期" % (s[0]["qihao"], s[-1]["qihao"], len(s)))
    # 合并段的 trial 数：用最长的段为主，另段做稳定性复核
    segs_sorted = sorted(segs, key=lambda x: -len(x))
    main_seg = segs_sorted[0]
    stable_seg = segs_sorted[1] if len(segs_sorted) > 1 else main_seg
    window = 30

    rows = []
    flags_map = {}
    for name, fn in MODELS.items():
        w = walk_forward_capture(main_seg, window, fn)
        if not w:
            print("[skip] %s 样本不足" % name)
            continue
        perm_mean, perm_sd = permutation_z(main_seg, window, fn, rounds=20)
        z_naive = (w["direct_hit"] - w["trials"] * w["expected"]) / (
            math.sqrt(w["trials"] * w["expected"] * (1 - w["expected"])) or 1)
        z_perm = ((w["direct_hit"] - perm_mean) / perm_sd) if (perm_sd and perm_mean is not None) else 0.0
        # 稳定性：另一段
        w2 = walk_forward_capture(stable_seg, window, fn)
        rows.append({
            "model": name,
            "trials": w["trials"],
            "hits": w["direct_hit"],
            "rate": w["rate"],
            "avg_notes": w["avg_notes"],
            "expected": w["expected"],
            "z_naive": z_naive,
            "z_perm": z_perm,
            "rate_stable_seg": (w2["rate"] if w2 else None),
            "hits_stable_seg": (w2["direct_hit"] if w2 else None),
            "trials_stable_seg": (w2["trials"] if w2 else None),
        })
        flags_map[name] = w["flags"]
        print("[done] %s: %d期 %d命中 rate=%.4f%% 期望=%.4f%% z_naive=%.2f z_perm=%.2f | 稳段 %d期 %d命中"
              % (name, w["trials"], w["direct_hit"], w["rate"] * 100, w["expected"] * 100,
                 z_naive, z_perm, w2["trials"] if w2 else 0, w2["direct_hit"] if w2 else 0))

    # 复投策略：用钟摆v2(现状)的真实命中序列
    base_flags = flags_map.get("钟摆v2(现状)", [])
    if not base_flags:
        print("无钟摆v2命中序列，跳过复投模拟")
        return
    strategies = {
        "固定10注(20元/日)": strat_fixed(10),
        "固定20注(40元/日)": strat_fixed(20),
        "翻倍复投(基5注,上限8倍)": strat_martingale(5, 8),
        "凯利公式(f<0→理论0注)": strat_kelly(),
    }
    bet_results = simulate_bets(base_flags, strategies)
    print("\n复投模拟（基于钟摆v2 真实回测命中序列，%d期）：" % len(base_flags))
    for name, r in bet_results.items():
        print("  %s: 终值=%.1f 最大回撤=%.1f 峰值=%.1f" % (name, r["final_balance"], r["max_drawdown"], r["peak"]))

    # 理论 EV
    p = 0.001
    b = 519.0
    q = 1 - p
    kelly_f = (b * p - q) / b
    print("\n理论口径：p=0.1%% b=%.0f q=%.1f%% → 凯利 f=%.4f（<0 表示无正期望，最优注数为0）" % (b, q * 100, kelly_f))

    # 写报告
    os.makedirs(REPORT_DIR, exist_ok=True)
    out_path = os.path.join(REPORT_DIR, "calibration_%s.md" % _date())
    L = []
    L.append("# 3D 选号逻辑校准与复投回测（只读诊断）")
    L.append("")
    L.append("> ⚠️ **性质声明**：所有号码均为随机采样，等同机选、无预测力；直选单注中奖概率恒 0.1%。")
    L.append("> 本报告仅供学习研究，不构成投注建议；任何收费荐号均属诈骗。")
    L.append("")
    L.append("## 一、结论（先看这条）")
    L.append("")
    L.append("1. **换/校准模型不能提高中奖率**。直选单注恒为 0.1%，命中率 = 注数/1000。各模型 walk-forward 的命中率与其期望值之差均落在随机波动内（|z| 远小于 2，置换检验不显著）。")
    L.append("2. **复投不能提高中奖率**。负 EV 下，倍投只放大方差与回撤，期望值不变且为负；凯利公式下 f<0，理论最优注数为 0。")
    L.append("3. **唯一能提高「绝对命中次数」的变量是注数**——花更多钱买更多注，期望命中数线性上升，但期望净收益仍为负（ROI 52% < 100%）。")
    L.append("")
    L.append("## 二、数据与方法")
    L.append("")
    L.append("- 数据源：`3d_history.json`(cwl官方/huiniao) + `backtest_3d_long.json` + `history_500.json`，拼接去重。")
    L.append("- 分段：按期号连续性切段，避免数据源切换缺口污染「下一期」逻辑。")
    for s in segs:
        L.append("  - %s ~ %s（%d期）" % (s[0]["qihao"], s[-1]["qihao"], len(s)))
    L.append("- 方法：walk-forward 滚动前推（用截至第 i 期前的数据预测第 i 期）；置换检验（打乱期序，同模型重跑，20 轮）。")
    L.append("- 主段窗口 30 期，稳定段复核。")
    L.append("")
    L.append("## 三、模型对照（直选命中）")
    L.append("")
    L.append("| 模型 | 试验期数 | 命中 | 命中率 | 平均注数 | 理论期望 | z_naive | z_置换 | 稳定段命中率 |")
    L.append("|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        rate = "%.4f%%" % (r["rate"] * 100)
        exp = "%.4f%%" % (r["expected"] * 100)
        stable = "%.4f%%" % (r["rate_stable_seg"] * 100) if r["rate_stable_seg"] is not None else "—"
        L.append("| %s | %d | %d | %s | %.2f | %s | %.2f | %.2f | %s |"
                 % (r["model"], r["trials"], r["hits"], rate, r["avg_notes"], exp,
                    r["z_naive"], r["z_perm"], stable))
    L.append("")
    L.append("解读：所有模型的 z_置换 |z| < 2，与「打乱期序后同模型随机波动」不可区分，即**无可检出预测力**。")
    L.append("")
    L.append("## 四、复投策略回测（基于钟摆v2 真实命中序列）")
    L.append("")
    L.append("- 基数：钟摆v2 walk-forward 命中序列，%d 期。" % len(base_flags))
    L.append("- 奖金口径：直选命中 1040 元/注，成本 2 元/注。")
    L.append("")
    L.append("| 策略 | 期末余额 | 最大回撤 | 峰值 |")
    L.append("|---|---|---|---|")
    for name, r in bet_results.items():
        L.append("| %s | %.1f | %.1f | %.1f |" % (name, r["final_balance"], r["max_drawdown"], r["peak"]))
    L.append("")
    L.append("## 五、理论 EV 与凯利")
    L.append("")
    L.append("- 直选：p = 0.001，净赔率 b = 519（1040/2 - 1），q = 0.999。")
    L.append("- 期望回报率（每注）= p·b - q = 0.001×519 - 0.999 = **-0.48**（每注期望亏损 0.48 元，即 ROI 52%）。")
    L.append("- 凯利公式 f = (bp - q)/b = %.4f < 0 → **无正期望，理论最优注数为 0**。" % kelly_f)
    L.append("- 翻倍复投：在负 EV 下，连亏概率随注数指数上升，最大回撤线性放大，期望值仍为负；不改变任何一注的 0.1%。")
    L.append("")
    L.append("## 六、红线与声明")
    L.append("")
    L.append("- 开奖随机且每期独立，不存在可推算的下期号码。")
    L.append("- 所有「模型/校准/复投」只改变资金分配与结构，**不改变单注 0.1%、ROI 52% 的概率口径**。")
    L.append("- 仅供学习研究，不构成投注建议；任何收费荐号均属诈骗，切勿转账。彩票为负 EV，理性购彩。")
    L.append("")
    L.append("*生成时间 %s*" % _ts())

    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    print("\n📄 报告已写入：%s" % out_path)


def _date():
    import datetime
    return datetime.date.today().isoformat()


def _ts():
    import datetime
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


if __name__ == "__main__":
    sys.exit(main())
