# -*- coding: utf-8 -*-
"""
彩票每日复盘（统一编排器）
------------------------
每日 07:00 运行：
  1) 福彩3D 复盘 + 结算 + 选号 (daily_review.main)：钟摆直选（钟摆引擎 v2，多窗口融合，动态~12注）；组六玩法与组六熔断已移除
  2) 大乐透 结算 + 选号 (dlt.settle.run_daily)：5组组合持有，每2周周五轮换最冷2组
  3) 双色球 结算 + 选号 (ssq.settle.run_daily)：5组组合持有，每2周周五轮换最冷2组
  4) 七乐彩 结算 + 选号 (qlc.settle.run_daily)：30选7+特别号，开奖日 周一/三/五，5组持有
汇总四品种「昨日数据摘要 / 复盘结论 / 具体盈亏」，写 unified_YYYY-MM-DD.md，
并打印唯一【微信推送摘要】供自动化抓取推送。
每月1号额外生成上月月度盈亏报告（替代已删除的月度盈亏自动化）。

用法: python unified_review.py             # 四品种
      python unified_review.py --3d-only    # 仅聚焦福彩3D（2026-11-28 起每日复盘默认）
"""
import os
import sys
import json
from datetime import date, datetime, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

# ---- 仅聚焦福彩3D 模式（云明 2026-11-28 指令：不再研究/更新/出号其它品种）----
# 用法: python unified_review.py --3d-only   —— 只跑 3D 主链路；其它品种不运行、不结算、不展示号码。
# 仅改编排与展示层，选号/结算/台账结构零改动；去掉参数即恢复四品种。
ONLY_3D = "--3d-only" in sys.argv
if ONLY_3D:
    sys.argv = [a for a in sys.argv if a != "--3d-only"]  # 不把本参数透传给子模块
_FRESH_KEYS = ("3d",) if ONLY_3D else ("3d", "dlt", "ssq", "qlc")

import daily_review
from dlt.settle import run_daily as dlt_run
from ssq.settle import run_daily as ssq_run
from qlc.settle import run_daily as qlc_run
from size_pattern_daily import (
    EFFECTIVE_FROM as SIZE_EFFECTIVE_FROM,
    V2_EFFECTIVE_FROM as SIZE_V2_EFFECTIVE_FROM,
    engine_version_for,
)
from alerts import ALERTS
import data_freshness
LAST_FRESHNESS = {}  # 最近一次只读数据新鲜度检查结果快照（build_summary 写入）
from analyze import ENGINE_VERSION as FCD_VERSION
from dlt.selector import ENGINE_VERSION as DLT_VERSION
from ssq.selector import ENGINE_VERSION as SSQ_VERSION
from qlc.selector import ENGINE_VERSION as QLC_VERSION

REPORT_DIR = os.path.join(ROOT, "data", "reports")
PL_FILE = os.path.join(ROOT, "data", "profit_loss.json")

# 热号核心号说明后缀：热号追号仅为投注结构偏好，不改变每注中奖概率（红线配套）
HOT_NOTE = "（热号仅为投注结构偏好，不改变每注中奖概率）"


def _fmt_3d_nums(nums):
    return " ".join(map(str, nums))


def _fmt_dlt(note):
    return "前区 %s  后区 %s" % (
        " ".join("%02d" % d for d in note["reds"]),
        " ".join("%02d" % d for d in note["blues"]))


def _fmt_ssq(note):
    return "红球 %s  蓝球 %s" % (
        " ".join("%02d" % d for d in note["reds"]),
        " ".join("%02d" % d for d in note["blues"]))


def _fmt_qlc(note):
    return "基本号 %s  特别号 %s" % (
        " ".join("%02d" % d for d in note["reds"]),
        " ".join("%02d" % d for d in note.get("blues", [])))


def _load_json_safe(path):
    """只读 JSON，失败返回 None（绝不因核对段拖垮主链路）。"""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _fmt_3d_compact(nums_list):
    return " / ".join("".join(str(x) for x in n) for n in nums_list)


def load_yesterday_notes(yesterday):
    """读取昨日各品种挂出的号码（供核对）。只读，不改动任何台账。"""
    out = {"3d": None, "dlt": None, "ssq": None, "qlc": None}
    pl = _load_json_safe(PL_FILE)
    if pl:
        recs = [r for r in pl.get("records", [])
                if r.get("date") == yesterday and (r.get("notes") or 0) > 0]
        if not recs:
            older = [r for r in pl.get("records", [])
                     if r.get("date", "") <= yesterday and (r.get("notes") or 0) > 0]
            recs = older[-1:]
        if recs:
            r3 = recs[-1]
            notes = [list(n) for n in r3.get("recommendations", [])]
            groups = None
            # 生效日起 3D 主台账含大小形态两组 16 注，按 主线/A/B 拆分展示。
            # 主线钟摆注数是动态的 8~13，不能靠总注数猜，改以生效日 + push_type 双重校验。
            if (r3.get("date", "") >= SIZE_EFFECTIVE_FROM
                    and "大小形态" in (r3.get("push_type") or "")
                    and len(notes) > 16):
                k = len(notes) - 16
                groups = {"main": notes[:k], "A": notes[k:k + 8], "B": notes[k + 8:]}
            out["3d"] = {"notes": notes, "groups": groups,
                         "target": r3.get("target_qihao"), "date": r3.get("date")}
    for key, fn in (("dlt", "dlt_state.json"), ("ssq", "ssq_state.json"),
                    ("qlc", "qlc_state.json")):
        st = _load_json_safe(os.path.join(ROOT, "data", fn))
        if not st:
            continue
        cand = [r for r in st.get("records", [])
                if r.get("date", "") <= yesterday and r.get("notes")]
        if cand:
            r = cand[-1]
            out[key] = {"notes": r.get("notes", []), "target": r.get("target_issue"),
                        "date": r.get("date")}
    return out


def _yn_tag(y, yesterday):
    """挂出日期说明：非昨日挂出（非开奖日沿用 pending）明确标注，避免把更早的号码说成昨日挂出。"""
    gd = y.get("date") or "—"
    return "%s 挂出" % gd if gd == yesterday else "%s 挂出·沿用" % gd


