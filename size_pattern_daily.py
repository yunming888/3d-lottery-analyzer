# -*- coding: utf-8 -*-
"""
福彩3D「大小形态两组」出号模块（2026-11-05 起并入主台账；2026-12-11 起升级 v2）
=================================================================================
云明 2026-11-04 指令链：
  ①「明天开始，3d就按昨天的来，加两组按大小形态的号码，并每天复盘」
  ②「并入 3D 主台账一起算」→ **本模块不再维护独立台账、不再单独结算**。
云明 2026-12-10 指令：「改一下大小形态选号方式」→ 选定 A 方案：
  两组形态由固定「大大小/大小小」改为**近100期八形态频率 TOP2 动态选取**，
  组内各位仍取该侧近100期频率 TOP2；注数/成本/结算口径零改动。

设计原则（重要，勿回退）：
  1) 本模块只负责**生成两组号码**，由 `daily_review.py` 把 16 注追加进
     `generate_recommendations()` 返回的 recs，写进 `profit_loss.json` **同一条记录**。
     结算由 `settle_pending()` 遍历整条 recommendations 完成，累计盈亏由
     `calc_summary()` 自动合并 —— 不搞跨模块写回、不产生第二份台账。
  2) 注数固定：A/B 两组各 8 注（2×2×2），合计 16 注/32 元/天，并入 3D 主台账。
  3) **形态规则按日期分级（历史不回改）**：
     - v1（2026-11-05 ~ 2026-12-10）：A「大大小」、B「大小小」固定形态。
     - v2（2026-12-11 起）：取近 100 期八种大小形态频率 TOP2，排名第一为 A、
       第二为 B；同频按 `position_pattern.PATTERNS` 顺序打破平局。
     组内数字规则两版一致：按该侧近 100 期频率 TOP2，笛卡尔积成 8 注。
  4) 结算口径（由主台账执行）：**直选精确命中** 1040 元/注；
     组选集合相同不算中奖（组六玩法已于 2026-09-28 移除）。
  5) `EFFECTIVE_FROM = 2026-11-05` 是「并入主台账」生效日，昨日段拆分依赖它，勿改；
     `V2_EFFECTIVE_FROM = 2026-12-11` 才是形态动态化的生效日。
     历史记录不改写，回测/统计切勿把前后两段混用。

⚠️ 出号性质红线（勿删、勿回退）：
  所有号码一律称「随机采样」，等同投注站机选、无预测力；
  开奖随机且每期独立，不存在可推算的下期号码；声称能预测或收费荐号者均属诈骗；
  仅供学习研究，不构成投注建议。禁止出现「推荐/预测/荐号」字样。
  形态只决定钱花在哪一块，命中率恒 = 注数/1000，直选单注 0.1%、ROI 52%。

用法（只读，不写任何状态文件）：
  python size_pattern_daily.py --dry-run --date 2026-11-05   # 打印两组号码
  python size_pattern_daily.py --selftest                     # 校验注数/形态/生效日
"""
import os
import sys
import argparse
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import position_pattern as pp
from trading_day import is_trading_day

DATA_DIR = os.path.join(ROOT, "data")
HIST = os.path.join(DATA_DIR, "3d_history.json")

ENGINE_VERSION = "大小形态v2"          # 当前版本（v2 生效日起用于展示）
LEGACY_ENGINE_VERSION = "大小形态v1"    # 历史版本（仅 11-05 ~ 12-10 回看用）
EFFECTIVE_FROM = "2026-11-05"          # 并入主台账生效日（昨日段拆分依赖，勿改）
V2_EFFECTIVE_FROM = "2026-12-11"       # 形态动态化生效日（云明 2026-12-10 选定 A 方案）
AVOID_LAST_EFFECTIVE_FROM = "2026-12-15"  # 回避上期开奖号生效日（云明 2026-12-15 指令，仅剔除三位完全相同+等数补位）
LEGACY_GROUP_PATTERNS = (("A", "大大小"), ("B", "大小小"))  # v1 固定形态，历史口径
GROUP_KEYS = ("A", "B")
PER_POS = (2, 2, 2)                    # 各位候选数 → 2×2×2 = 8 注/组
NOTES_PER_GROUP = 8
TOTAL_NOTES = 16
COST_PER_NOTE = 2
WINDOW_FREQ = 100                      # 各位数字频率窗口
PATTERN_WINDOW = 100                   # 八形态频率窗口（v2 选形态用）