def yesterday_notes_lines(yesterday):
    """微信摘要用：复盘前原样列出各品种最近一次挂出的号码，供人工核对。

    ⚠️ 红线：一律称「随机采样」，不得写「预测/推荐/荐号」。
    """
    d = load_yesterday_notes(yesterday)
    L = ["", "━━ 📋 昨日随机采样（供核对）━━",
         "⚠️ 均为随机采样·等同机选·无预测力（复盘前原样复制截至%s最近一次挂出号码；与下方开奖/结算行对照）" % yesterday]
    y3 = d["3d"]
    if y3 and y3["notes"]:
        ns, g = y3["notes"], y3.get("groups")
        head = "🎯 福彩3D %d注（%s，押%s）" % (
            len(ns), _yn_tag(y3, yesterday), y3.get("target") or "—")
        if g:
            L.append(head + "：")
            L.append("  钟摆 %d注：%s" % (len(g["main"]), _fmt_3d_compact(g["main"])))
            L.append("  A组(大大小)：%s" % _fmt_3d_compact(g["A"]))
            L.append("  B组(大小小)：%s" % _fmt_3d_compact(g["B"]))
        else:
            L.append(head + "：" + _fmt_3d_compact(ns))
    else:
        L.append("🎯 福彩3D：无挂号记录（休市/数据滞后）")
    for key, label, fmt in (() if ONLY_3D else (("dlt", "🎲 大乐透", _fmt_dlt),
                            ("ssq", "🔴 双色球", _fmt_ssq),
                            ("qlc", "🎱 七乐彩", _fmt_qlc))):
        y = d.get(key)
        if y and y["notes"]:
            L.append("%s %d注（%s，押%s）：" % (
                label, len(y["notes"]), _yn_tag(y, yesterday), y.get("target") or "—"))
            for i, n in enumerate(y["notes"], 1):
                L.append("  %d. %s" % (i, fmt(n)))
        else:
            L.append("%s：无挂号记录（非开奖日/休市）" % label)
    return L


def yesterday_notes_md(yesterday):
    """统一报告用：复盘前原样列出各品种最近一次挂出的号码（Markdown，供核对）。

    ⚠️ 红线：段内必须自带性质声明，不得写「预测/推荐/荐号」。
    """
    d = load_yesterday_notes(yesterday)
    L = ["\n## 昨日随机采样（供核对）\n",
         "\n> ⚠️ **性质声明**：以下号码均为随机采样，**等同投注站机选，不具备预测能力**；"
         "系截至 %s 各品种最近一次挂出号码的原样复制，可与下方开奖/结算行逐注对照。"
         "开奖随机且每期独立，不存在可推算的下期号码；仅供学习研究，不构成投注建议。\n" % yesterday]
    y3 = d["3d"]
    if y3 and y3["notes"]:
        ns, g = y3["notes"], y3.get("groups")
        L.append("\n- **福彩3D** %d注（%s，押%s）\n" % (
            len(ns), _yn_tag(y3, yesterday), y3.get("target") or "—"))
        if g:
            L.append("  - 钟摆 %d注：`%s`\n" % (len(g["main"]), _fmt_3d_compact(g["main"])))
            L.append("  - A组（大大小）：`%s`\n" % _fmt_3d_compact(g["A"]))
            L.append("  - B组（大小小）：`%s`\n" % _fmt_3d_compact(g["B"]))
        else:
            L.append("  - `%s`\n" % _fmt_3d_compact(ns))
    else:
        L.append("\n- **福彩3D**：无挂号记录（休市/数据滞后）\n")
    for key, label, fmt in (() if ONLY_3D else (("dlt", "大乐透", _fmt_dlt),
                            ("ssq", "双色球", _fmt_ssq),
                            ("qlc", "七乐彩", _fmt_qlc))):
        y = d.get(key)
        if y and y["notes"]:
            L.append("\n- **%s** %d注（%s，押%s）\n" % (
                label, len(y["notes"]), _yn_tag(y, yesterday), y.get("target") or "—"))
            for i, n in enumerate(y["notes"], 1):
                L.append("  - %d. `%s`\n" % (i, fmt(n)))
        else:
            L.append("\n- **%s**：无挂号记录（非开奖日/休市）\n" % label)
    return L


def _resolve_3d_settlement(r3):
    """返回规范化的 3D 昨日结算 dict；若本次未结算(已结算过)，则回查 profit_loss.json。"""
    st = r3.get("settlement")
    if st:
        rec, draw, hits, hit_list = st
        return {
            "draw_qihao": draw["qihao"], "draw_nums": draw["nums"], "draw_type": draw["type"],
            "hits": hits, "prize": rec["prize"], "daily_pnl": rec["daily_pnl"],
        }
    yd = r3.get("yesterday_draw")
    if not yd:
        return None
    try:
        with open(PL_FILE, encoding="utf-8") as f:
            pl = json.load(f)
    except Exception:
        return None
    for rec in pl["records"]:
        if rec.get("draw") == yd["qihao"] and rec.get("hits") is not None:
            return {
                "draw_qihao": rec["draw"], "draw_nums": rec.get("draw_nums", []),
                "draw_type": rec.get("draw_type", ""), "hits": rec["hits"],
                "prize": rec.get("prize", 0), "daily_pnl": rec.get("daily_pnl", 0),
            }
    return None


def _err(name):
    """品种运行失败时的占位结果：语义明确为"运行失败"，绝不复用"无待结算"（审计 P1-1）。
    带全 wechat_block / write_unified_report 所需键。"""
    return {"game": name, "failed": True, "today": date.today().isoformat(),
            "yesterday_draw": None, "settlement": None, "settled": [],
            "recommendations": [], "notes": [], "rotation": None, "trend": None,
            "latest_issue": None, "target": None,
            "summary": {"net_pnl": 0, "total_hits": 0, "total_bets": 0,
                        "rounds": 0, "pending_rounds": 0}}


def _skipped(name):
    """仅聚焦3D模式下的占位结果：语义为「按指令停止研究」，不是失败、也不是「无待结算」。
    台账文件原样冻结（不读不写）。"""
    return {"game": name, "failed": False, "skipped": True, "today": date.today().isoformat(),
            "yesterday_draw": None, "settlement": None, "settled": [],
            "recommendations": [], "notes": [], "rotation": None, "trend": None,
            "latest_issue": None, "target": None,
            "summary": {"net_pnl": 0, "total_hits": 0, "total_bets": 0,
                        "rounds": 0, "pending_rounds": 0}}


def _stage(name, fn):
    """阶段化执行：单品种异常不再拖垮全局——旧版任一品种抛异常 → 整脚本非零退出，
    统一报告与微信摘要全部消失，形成"静默失联"（审计 P1-1）。"""
    try:
        return fn()
    except Exception as e:
        import traceback
        print("  ❌ %s 运行失败：%s: %s" % (name, type(e).__name__, e))
        traceback.print_exc()
        ALERTS.add("ERROR", name, "运行失败：%s: %s" % (type(e).__name__, e))
        return _err(name)


def build_summary():
    today = date.today().isoformat()
    yesterday = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")

    print("\n########## [1/1] 福彩3D 复盘 ##########" if ONLY_3D else "\n########## [1/4] 福彩3D 复盘 ##########")
    r3 = _stage("福彩3D", daily_review.main)
    if ONLY_3D:
        print("\nℹ️ 仅聚焦福彩3D：大乐透 / 双色球 / 七乐彩 不运行、不结算、不出号（台账冻结）")
        rd = rs = rq = _skipped("已停止研究的品种")
    else:
        print("\n########## [2/4] 大乐透 复盘 ##########")
        rd = _stage("大乐透", dlt_run)
        print("\n########## [3/4] 双色球 复盘 ##########")
        rs = _stage("双色球", ssq_run)
        print("\n########## [4/4] 七乐彩 复盘 ##########")
        rq = _stage("七乐彩", qlc_run)
    # 数据新鲜度检查（只读）：开奖数据落后开奖日历的品种升级为运行告警，走 ALERTS.render() 自动进微信摘要
    global LAST_FRESHNESS
    LAST_FRESHNESS = data_freshness.check_all(yesterday)
    if ONLY_3D:  # 仅聚焦3D：其它品种数据新鲜度不再检查/告警
        LAST_FRESHNESS = {k: v for k, v in LAST_FRESHNESS.items() if k == "3d"}
    data_freshness.alert_all(LAST_FRESHNESS, ALERTS)
    # 大小形态两组已并入 3D 主台账：不再单独跑模块、不再单独结算，此处只构造展示数据
    rsz = {
        "game": "3D大小形态两组", "failed": bool(r3.get("failed")),
        "skipped": not r3.get("size_active"),
        "skip_reason": "%s 起生效" % SIZE_EFFECTIVE_FROM,
        "groups": r3.get("size_groups") or {},
        "target": r3.get("next_qihao"),
        "settled": [],
    }

    return today, yesterday, r3, rd, rs, rq, rsz