DISCLAIMER = (
    "⚠️ 本节号码均为程序按历史分布随机采样生成，等同投注站机选、无预测力；"
    "开奖随机且每期独立，不存在可推算的下期号码；任何声称能预测或收费荐号者均属诈骗。"
    "仅供学习研究，不构成投注建议。"
)


def is_active(today=None):
    today = today or datetime.now().strftime("%Y-%m-%d")
    return today >= EFFECTIVE_FROM


def engine_version_for(today=None):
    """按日期返回引擎版本：11-05~12-10 为 v1，12-11 起为 v2。"""
    today = today or datetime.now().strftime("%Y-%m-%d")
    return ENGINE_VERSION if today >= V2_EFFECTIVE_FROM else LEGACY_ENGINE_VERSION


def top_patterns(history, window=PATTERN_WINDOW, k=2):
    """近 window 期八种大小形态频率 TOP k；同频按 PATTERNS 顺序打破平局。"""
    from collections import Counter
    recs = _normalize(history)[-window:]
    if len(recs) < 30:
        return tuple(p for _k, p in LEGACY_GROUP_PATTERNS)
    c = Counter(pp.pattern_of(r) for r in recs)
    order = {p: i for i, p in enumerate(pp.PATTERNS)}
    ranked = sorted(c, key=lambda p: (-c[p], order.get(p, 99)))
    return tuple(ranked[:k])


def group_patterns(history, today=None):
    """按日期返回 ((A, 形态), (B, 形态))；v2 动态 TOP2，v1 固定形态。"""
    today = today or datetime.now().strftime("%Y-%m-%d")
    if today >= V2_EFFECTIVE_FROM:
        pats = top_patterns(history)
    else:
        pats = tuple(p for _k, p in LEGACY_GROUP_PATTERNS)
    return tuple(zip(GROUP_KEYS, pats))


def _normalize(history):
    """统一为升序、且必含 bai/shi/ge（position_pattern.build_notes 依赖）。"""
    out = []
    for r in history or []:
        d = dict(r)
        if "bai" not in d and d.get("nums"):
            d["bai"], d["shi"], d["ge"] = d["nums"][0], d["nums"][1], d["nums"][2]
        out.append(d)
    out.sort(key=lambda x: x["qihao"])
    return out


def _avoid_exact(notes, recs, pat, last_nums):
    """剔除与最新开奖号三位完全相同的注，用同形态、频率次优的数字等数补位。
    逐位替换（百→十→个），候选取该侧近100期频率 TOP5，保持形态不变；
    要求补位注不等于上期号、不在原 notes 中，且形态仍 == pat。注数恒定。"""
    w = recs[-WINDOW_FREQ:]
    from collections import Counter
    existing = {tuple(n) for n in notes}
    result = [list(n) for n in notes]
    for idx, note in enumerate(result):
        if list(note) != list(last_nums):
            continue
        # 撞车注：逐位尝试用同侧次优数字替换（百→十→个），保持形态不变
        for i in range(3):                       # i = 位索引 0百/1十/2个
            side_i = pp.side(last_nums[i])
            pos_i = pp.POS[i]
            c = Counter(r[pos_i] for r in w)
            cand = [d for d in range(10) if pp.side(d) == side_i]
            cand.sort(key=lambda d: (-c.get(d, 0), d))   # 该侧频率降序
            for d in cand:
                trial = list(note)
                trial[i] = d
                if tuple(trial) == tuple(last_nums) or tuple(trial) in existing:
                    continue
                if pp.pattern_of({"bai": trial[0], "shi": trial[1], "ge": trial[2]}) != pat:
                    continue
                result[idx] = trial
                existing.add(tuple(trial))
                break
            else:
                continue                          # 该位无可用，换下一位试
            break
        # 极端兜底：三位都无可用次优时保留原注（理论不可达，5个数字必有次优）
    return result