def wechat_block(today, yesterday, r3, rd, rs, rq, rsz):
    lines = []
    lines.append("【微信推送摘要】")
    lines.append("📊 彩票每日复盘 %s（%s）" % (today, "仅福彩3D" if ONLY_3D else "福彩3D + 大乐透 + 双色球 + 七乐彩"))
    lines.append("（前一自然日：%s）" % yesterday)

    # 复盘之前：先原样列出昨日挂出的号码，供人工核对
    lines += yesterday_notes_lines(yesterday)

    # ===== 福彩3D =====
    lines.append("")
    lines.append("━━ 🎯 福彩3D ━━")
    y3 = r3.get("yesterday_draw")
    if y3:
        lines.append("昨日开奖：%s = %s（%s）" % (
            y3["qihao"], _fmt_3d_nums(y3["nums"]), y3["type"]))
    else:
        lines.append("昨日(%s)：无开奖（每日开奖）" % yesterday)
    s3set = _resolve_3d_settlement(r3)
    if r3.get("failed"):
        lines.append("结算：⚠️ 本品种运行失败，无法结算")
    elif s3set:
        lines.append("结算：押%s(%s) %d命中，奖金%d元，日盈亏%+d元" % (
            s3set["draw_qihao"], _fmt_3d_nums(s3set["draw_nums"]),
            s3set["hits"], s3set["prize"], s3set["daily_pnl"]))
    else:
        lines.append("结算：昨日无新开奖/无待结算")
    s3 = r3["summary"]
    cb = r3.get("circuit", {})
    lines.append("复盘：%s" % ("；".join(cb.get("rules_fired", [])) if cb.get("rules_fired") else "常态出号"))
    lines.append("累计净盈亏：%+d元（%d命中/%d注）" % (s3["net_pnl"], s3["total_hits"], s3["total_bets"]))
    try:
        import hot_core
        if "钟摆" in FCD_VERSION:
            # 钟摆引擎候选来自多窗口分区域融合，不锁月内热号，
            # 此处置不展示"每注必含热号"以免误导（与 v2 实际出号口径不一致）
            lines.append("选号依据：钟摆多窗口融合·分区域回摆评分（仅投注结构偏好，无预测力）")
        elif hot_core.is_active():
            _c3p = hot_core.peek("3d_pos")
            if _c3p and _c3p.get("pos"):
                _pos = _c3p["pos"]
                lines.append("热号核心：直选定位·百%s十%s个%s（每注必含，%s 锁定，每月1号重选）%s" % (
                    "/".join(str(x) for x in _pos.get("bai", [])),
                    "/".join(str(x) for x in _pos.get("shi", [])),
                    "/".join(str(x) for x in _pos.get("ge", [])), _c3p.get("ym", ""), HOT_NOTE))
    except Exception:
        pass
    recs3 = r3.get("recommendations", [])
    _3d_label = "钟摆直选" if "钟摆" in FCD_VERSION else "直选定位"
    if recs3:
        _n_sz = 16 if r3.get("size_active") else 0
        _main_recs = recs3[:len(recs3) - _n_sz] if _n_sz else recs3
        _sz_lbl = (" + " + engine_version_for(today)) if _n_sz else ""
        lines.append("今日随机采样：%d注%s（押%s）｜等同机选·无预测力【选号引擎 %s%s】" % (
            len(recs3), _3d_label, r3.get("next_qihao"), FCD_VERSION, _sz_lbl))
        if _n_sz:
            lines.append("  （其中 %d 注钟摆直选 + 16 注大小形态两组，已并入同一台账；两组号码见下方专段）"
                         % (len(recs3) - _n_sz))
        for i, r in enumerate(_main_recs, 1):
            lines.append("  %d. %s" % (i, _fmt_3d_nums(r["nums"])))
    elif r3.get("failed"):
        lines.append("今日随机采样：⚠️ 运行失败，0注")
    else:
        lines.append("今日随机采样：休市/暂停，0注")

    tr = r3.get("trend") or {}
    if tr.get("conclusion"):
        lines.append("走势研判：%s" % tr["conclusion"])

    # ===== 福彩3D 大小形态两组（已并入 3D 主台账）=====
    lines.append("")
    lines.append("━━ 📐 福彩3D 大小形态两组（已并入 3D 主台账）━━")
    if rsz.get("skipped"):
        lines.append("⏭ %s（本日不新增，3D 主台账仅主线号码）" % rsz.get("skip_reason", "尚未生效"))
    elif rsz.get("failed"):
        lines.append("⚠️ 3D 主链路运行失败，本段号码不可用")
    else:
        lines.append("结算：已并入 3D 主台账，由上方 3D 结算行统一结算（直选精确命中 1040 元/注）")
        lines.append("成本：16注 × 2元 = 32元，已计入 3D 当日注数/成本与累计净盈亏")
        if today >= SIZE_V2_EFFECTIVE_FROM:
            lines.append("复盘：形态按近100期八形态频率 TOP2 动态选取（A/B 各一）；每日按各位该侧近100期频率 TOP2 重算数字（仅投注结构偏好，无预测力）")
        else:
            lines.append("复盘：形态固定 大大小 / 大小小；每日按各位该侧近100期频率 TOP2 重算数字（仅投注结构偏好，无预测力）")
        groups = rsz.get("groups") or {}
        if groups:
            lines.append("今日随机采样：16注（2组各8注）｜等同机选·无预测力【选号引擎 %s】"
                         % engine_version_for(today))
            for _k, _g in groups.items():
                _pat = (_g or {}).get("pattern") or ("大大小" if _k == "A" else "大小小")
                lines.append("  %s组（%s）：%s" % (
                    _k, _pat, " ".join("".join(str(x) for x in n)
                                      for n in ((_g or {}).get("notes") or []))))
        else:
            lines.append("今日随机采样：无（休市 / 数据滞后）")

    # 仅聚焦3D模式下其余品种为 _skipped 占位（净盈亏 0），合计段只计福彩3D
    s_d = rd["summary"]
    s_s = rs["summary"]
    s_q = rq["summary"]
    # ===== 大乐透 / 双色球 / 七乐彩（仅聚焦3D模式下整段不展示）=====
    if not ONLY_3D:
        # ===== 大乐透 =====
        lines.append("")
        lines.append("━━ 🎲 大乐透 ━━")
        yd = rd.get("yesterday_draw")
        if yd:
            lines.append("昨日开奖：%s 前区 %s 后区 %s" % (
                yd["issue"], " ".join("%02d" % d for d in yd["reds"]),
                " ".join("%02d" % d for d in yd["blues"])))
        else:
            lines.append("昨日(%s)：无开奖（开奖日 周一/三/六）｜最新 %s 期" % (yesterday, rd.get("latest_issue")))
        sd = rd.get("settled") or []
        if rd.get("failed"):
            lines.append("结算：⚠️ 本品种运行失败，无法结算")
        elif sd:
            for x in sd:
                lines.append("结算：%s期 → %d命中，奖金%d元，日盈亏%+d元" % (
                    x["draw_issue"], x["win_notes"], x["prize"], x["daily_pnl"]))
        else:
            lines.append("结算：今日无待结算（待%s期开奖）" % rd.get("target"))
        s_d = rd["summary"]
        rot_d = rd.get("rotation")
        lines.append("复盘：5组持有·每2周周五轮换最冷2组" + ("；" + rot_d if rot_d else "；热号为主+冷号补足，奇偶/大小均衡"))
        try:
            import hot_core
            _cd = hot_core.peek("dlt") if hot_core.is_active() else None
            if _cd:
                lines.append("热号核心：前区 %s（每注必含，%s 锁定，每月1号重选）%s" % (
                    " / ".join("%02d" % d for d in _cd["core_red"]), _cd.get("ym", ""), HOT_NOTE))
        except Exception:
            pass
        lines.append("累计净盈亏：%+d元（已结算%d轮，待结算%d轮）" % (
            s_d["net_pnl"], s_d["rounds"], s_d["pending_rounds"]))
        nd = rd.get("notes", [])
        if nd:
            lines.append("今日随机采样：%d注（押%s期）｜等同机选·无预测力【选号引擎 %s】" % (len(nd), rd.get("target"), DLT_VERSION))
            for _i, n in enumerate(nd, 1):
                lines.append("  %d. %s" % (_i, _fmt_dlt(n)))
            if rd.get("rotation"):
                lines.append("  🔄 %s" % rd["rotation"])
        elif rd.get("failed"):
            lines.append("今日随机采样：⚠️ 运行失败，无")
        else:
            lines.append("今日随机采样：无")
        tr_d = rd.get("trend") or {}
        if tr_d:
            b_d = tr_d.get("bal", {})
            lines.append("走势研判：热号 前区[%s]/后区[%s]；冷号 前区[%s]/后区[%s]" % (
                tr_d.get("hot_red", ""), tr_d.get("hot_blue", ""),
                tr_d.get("cold_red", ""), tr_d.get("cold_blue", "")))
            lines.append("  采样均衡：前区奇%d/偶%d、大%d/小%d；后区奇%d/偶%d、大%d/小%d" % (
                b_d.get("r_odd", 0), b_d.get("r_even", 0), b_d.get("r_big", 0), b_d.get("r_small", 0),
                b_d.get("b_odd", 0), b_d.get("b_even", 0), b_d.get("b_big", 0), b_d.get("b_small", 0)))

        # ===== 双色球 =====
        lines.append("")
        lines.append("━━ 🔴 双色球 ━━")
        ys = rs.get("yesterday_draw")
        if ys:
            lines.append("昨日开奖：%s 红球 %s 蓝球 %s" % (
                ys["issue"], " ".join("%02d" % d for d in ys["reds"]),
                " ".join("%02d" % d for d in ys["blues"])))
        else:
            lines.append("昨日(%s)：无开奖（开奖日 周二/四/日）｜最新 %s 期" % (yesterday, rs.get("latest_issue")))
        ss = rs.get("settled") or []
        if rs.get("failed"):
            lines.append("结算：⚠️ 本品种运行失败，无法结算")
        elif ss:
            for x in ss:
                lines.append("结算：%s期 → %d命中，奖金%d元，日盈亏%+d元" % (
                    x["draw_issue"], x["win_notes"], x["prize"], x["daily_pnl"]))
        else:
            lines.append("结算：今日无待结算（待%s期开奖）" % rs.get("target"))
        s_s = rs["summary"]
        rot_s = rs.get("rotation")
        lines.append("复盘：5组持有·每2周周五轮换最冷2组" + ("；" + rot_s if rot_s else "；热号为主+冷号补足，奇偶/大小均衡"))
        try:
            import hot_core
            _cs = hot_core.peek("ssq") if hot_core.is_active() else None
            if _cs:
                lines.append("热号核心：红球 %s（每注必含，%s 锁定，每月1号重选）%s" % (
                    " / ".join("%02d" % d for d in _cs["core_red"]), _cs.get("ym", ""), HOT_NOTE))
        except Exception:
            pass
        lines.append("累计净盈亏：%+d元（已结算%d轮，待结算%d轮）" % (
            s_s["net_pnl"], s_s["rounds"], s_s["pending_rounds"]))
        ns = rs.get("notes", [])
        if ns:
            lines.append("今日随机采样：%d注（押%s期）｜等同机选·无预测力【选号引擎 %s】" % (len(ns), rs.get("target"), SSQ_VERSION))
            for _i, n in enumerate(ns, 1):
                lines.append("  %d. %s" % (_i, _fmt_ssq(n)))
            if rs.get("rotation"):
                lines.append("  🔄 %s" % rs["rotation"])
        elif rs.get("failed"):
            lines.append("今日随机采样：⚠️ 运行失败，无")
        else:
            lines.append("今日随机采样：无")
        tr_s = rs.get("trend") or {}
        if tr_s:
            b_s = tr_s.get("bal", {})
            lines.append("走势研判：热号 红球[%s]/蓝球[%s]；冷号 红球[%s]/蓝球[%s]" % (
                tr_s.get("hot_red", ""), tr_s.get("hot_blue", ""),
                tr_s.get("cold_red", ""), tr_s.get("cold_blue", "")))
            lines.append("  采样均衡：红球奇%d/偶%d、大%d/小%d；蓝球奇%d/偶%d、大%d/小%d" % (
                b_s.get("r_odd", 0), b_s.get("r_even", 0), b_s.get("r_big", 0), b_s.get("r_small", 0),
                b_s.get("b_odd", 0), b_s.get("b_even", 0), b_s.get("b_big", 0), b_s.get("b_small", 0)))

        # ===== 七乐彩 =====
        lines.append("")
        lines.append("━━ 🎱 七乐彩 ━━")
        yq = rq.get("yesterday_draw")
        if yq:
            lines.append("昨日开奖：%s 基本号 %s 特别号 %s" % (
                yq["issue"], " ".join("%02d" % d for d in yq["reds"]),
                " ".join("%02d" % d for d in yq.get("blues", []))))
        else:
            lines.append("昨日(%s)：无开奖（开奖日 周一/三/五）｜最新 %s 期" % (yesterday, rq.get("latest_issue")))
        sq_ = rq.get("settled") or []
        if rq.get("failed"):
            lines.append("结算：⚠️ 本品种运行失败，无法结算")
        elif sq_:
            for x in sq_:
                lines.append("结算：%s期 → %d命中，奖金%d元，日盈亏%+d元" % (
                    x["draw_issue"], x["win_notes"], x["prize"], x["daily_pnl"]))
        else:
            lines.append("结算：今日无待结算（待%s期开奖）" % rq.get("target"))
        s_q = rq["summary"]
        rot_q = rq.get("rotation")
        lines.append("复盘：每周一/三/五开奖·5组持有·每2周周五轮换最冷2组" + ("；" + rot_q if rot_q else "；热号为主+冷号补足，奇偶/大小均衡"))
        try:
            import hot_core
            _cq = hot_core.peek("qlc") if hot_core.is_active() else None
            if _cq:
                lines.append("热号核心：基本号 %s（每注必含，%s 锁定，每月1号重选）%s" % (
                    " / ".join("%02d" % d for d in _cq["core_red"]), _cq.get("ym", ""), HOT_NOTE))
        except Exception:
            pass
        lines.append("累计净盈亏：%+d元（已结算%d轮，待结算%d轮）" % (
            s_q["net_pnl"], s_q["rounds"], s_q["pending_rounds"]))
        nq = rq.get("notes", [])
        if nq:
            lines.append("今日随机采样：%d注（押%s期）｜等同机选·无预测力【选号引擎 %s】" % (len(nq), rq.get("target"), QLC_VERSION))
            for _i, n in enumerate(nq, 1):
                lines.append("  %d. %s" % (_i, _fmt_qlc(n)))
            if rq.get("rotation"):
                lines.append("  🔄 %s" % rq["rotation"])
        elif rq.get("failed"):
            lines.append("今日随机采样：⚠️ 运行失败，无")
        else:
            lines.append("今日随机采样：无")
        tr_q = rq.get("trend") or {}
        if tr_q:
            b_q = tr_q.get("bal", {})
            lines.append("走势研判：热号 基本号[%s]/特别号[%s]；冷号 基本号[%s]" % (
                tr_q.get("hot_red", ""), tr_q.get("hot_blue", ""), tr_q.get("cold_red", "")))
            lines.append("  采样均衡：基本号奇%d/偶%d、大%d/小%d" % (
                b_q.get("r_odd", 0), b_q.get("r_even", 0), b_q.get("r_big", 0), b_q.get("r_small", 0)))

    # ===== 合计 =====
    total = s3["net_pnl"] + s_d["net_pnl"] + s_s["net_pnl"] + s_q["net_pnl"]
    lines.append("")
    lines.append("━━ 🧾 福彩3D 合计 ━━" if ONLY_3D else "━━ 🧾 四品种合计 ━━")
    if ONLY_3D:
        lines.append("累计净盈亏：%+d元（仅福彩3D；大乐透/双色球/七乐彩 自 2026-11-28 起停止研究、更新与出号，台账冻结不结算）" % s3["net_pnl"])
    else:
        lines.append("累计净盈亏合计：%+d元（福彩3D %+d + 大乐透 %+d + 双色球 %+d + 七乐彩 %+d）" % (
            total, s3["net_pnl"], s_d["net_pnl"], s_s["net_pnl"], s_q["net_pnl"]))
    if not rsz.get("skipped"):
        lines.append("ℹ️ 3D 大小形态两组 16注/32元 已并入上方福彩3D累计，不另计。")
    _failed = [g.get("name") or g.get("game") for g in (r3, rd, rs, rq) if g.get("failed")]
    if _failed:
        lines.append("⚠️ 本日失败品种：%s（其数据未计入合计，合计偏低）" % "、".join(_failed))
    if not ONLY_3D:  # 热号追号说明仅适用于大乐透/双色球/七乐彩
        try:
            import hot_core
            lines.append("ℹ️ %s" % hot_core.effective_desc())
        except Exception:
            pass
    lines += ALERTS.render()   # 运行告警（审计 A2/A5）：数据源回退/核心号异常/失败品种等
    lines.append("⚠️ 上述号码均为随机采样，等同机选、无预测力；开奖随机且每期独立，不存在可推算的下期号码。")
    lines.append("⚠️ 仅供学习研究，不构成投注建议；任何收费荐号均属诈骗，切勿转账。彩票为负EV，理性购彩。")
    return "\n".join(lines)