def gen_groups(history, today=None):
    """返回 {"A": {"pattern","notes"}, "B": {...}}；未生效/休市/数据不足返回 {}。"""
    today = today or datetime.now().strftime("%Y-%m-%d")
    if not is_active(today):
        return {}
    try:
        if not is_trading_day(datetime.strptime(today, "%Y-%m-%d").date()):
            return {}
    except ValueError:
        return {}
    recs = _normalize(history)
    if len(recs) < 30:
        return {}
    # 云明 2026-12-15 指令：回避最新开奖号（仅三位完全相同），等数补位、注数/形态不变；
    # 生效日分级，历史日期不回改，回测口径不受影响。
    last_nums = [recs[-1][p] for p in ("bai", "shi", "ge")]
    avoid = today >= AVOID_LAST_EFFECTIVE_FROM
    out = {}
    for key, pat in group_patterns(recs, today):
        nt = pp.build_notes(None, PER_POS, recs, WINDOW_FREQ, pat)
        notes = [list(n) for n in nt["notes"]]
        if len(notes) != NOTES_PER_GROUP:
            raise RuntimeError("组 %s(%s) 注数异常：%d（应为 8）" % (key, pat, len(notes)))
        if avoid and any(list(n) == last_nums for n in notes):
            notes = _avoid_exact(notes, recs, pat, last_nums)
        out[key] = {"pattern": pat, "notes": notes}
    return out


def build_extra_notes(history, today=None):
    """供 daily_review.main() 追加到 recs 的 16 个 note dict；未生效返回 []。"""
    groups = gen_groups(history, today)
    if not groups:
        return []
    out = []
    eng = engine_version_for(today)
    for key, g in groups.items():
        pat = g["pattern"]
        for n in g["notes"]:
            out.append({
                "nums": list(n),
                "sum_val": sum(n),
                "span": max(n) - min(n),
                "pattern": pat,
                "engine": eng,
                "logic": "%s %s组/%s（随机采样·等同机选·无预测力）" % (eng, key, pat),
            })
    if len(out) != TOTAL_NOTES:
        raise RuntimeError("大小形态两组总注数异常：%d（应为 16）" % len(out))
    return out


def groups_payload(extra_notes):
    """把追加的 16 注还原成展示用两组结构（供 unified_review 微信摘要/报告）。

    v2 起每组形态可能不同，故从 note 的 `pattern` 字段还原；
    老数据无该字段时回退 v1 固定形态，保证历史展示不炸。
    """
    if not extra_notes or len(extra_notes) != TOTAL_NOTES:
        return {}
    legacy = dict(LEGACY_GROUP_PATTERNS)
    out = {}
    for i, key in enumerate(GROUP_KEYS):
        chunk = extra_notes[i * NOTES_PER_GROUP:(i + 1) * NOTES_PER_GROUP]
        out[key] = {
            "pattern": chunk[0].get("pattern", legacy[key]) if isinstance(chunk[0], dict) else legacy[key],
            "notes": [n["nums"] for n in chunk],
        }
    return out


def _selftest():
    recs = pp.load(HIST)

    # v1 历史口径（11-05 ~ 12-10）：固定形态，历史不回改
    g1 = gen_groups(recs, EFFECTIVE_FROM)
    assert set(g1) == {"A", "B"}, "生效日应产出两组"
    for key, pat in LEGACY_GROUP_PATTERNS:
        assert g1[key]["pattern"] == pat, "%s组v1形态错" % key
        assert len(g1[key]["notes"]) == 8, "%s组注数错" % key
        assert all(pp.pattern_of({"bai": n[0], "shi": n[1], "ge": n[2]}) == pat
                   for n in g1[key]["notes"]), "%s组形态错" % key
    notes1 = build_extra_notes(recs, EFFECTIVE_FROM)
    assert len(notes1) == 16, "v1追加注数应为 16"
    assert all(n.get("engine") == LEGACY_ENGINE_VERSION for n in notes1), "v1版本标签错"
    print("  ✅ v1(11-05)：A大大小/B大小小，各8注，版本标签正确")

    # v2 动态口径（12-11 起）：近100期八形态频率 TOP2
    g2 = gen_groups(recs, V2_EFFECTIVE_FROM)
    assert set(g2) == {"A", "B"}, "v2应产出两组"
    pats = top_patterns(recs)
    assert len(set(pats)) == 2, "TOP2 形态应互异"
    assert tuple(g2[k]["pattern"] for k in GROUP_KEYS) == pats, "v2形态未取TOP2"
    for key in GROUP_KEYS:
        pat = g2[key]["pattern"]
        assert len(g2[key]["notes"]) == 8, "%s组注数错" % key
        assert all(pp.pattern_of({"bai": n[0], "shi": n[1], "ge": n[2]}) == pat
                   for n in g2[key]["notes"]), "%s组v2形态错" % key
    notes2 = build_extra_notes(recs, V2_EFFECTIVE_FROM)
    assert len(notes2) == 16, "v2追加注数应为 16"
    assert all(n.get("engine") == ENGINE_VERSION for n in notes2), "v2版本标签错"
    assert all(set(n) >= {"nums", "sum_val", "span", "logic", "pattern", "engine"}
               for n in notes2), "v2字段缺失"
    assert all(n["sum_val"] == sum(n["nums"]) and n["span"] == max(n["nums"]) - min(n["nums"])
               for n in notes2), "和值/跨度计算错"
    print("  ✅ v2(12-11)：动态TOP2=%s/%s，各8注，形态/字段/版本标签全对" % pats)

    pl = groups_payload(notes2)
    assert pl["A"]["notes"] == g2["A"]["notes"] and pl["B"]["notes"] == g2["B"]["notes"]
    assert pl["A"]["pattern"] == g2["A"]["pattern"] and pl["B"]["pattern"] == g2["B"]["pattern"]
    print("  ✅ 展示结构还原一致（A前8/B后8，形态来自 note）")

    assert gen_groups(recs, "2026-11-04") == {}, "生效前不应出号"
    assert build_extra_notes(recs, "2026-11-04") == [], "生效前不应追加"
    print("  ✅ 生效前(11-04)：返回空，不提前加注")

    # 回避上期号（云明 2026-12-15）：仅完全相同剔除+等数补位，形态/注数不变；历史日不回改
    _demo = [[8, 8, 1], [8, 8, 3], [8, 5, 1], [8, 5, 3],
             [9, 8, 1], [9, 8, 3], [9, 5, 1], [9, 5, 3]]
    _fixed = _avoid_exact(_demo, recs, "大大小", [9, 5, 3])
    assert len(_fixed) == 8 and [9, 5, 3] not in _fixed, "上期号未剔除/注数错"
    assert [9, 5, 1] in _fixed, "仅完全相同：951(差1位)应保留"
    assert all(pp.pattern_of({"bai": n[0], "shi": n[1], "ge": n[2]}) == "大大小" for n in _fixed)
    assert len({tuple(n) for n in _fixed}) == 8, "补位注重复"
    _hist_group = gen_groups(recs, V2_EFFECTIVE_FROM)  # 12-11 历史日，回避未生效
    assert _hist_group == g2, "历史日不应回改（回避仅12-15起）"
    print("  ✅ 回避上期号(12-15起)：完全相同剔除+等数补位，差1位保留、形态/注数不变，历史不回改")
    print("SELFTEST PASS")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="指定日期 YYYY-MM-DD")
    ap.add_argument("--dry-run", action="store_true", help="打印两组号码（只读）")
    ap.add_argument("--selftest", action="store_true", help="自测")
    a = ap.parse_args()
    if a.selftest:
        _selftest()
    else:
        today = a.date or datetime.now().strftime("%Y-%m-%d")
        g = gen_groups(pp.load(HIST), today)
        if not g:
            print("本日(%s)不出号：%s" % (today, "尚未生效" if not is_active(today) else "休市/数据不足"))
        else:
            print("本日(%s) 大小形态两组【%s】（并入 3D 主台账，共16注/32元）："
                  % (today, engine_version_for(today)))
            for key, grp in g.items():
                print("  %s组(%s)：%s" % (
                    key, grp["pattern"],
                    " ".join("".join(str(x) for x in n) for n in grp["notes"])))