def write_unified_report(today, yesterday, r3, rd, rs, rq, rsz, wechat):
    os.makedirs(REPORT_DIR, exist_ok=True)
    path = os.path.join(REPORT_DIR, "unified_%s.md" % today)
    s3 = r3["summary"]
    s_d = rd["summary"]
    s_s = rs["summary"]
    s_q = rq["summary"]
    total = s3["net_pnl"] + s_d["net_pnl"] + s_s["net_pnl"] + s_q["net_pnl"]
    s3set = _resolve_3d_settlement(r3)

    L = []
    L.append("# 彩票每日复盘（统一）%s\n" % today)
    L.append("> 前一自然日：%s\n" % yesterday)
    L.append("\n> ⚠️ **性质声明**：本报告中的号码均为程序按历史分布随机采样生成，**等同投注站机选，不具备预测能力**。\n")
    L.append("> 彩票开奖完全随机、每期独立，不存在可推算的下期号码；任何声称能预测或推荐中奖号码的个人、平台或 AI 均属诈骗。\n")
    L.append("> 本报告仅供学习研究与盈亏记录，不构成投注建议。\n")

    # 复盘之前：先原样列出各品种最近一次挂出的号码，供人工核对
    L += yesterday_notes_md(yesterday)

    L.append("\n## 福彩3D\n")
    L.append("- 昨日开奖：%s %s（%s）\n" % (
        r3["yesterday_draw"]["qihao"] if r3.get("yesterday_draw") else "—",
        _fmt_3d_nums(r3["yesterday_draw"]["nums"]) if r3.get("yesterday_draw") else "",
        r3["yesterday_draw"]["type"] if r3.get("yesterday_draw") else ""))
    if s3set:
        L.append("- 结算：押%s(%s) %d命中，日盈亏%+d元\n" % (
            s3set["draw_qihao"], _fmt_3d_nums(s3set["draw_nums"]), s3set["hits"], s3set["daily_pnl"]))
    L.append("- 累计净盈亏：%+d元（%d命中/%d注）\n" % (s3["net_pnl"], s3["total_hits"], s3["total_bets"]))
    tr = r3.get("trend") or {}
    if tr.get("conclusion"):
        L.append("- 100期走势研判：%s\n" % tr["conclusion"])

    L.append("\n## 福彩3D 大小形态两组（已并入 3D 主台账）\n")
    L.append("\n> ⚠️ **性质声明**：本节号码均为程序按历史分布随机采样生成，"
             "**等同投注站机选，不具备预测能力**。\n")
    L.append("> 开奖随机且每期独立，不存在可推算的下期号码；任何声称能预测或收费荐号者均属诈骗。"
             "仅供学习研究，不构成投注建议。\n")
    if today >= SIZE_V2_EFFECTIVE_FROM:
        _shape_rule = "形态按近100期八形态频率 TOP2 动态选取"
    else:
        _shape_rule = "形态固定 大大小 / 大小小"
    L.append("- 引擎：%s｜%s｜每日按各位该侧近100期频率 TOP2 重算数字\n"
             % (engine_version_for(today), _shape_rule))
    L.append("- 成本：16注 × 2元 = 32元/天，**已并入上方福彩3D当日注数/成本与累计净盈亏**，不另设台账\n")
    L.append("- 结算：由 3D 主台账统一结算（直选精确命中 1040 元/注，组选集合相同不算中奖）\n")
    _groups = rsz.get("groups") or {}
    if _groups:
        L.append("- 今日随机采样（16注）｜等同机选·无预测力【选号引擎 %s】：\n"
                 % engine_version_for(today))
        for _k, _g in _groups.items():
            _pat = (_g or {}).get("pattern") or ("大大小" if _k == "A" else "大小小")
            L.append("  - %s组（%s）：%s\n" % (
                _k, _pat, " ".join("".join(str(x) for x in n)
                                  for n in (_g.get("notes") or []))))
    elif rsz.get("skipped"):
        L.append("- 本日：%s\n" % rsz.get("skip_reason", "尚未生效"))
    else:
        L.append("- 今日随机采样：无（休市 / 数据滞后）\n")

    if ONLY_3D:
        L.append("\n## 大乐透 / 双色球 / 七乐彩\n")
        L.append("- 自 2026-11-28 起停止研究、更新与出号（仅聚焦福彩3D）；台账原样冻结、不再结算，未结算的挂出记录保留备查。\n")
    else:
        L.append("\n## 大乐透\n")
        if rd.get("yesterday_draw"):
            yd = rd["yesterday_draw"]
            L.append("- 昨日开奖：%s 前区 %s 后区 %s\n" % (
                yd["issue"], " ".join("%02d" % d for d in yd["reds"]), " ".join("%02d" % d for d in yd["blues"])))
        else:
            L.append("- 昨日：无开奖（开奖日 周一/三/六）｜最新 %s 期\n" % rd.get("latest_issue"))
        for x in (rd.get("settled") or []):
            L.append("- 结算：%s期 → %d命中，日盈亏%+d元\n" % (x["draw_issue"], x["win_notes"], x["daily_pnl"]))
        L.append("- 累计净盈亏：%+d元（已结算%d轮，待结算%d轮）\n" % (s_d["net_pnl"], s_d["rounds"], s_d["pending_rounds"]))
        tr_d = rd.get("trend") or {}
        if tr_d:
            b_d = tr_d.get("bal", {})
            L.append("- 走势研判：热号 前区[%s]/后区[%s]；冷号 前区[%s]/后区[%s]\n" % (
                tr_d.get("hot_red", ""), tr_d.get("hot_blue", ""),
                tr_d.get("cold_red", ""), tr_d.get("cold_blue", "")))
            L.append("- 选号均衡：前区奇%d/偶%d、大%d/小%d；后区奇%d/偶%d、大%d/小%d\n" % (
                b_d.get("r_odd", 0), b_d.get("r_even", 0), b_d.get("r_big", 0), b_d.get("r_small", 0),
                b_d.get("b_odd", 0), b_d.get("b_even", 0), b_d.get("b_big", 0), b_d.get("b_small", 0)))
        _nd = rd.get("notes", [])
        if _nd:
            L.append("- 今日随机采样（押%s期，%d注）｜等同机选·无预测力【选号引擎 %s】：\n" % (rd.get("target"), len(_nd), DLT_VERSION))
            for n in _nd:
                L.append("  - %s\n" % _fmt_dlt(n))

        L.append("\n## 双色球\n")
        if rs.get("yesterday_draw"):
            ys = rs["yesterday_draw"]
            L.append("- 昨日开奖：%s 红球 %s 蓝球 %s\n" % (
                ys["issue"], " ".join("%02d" % d for d in ys["reds"]), " ".join("%02d" % d for d in ys["blues"])))
        else:
            L.append("- 昨日：无开奖（开奖日 周二/四/日）｜最新 %s 期\n" % rs.get("latest_issue"))
        for x in (rs.get("settled") or []):
            L.append("- 结算：%s期 → %d命中，日盈亏%+d元\n" % (x["draw_issue"], x["win_notes"], x["daily_pnl"]))
        L.append("- 累计净盈亏：%+d元（已结算%d轮，待结算%d轮）\n" % (s_s["net_pnl"], s_s["rounds"], s_s["pending_rounds"]))
        tr_s = rs.get("trend") or {}
        if tr_s:
            b_s = tr_s.get("bal", {})
            L.append("- 走势研判：热号 红球[%s]/蓝球[%s]；冷号 红球[%s]/蓝球[%s]\n" % (
                tr_s.get("hot_red", ""), tr_s.get("hot_blue", ""),
                tr_s.get("cold_red", ""), tr_s.get("cold_blue", "")))
            L.append("- 选号均衡：红球奇%d/偶%d、大%d/小%d；蓝球奇%d/偶%d、大%d/小%d\n" % (
                b_s.get("r_odd", 0), b_s.get("r_even", 0), b_s.get("r_big", 0), b_s.get("r_small", 0),
                b_s.get("b_odd", 0), b_s.get("b_even", 0), b_s.get("b_big", 0), b_s.get("b_small", 0)))
        _ns = rs.get("notes", [])
        if _ns:
            L.append("- 今日随机采样（押%s期，%d注）｜等同机选·无预测力【选号引擎 %s】：\n" % (rs.get("target"), len(_ns), SSQ_VERSION))
            for n in _ns:
                L.append("  - %s\n" % _fmt_ssq(n))

        L.append("\n## 七乐彩\n")
        if rq.get("yesterday_draw"):
            yq = rq["yesterday_draw"]
            L.append("- 昨日开奖：%s 基本号 %s 特别号 %s\n" % (
                yq["issue"], " ".join("%02d" % d for d in yq["reds"]),
                " ".join("%02d" % d for d in yq.get("blues", []))))
        else:
            L.append("- 昨日：无开奖（开奖日 周一/三/五）｜最新 %s 期\n" % rq.get("latest_issue"))
        for x in (rq.get("settled") or []):
            L.append("- 结算：%s期 → %d命中，日盈亏%+d元\n" % (x["draw_issue"], x["win_notes"], x["daily_pnl"]))
        L.append("- 累计净盈亏：%+d元（已结算%d轮，待结算%d轮）\n" % (s_q["net_pnl"], s_q["rounds"], s_q["pending_rounds"]))
        _nq = rq.get("notes", [])
        if _nq:
            L.append("- 今日随机采样（押%s期，%d注）｜等同机选·无预测力【选号引擎 %s】：\n" % (rq.get("target"), len(_nq), QLC_VERSION))
            for n in _nq:
                L.append("  - %s\n" % _fmt_qlc(n))

    L.append("\n## 福彩3D 合计\n" if ONLY_3D else "\n## 四品种合计\n")
    if ONLY_3D:
        L.append("- 福彩3D 累计净盈亏：**%+d元**\n" % s3["net_pnl"])
    else:
        L.append("- 累计净盈亏合计：**%+d元**（3D %+d / 大乐透 %+d / 双色球 %+d / 七乐彩 %+d）\n" % (
            total, s3["net_pnl"], s_d["net_pnl"], s_s["net_pnl"], s_q["net_pnl"]))

    # 数据新鲜度检查（只读，不改选号/结算）：显示四品种开奖数据是否落后开奖日历
    freshness = globals().get("LAST_FRESHNESS") or data_freshness.check_all(yesterday)
    L.append("\n## 数据新鲜度检查（只读）\n")
    L.append("> 口径：本地最新开奖日 vs 截至 %s 最近法定开奖日；落后1期容差、2期提醒、3期及以上告警，休市日不计开奖。\n" % yesterday)
    L.append("")
    L.append("| 品种 | 本地最新 | 应开至 | 落后 | 状态 |\n")
    L.append("|---|---|---|---|---|\n")
    for _g in _FRESH_KEYS:
        _fr = freshness.get(_g, {})
        _gap = _fr.get("gap")
        _gap_s = "—" if _gap is None else ("超前" if _gap < 0 else ("%d 期" % _gap))
        L.append("| %s | %s(%s) | %s | %s | %s |\n" % (
            _fr.get("name", _g), _fr.get("issue") or "—", _fr.get("local_day") or "—",
            _fr.get("expected_day") or "—", _gap_s, _fr.get("level", "—")))
    L.append("")
    for _g in _FRESH_KEYS:
        _fr = freshness.get(_g, {})
        if _fr.get("level") in ("WARN", "ERROR"):
            L.append("- ⚠️ %s：%s\n" % (_fr["name"], _fr["msg"]))

    L.append("\n---\n*生成时间 %s*\n" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    L.append("\n## 微信推送摘要\n\n```\n%s\n```\n" % wechat)
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(L)
    return path


def _monthly_pnl():
    """聚合上月三品种盈亏，返回 (ym, details)。"""
    today_d = date.today()
    first = today_d.replace(day=1)
    prev_month = first - timedelta(days=1)
    ym = prev_month.strftime("%Y-%m")

    # 福彩3D：按建仓日期归属月份
    pnl3 = bets3 = hits3 = 0
    try:
        with open(PL_FILE, encoding="utf-8") as f:
            pl = json.load(f)
        for rec in pl["records"]:
            if rec.get("date", "").startswith(ym) and rec.get("hits") is not None:
                pnl3 += rec.get("daily_pnl", 0) or 0
                bets3 += rec.get("notes", 0)
                hits3 += rec.get("hits", 0)
    except Exception:
        pass

    def _agg_state(path):
        pnl = rounds = 0
        try:
            with open(path, encoding="utf-8") as f:
                st = json.load(f)
            for rec in st.get("records", []):
                if rec.get("status") == "settled" and str(rec.get("draw_date", "")).startswith(ym):
                    pnl += rec.get("daily_pnl", 0) or 0
                    rounds += 1
        except Exception:
            pass
        return pnl, rounds

    pnl_d, r_d = _agg_state(os.path.join(ROOT, "data", "dlt_state.json"))
    pnl_s, r_s = _agg_state(os.path.join(ROOT, "data", "ssq_state.json"))
    pnl_q, r_q = _agg_state(os.path.join(ROOT, "data", "qlc_state.json"))
    return ym, {"3D": (pnl3, bets3, hits3), "dlt": (pnl_d, r_d),
                "ssq": (pnl_s, r_s), "qlc": (pnl_q, r_q)}


def write_monthly_report():
    ym, det = _monthly_pnl()
    path = os.path.join(REPORT_DIR, "%s-monthly.md" % ym)
    p3, b3, h3 = det["3D"]
    p_d, r_d = det["dlt"]
    p_s, r_s = det["ssq"]
    p_q, r_q = det["qlc"]
    total = p3 + p_d + p_s + p_q
    L = []
    L.append("# 彩票月度盈亏报告 %s\n" % ym)
    L.append("\n## 福彩3D\n")
    L.append("- 净盈亏：**%+d元**（%d注/%d命中）\n" % (p3, b3, h3))
    if ONLY_3D:
        pass  # 仅聚焦3D：月度报告只列福彩3D
    else:
        L.append("\n## 大乐透\n")
        L.append("- 净盈亏：**%+d元**（已结算%d轮）\n" % (p_d, r_d))
        L.append("\n## 双色球\n")
        L.append("- 净盈亏：**%+d元**（已结算%d轮）\n" % (p_s, r_s))
        L.append("\n## 七乐彩\n")
        L.append("- 净盈亏：**%+d元**（已结算%d轮）\n" % (p_q, r_q))
    L.append("\n## 福彩3D 合计\n" if ONLY_3D else "\n## 四品种合计\n")
    L.append("- 福彩3D 月度净盈亏：**%+d元**\n" % p3 if ONLY_3D else "- 月度净盈亏合计：**%+d元**\n" % total)
    L.append("\n---\n*本报告由每日复盘自动化于次月1号汇总生成。仅供学习研究，不构成投注建议。*\n")
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(L)
    return path, ym, total


def main():
    today, yesterday, r3, rd, rs, rq, rsz = build_summary()
    wechat = wechat_block(today, yesterday, r3, rd, rs, rq, rsz)
    report_path = write_unified_report(today, yesterday, r3, rd, rs, rq, rsz, wechat)
    print("\n" + "=" * 60)
    print(wechat)
    print("=" * 60)
    print("\n📄 统一报告：%s" % report_path)

    # 每月1号额外生成上月月度盈亏报告
    if date.today().day == 1:
        try:
            mpath, mym, mtotal = write_monthly_report()
            print("📅 月度盈亏报告：%s（%s 净盈亏 %+d元）" % (mpath, mym, mtotal))
        except Exception as e:
            print("⚠️ 月度报告生成失败：%s" % e)


if __name__ == "__main__":
    main()
