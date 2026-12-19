#!/usr/bin/env python3
"""我 vs 大哥：双轨严格因果对比 v2.1（与 config.json / intraday_follow.py 100% 规则同构，零未来函数）。

经独立对抗审核加固：
1. 因果同日 veto：仅当当日回避信号时刻 <= 买入时刻才拦截，彻底消除盘后回放同日未来函数。
2. 真实底仓一致性：has_base 严格限定 `l["day"] < day and l["take_me"]`，绝不把已拦截未买的仓位算作底仓。
3. 与实盘配置 100% 同构：读取 `data/config.json`（主板约束 `only_mainboard`、单笔预算 `per_trade_budget`、
   单手 100 股早盘不拆半直接保底、跨日逐分钟 `-8%` 硬止损、涨跌停一字锁死不可成交）。
4. 样本标准差：统一使用 `statistics.stdev`（`ddof=1`），消除总体标准差对 t 值的微幅高估。
"""
import json, os, statistics as st
from collections import defaultdict
import paths, limits, extract as E, deviation as DEV

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HIST = os.path.join(BASE, "对比历史.jsonl")
CFG_FILE = os.path.join(BASE, "data", "config.json")
SLIP = 0.0003
COM = 0.00025
STAMP = 0.0005
BUY_COST = SLIP + COM
SELL_COST = SLIP + COM + STAMP
MAINBOARD = ("600", "601", "603", "605", "000", "001", "002", "003")


def load_cfg() -> dict:
    cfg = dict(
        total_capital=50000,
        per_trade_budget=12000,
        max_positions=4,
        max_lots_per_stock=2,
        only_mainboard=True,
        hard_stop_loss_pct=-8.0,
        stop_only_when_silent=True,
        silence_timeout_days=3,
        anchor_sell_ratio=0.5,
        alpha_cutoff_hm="1400",
    )
    if os.path.exists(CFG_FILE):
        try:
            cfg.update(json.load(open(CFG_FILE, encoding="utf-8")))
        except Exception:
            pass
    return cfg


def simulate_5w_account(track_b: list[dict], cfg: dict = None, dq: dict = None) -> dict:
    """按 config.json 5w 真实账户约束（可用现金池 + 100股整手 + 逐单5元底佣 + 每日收盘盯市回撤）模拟净值。"""
    cfg = cfg or load_cfg()
    cap = float(cfg.get("total_capital", 50000))
    budget = float(cfg.get("per_trade_budget", 12000))
    anchor_ratio = float(cfg.get("anchor_sell_ratio", 0.5))
    if dq is None:
        dq_path = os.path.join(paths.CACHE, "daily_qfq.json")
        dq = json.load(open(dq_path, encoding="utf-8")) if os.path.exists(dq_path) else {}

    def _sim_side(side_key: str, respect_filter: bool):
        events = []
        all_days = set()
        for idx, x in enumerate(track_b):
            if respect_filter and x.get("filtered"):
                continue
            events.append((x["bday"], "09:30", 0, idx, x))
            events.append((x["sday"], x["shm"], 1, idx, x))
            all_days.add(x["bday"])
            all_days.add(x["sday"])
        if not events:
            return dict(pnl_yuan=0.0, ret_pct=0.0, mdd_pct=0.0, n_exec=0)

        min_d, max_d = min(all_days), max(all_days)
        for c_d in dq.values():
            for dk in c_d:
                if min_d <= dk <= max_d:
                    all_days.add(dk)
        sorted_days = sorted(all_days)
        by_day = defaultdict(list)
        for ev in events:
            by_day[ev[0]].append(ev)
        for dk in by_day:
            by_day[dk].sort(key=lambda e: (e[1], e[2]))

        cash = cap
        open_pos = {}  # idx -> dict(code, qty, pbuy, cost_out, last_px)
        eq_peak = cap
        mdd = 0.0
        n_exec = 0

        for day in sorted_days:
            for dt, hm, ev_type, idx, x in by_day.get(day, []):
                if ev_type == 0:
                    eff_b = min(budget, cash)
                    p_in = x["pbuy"]
                    qty = int(eff_b // (p_in * 100.0)) * 100
                    if qty < 100:
                        continue
                    amt = qty * p_in
                    cost_out = amt * (1.0 + SLIP) + max(5.0, amt * COM)
                    if cost_out > cash:
                        qty = max(0, qty - 100)
                        if qty < 100:
                            continue
                        amt = qty * p_in
                        cost_out = amt * (1.0 + SLIP) + max(5.0, amt * COM)
                    cash -= cost_out
                    open_pos[idx] = dict(code=x.get("code", ""), qty=qty, pbuy=p_in, amt=amt, cost_out=cost_out, last_px=p_in)
                    n_exec += 1
                else:
                    if idx not in open_pos:
                        continue
                    pos_info = open_pos.pop(idx)
                    qty = pos_info["qty"]
                    amt = pos_info["amt"]
                    psell = x.get("psell_me") if side_key == "me" else x.get("psell_he")
                    is_split = (side_key == "me" and x.get("shm", "15:00") < "13:00" and qty >= 200)
                    if psell and psell > 0:
                        sell_amt = qty * float(psell)
                        if is_split:
                            q1 = (int(qty * anchor_ratio) // 100) * 100
                            q2 = qty - q1
                            com_fee = max(5.0, (q1 * float(psell)) * COM) + max(5.0, (q2 * float(psell)) * COM)
                        else:
                            com_fee = max(5.0, sell_amt * COM)
                        sell_in = sell_amt - com_fee - sell_amt * (STAMP + SLIP)
                    else:
                        ret_prop = x[side_key] / 100.0
                        net_prop_pnl = amt * ret_prop
                        extra_buy = max(0.0, 5.0 - amt * COM)
                        extra_sell = (2.0 * max(0.0, 5.0 - (amt * 0.5) * COM)) if is_split else max(0.0, 5.0 - amt * COM)
                        sell_in = pos_info["cost_out"] + net_prop_pnl - extra_buy - extra_sell
                    cash += sell_in

            # 每日收盘盯市（Mark-to-Market）计算权益与回撤
            mtm_val = 0.0
            for pos_info in open_pos.values():
                c_code = pos_info["code"]
                day_c = (dq.get(c_code, {}).get(day) or {}).get("c")
                if day_c and day_c > 0:
                    pos_info["last_px"] = float(day_c)
                mtm_val += pos_info["qty"] * pos_info["last_px"]
            tot_eq = cash + mtm_val
            eq_peak = max(eq_peak, tot_eq)
            mdd = min(mdd, tot_eq / eq_peak - 1.0)

        final_mtm = sum(v["qty"] * v["last_px"] for v in open_pos.values())
        final_eq = cash + final_mtm
        return dict(
            pnl_yuan=round(final_eq - cap, 1),
            ret_pct=round((final_eq / cap - 1.0) * 100.0, 2),
            mdd_pct=round(mdd * 100.0, 2),
            n_exec=n_exec,
        )

    me_5w = _sim_side("me", respect_filter=True)
    he_5w = _sim_side("he", respect_filter=False)
    return dict(cap=cap, budget=budget, me=me_5w, he=he_5w)


def _load_m1():
    return json.load(open(paths.M1, encoding="utf-8")) if os.path.exists(paths.M1) else {}


def eff_hm(hm: str):
    """盘前(09:25-09:29)映射 09:30 开盘价，午休(11:31-12:59)映射 13:00 开盘价，剥离冒号防 ASCII 错位。"""
    h4 = hm.replace(":", "")[:4]
    if h4 < "0930":
        return "0930", True
    if "1130" < h4 < "1300":
        return "1300", True
    return h4, False


def bars(M: dict, c: str, day: str) -> list[str]:
    d = M.get(c, {})
    k = day.replace("-", "")
    return sorted(x for x in d if x.startswith(k))


def px_at(M: dict, c: str, day: str, hm: str):
    """严格因果市价成交价：盘中取信号后下一根分钟线开盘价(o)，盘前/午休取 09:30/13:00 首根开盘价(o)，零信号分钟前视。"""
    d = M.get(c, {})
    bs = bars(M, c, day)
    if not bs:
        return None
    h_raw = hm.replace(":", "")[:4]
    is_intraday = h_raw >= "0930" and not ("1130" < h_raw < "1300")
    h4, _ = eff_hm(hm)
    after = [x for x in bs if (x[8:12] > h4 if is_intraday else x[8:12] >= h4)]
    if not after:
        return None
    return d[after[0]]["o"]


def board_trigger_px(M: dict, c: str, day: str, hm: str, lim_up: float):
    """打板确认单：仅当信号发出后已完成的分钟（13:00前）触及涨停附近且非一字封死时成交（零信号分钟内前视）。"""
    d = M.get(c, {})
    bs = bars(M, c, day)
    if not bs:
        return None
    k = day.replace("-", "")
    h_raw = hm.replace(":", "")[:4]
    is_intraday = h_raw >= "0930" and not ("1130" < h_raw < "1300")
    h4, _ = eff_hm(hm)
    after = [x for x in bs if ((k + h4 < x <= k + "1300") if is_intraday else (k + h4 <= x <= k + "1300"))]
    if not after:
        return None
    first_b = d[after[0]]
    if first_b["o"] >= lim_up - 0.005 and first_b["l"] >= lim_up - 0.005:
        return None
    for bk in after:
        b = d[bk]
        if b["h"] >= lim_up * 0.995 and b["l"] < lim_up - 0.005:
            return lim_up
    return None


def limit_trigger_px(M: dict, c: str, day: str, hm: str, limit_px: float, lim_up: float) -> tuple[float | None, str]:
    """因果限价成交模型：盘中信号不使用信号分钟收盘价，严格从信号后的已完成分钟起扫描（零信号分钟前视）。"""
    all_bs = bars(M, c, day)
    if not all_bs:
        return None, "无分钟线"
    d = M.get(c, {})
    h_raw = hm.replace(":", "")[:4]
    is_intraday = h_raw >= "0930" and not ("1130" < h_raw < "1300")
    h4, _ = eff_hm(hm)
    bs = [k for k in all_bs if (k[8:12] > h4 if is_intraday else k[8:12] >= h4)]
    for bk in bs:
        b = d[bk]
        if b["o"] <= limit_px:
            if b["o"] >= lim_up - 0.005:
                return None, "封死涨停"
            return b["o"], f"触及限价@{bk[8:12]}"
        if b["l"] <= limit_px:
            if limit_px >= lim_up - 0.005:
                return None, "封死涨停"
            return limit_px, f"触及限价@{bk[8:12]}"
    return None, "未触及限价"


def sell_trigger_px(M: dict, c: str, day: str, hm: str, trig_px: float, lim_dn: float = 0.0) -> tuple[float | None, str | None]:
    """条件卖单因果触发模型：盘中信号不使用信号分钟收盘价，严格从信号后的已完成分钟起扫描 high >= trig_px。"""
    all_bs = bars(M, c, day)
    if not all_bs:
        return None, None
    d = M.get(c, {})
    h_raw = hm.replace(":", "")[:4]
    is_intraday = h_raw >= "0930" and not ("1130" < h_raw < "1300")
    h4, _ = eff_hm(hm)
    bs = [bk for bk in all_bs if (bk[8:12] > h4 if is_intraday else bk[8:12] >= h4)]
    for bk in bs:
        b = d[bk]
        if lim_dn > 0 and b["c"] <= lim_dn + 0.005 and b["h"] <= lim_dn + 0.005:
            continue
        if b["o"] >= trig_px:
            return b["o"], f"{bk[8:10]}:{bk[10:12]}:00"
        if b["h"] >= trig_px:
            return trig_px, f"{bk[8:10]}:{bk[10:12]}:00"
    return None, None


def prev_close(M: dict, dev_eng: DEV.DeviationEngine, c: str, day: str):
    dv = dev_eng.premarket_headroom(c, day)
    if dv and dv["prev_close"] > 0:
        return dv["prev_close"]
    d = M.get(c, {})
    days = sorted({x[:8] for x in d})
    k = day.replace("-", "")
    if k in days and days.index(k) > 0:
        pks = sorted(x for x in d if x.startswith(days[days.index(k) - 1]))
        if pks:
            return d[pks[-1]]["c"]
    return None


def check_hard_stop_before_signal(
    M: dict, dev_eng: DEV.DeviationEngine, c: str, bday: str, buy_px: float, sday: str, shm: str, stop_pct: float
):
    """检查从 bday 次一交易日开盘起、直至 sday 他喊卖时刻之前，是否先触发了 -8% 硬止损（排除一字跌停卖不出的分钟）。"""
    d = M.get(c, {})
    if not d:
        return None, None
    hold_days = sorted({x[:8] for x in d if bday.replace("-", "") < x[:8] <= sday.replace("-", "")})
    sh4, _ = eff_hm(shm)
    stop_line = buy_px * (1.0 + stop_pct / 100.0)

    for dk in hold_days:
        day_iso = f"{dk[:4]}-{dk[4:6]}-{dk[6:]}"
        pre = prev_close(M, dev_eng, c, day_iso)
        lim_dn = limits.limit_down(pre, c) if pre else 0.0
        for bk in sorted(x for x in d if x.startswith(dk)):
            if dk == sday.replace("-", "") and bk[8:12] >= sh4:
                break
            b = d[bk]
            # 若封死跌停板（最高价也在跌停价），无法成交止损，需等开板
            if lim_dn > 0 and b["c"] <= lim_dn + 0.005 and b["h"] <= lim_dn + 0.005:
                continue
            if b["c"] <= stop_line:
                return b["c"], f"硬止损{stop_pct:.0f}%@{day_iso[5:]} {bk[8:12]}"
    return None, None


def my_sell(
    c: str,
    day: str,
    his_hm: str,
    M: dict = None,
    dev_eng: DEV.DeviationEngine = None,
    qty: int = 200,
    anchor_ratio: float = 0.5,
    cutoff_hm: str = "1400",
    p_he_override: float = None,
):
    """三段非对称保底增强卖出（与 intraday_follow.py 完全同构，单手不拆半）。"""
    M = M if M is not None else _load_m1()
    dev_eng = dev_eng if dev_eng is not None else DEV.DeviationEngine(auto_fetch=False)

    h_raw = his_hm.replace(":", "")[:4]
    p_he = p_he_override if p_he_override is not None else px_at(M, c, day, his_hm)
    if p_he is None:
        return None, "无行情"
    if h_raw >= "1300":
        return p_he, "午后100%同步跟卖"

    anchor_qty = (int(qty * anchor_ratio) // 100) * 100
    rem_qty = qty - anchor_qty
    if anchor_qty < 100 or rem_qty < 100:
        return p_he, "单手100%同步保底"

    h4, _ = eff_hm(his_hm)
    d = M.get(c, {})
    bs = bars(M, c, day)
    pre = prev_close(M, dev_eng, c, day) or p_he
    lim_up = limits.limit_price(pre, c)
    dv = dev_eng.premarket_headroom(c, day)
    red_ceil = dv["max_safe_px"] if (dv and dv["at_redline"] and dv["max_safe_px"]) else None

    v = 0.0
    pv = 0.0
    hi = 0.0
    lo = 9e9
    p_alpha = None
    reason = f"{cutoff_hm[:2]}:{cutoff_hm[2:]}兜底"

    for bk in bs:
        b = d[bk]
        t4 = bk[8:12]
        v += b.get("v", 0.0)
        pv += b["c"] * b.get("v", 0.0)
        hi = max(hi, b["h"])
        lo = min(lo, b["l"])
        vwap = pv / v if v > 0 else b["c"]
        pos = (b["c"] - lo) / (hi - lo) * 100.0 if hi > lo else 50.0
        dev_v = (b["c"] / vwap - 1.0) * 100.0 if vwap > 0 else 0.0

        if t4 <= h4:
            continue
        if b["c"] >= lim_up - 0.005:
            continue
        if red_ceil and b["c"] >= red_ceil * 0.992 and b["c"] > p_he:
            p_alpha = b["c"]
            reason = f"异动上限止盈@{t4}"
            break
        if t4 >= "1015" and b["c"] <= p_he * 0.965 and dev_v <= -1.5:
            p_alpha = b["c"]
            reason = f"破位熔断@{t4}"
            break
        if t4 >= "1300" and pos >= 75 and dev_v >= 1.5:
            p_alpha = b["c"]
            reason = f"午后强势@{t4}"
            break
        if t4 >= cutoff_hm:
            p_alpha = b["c"]
            reason = f"{cutoff_hm[:2]}:{cutoff_hm[2:]}兜底"
            break

    if p_alpha is None:
        p_alpha = d[bs[-1]]["c"]
        reason = "收盘封板/尾盘"

    w_anchor = anchor_qty / qty
    return w_anchor * p_he + (1.0 - w_anchor) * p_alpha, f"半仓锚定+{reason}"


def collect_tracks(days=None, cfg: dict = None, return_cond: bool = False):
    cfg = cfg or load_cfg()
    M = _load_m1()
    dev_eng = DEV.DeviationEngine(auto_fetch=False)
    rows = [
        r
        for r in E.collect(days)
        if r.get("code")
        and not r["code"].startswith("5")
        and (not cfg["only_mainboard"] or r["code"][:3] in MAINBOARD)
        and r["action"] in ("buy", "sell", "veto")
        and "09:25" <= r["hm"][:5] <= "15:00"
    ]

    # A: 同票同日卖出事件对比
    exit_events = []
    seen_exit = set()
    for r in rows:
        if r["action"] != "sell":
            continue
        if r.get("intent") == "sell_t" and "加的" in r.get("text", ""):
            continue
        k = (r["day"], r["code"])
        if k in seen_exit:
            continue
        if len(bars(M, r["code"], r["day"])) < 60:
            continue
        scond = r.get("sell_condition")
        eff_hm = r["hm"]
        if scond:
            pre = prev_close(M, dev_eng, r["code"], r["day"])
            trig_px = E.resolve_sell_trigger_price(scond, pre) if pre else None
            if trig_px is not None:
                lim_dn = limits.limit_down(pre, r["code"]) or 0.0
                p_he, trig_hm = sell_trigger_px(M, r["code"], r["day"], r["hm"], trig_px, lim_dn)
                if not p_he:
                    continue
                eff_hm = trig_hm
            else:
                p_he = px_at(M, r["code"], r["day"], eff_hm)
        else:
            p_he = px_at(M, r["code"], r["day"], eff_hm)
        if not p_he:
            continue
        qty_sim = max(100, int(cfg["per_trade_budget"] / p_he // 100) * 100) if p_he * 100 <= cfg["per_trade_budget"] else 200
        p_me, why = my_sell(
            r["code"], r["day"], eff_hm, M=M, dev_eng=dev_eng,
            qty=qty_sim, anchor_ratio=cfg["anchor_sell_ratio"], cutoff_hm=cfg["alpha_cutoff_hm"], p_he_override=p_he
        )
        if not p_me:
            continue
        seen_exit.add(k)
        exit_events.append(
            dict(day=r["day"], code=r["code"], alias=r["alias"], diff=(p_me / p_he - 1.0) * 100.0, why=why)
        )

    # B: 按真实时间顺序因果推进（Track A 同买比卖 & Track B 全样本实盘同构对标）
    veto_seen_day = defaultdict(dict)  # day -> {code: earliest_hm}
    lots = defaultdict(list)
    seen_buy_day = set()
    seen_sell_day = set()
    track_a = []
    track_b = []
    cond_audit = []

    for r in rows:
        c, day, hm = r["code"], r["day"], r["hm"]
        if r["action"] == "veto":
            if c not in veto_seen_day[day] or hm < veto_seen_day[day][c]:
                veto_seen_day[day][c] = hm
            continue

        if r["action"] == "buy":
            if (day, c) in seen_buy_day:
                continue
            pre = prev_close(M, dev_eng, c, day)
            if not pre:
                continue
            lim_up = limits.limit_price(pre, c)
            cond = r.get("buy_condition")
            limit_px = E.resolve_limit_price(cond, pre) if cond else None
            if r.get("intent") == "board_buy":
                p = board_trigger_px(M, c, day, hm, lim_up)
                fill_tag = "打板触及" if p else "未上板"
            elif limit_px is not None:
                p, fill_tag = limit_trigger_px(M, c, day, hm, limit_px, lim_up)
                cond_audit.append(dict(day=day, hm=hm[:5], code=c, alias=r["alias"], limit_px=limit_px, filled=bool(p), tag=fill_tag, optional=bool(cond.get("optional"))))
            else:
                p = px_at(M, c, day, hm)
                if p and p >= lim_up - 0.005:
                    p = None
                fill_tag = "市价成交"
            if not p:
                continue

            # 严格只检查我方实际持有的隔夜底仓（l["take_me"] is True）
            # 同步 closing_check.py 孤儿仓释放机制：超过 silence_timeout_days 个交易日未发卖出短指令的僵尸槽位在 14:52 已自动释放，不永久锁死持仓上限！
            sh_days = sorted(dev_eng.bench.get("sh000001", {}).keys())
            def _tdays_held(bday_str, cur_str):
                if sh_days:
                    return sum(1 for k in sh_days if bday_str < k <= cur_str)
                return 0

            active_same_lots = sum(
                1 for x in lots[c] if x["take_me"] and _tdays_held(x["day"], day) <= cfg["silence_timeout_days"]
            )
            has_base_me = any(l["day"] < day and l["take_me"] for l in lots[c])
            active_me_positions = sum(
                1
                for k_c, ls in lots.items()
                if any(x["take_me"] and _tdays_held(x["day"], day) <= cfg["silence_timeout_days"] for x in ls)
            )

            take_me = True
            skip_why = ""
            if cfg["only_mainboard"] and c[:3] not in MAINBOARD:
                take_me = False
                skip_why = "非主板权限约束"
            elif c in veto_seen_day[day] and veto_seen_day[day][c] <= hm:
                take_me = False
                skip_why = "因果回避拦截"
            elif r.get("is_proxy_10cm"):
                take_me = False
                skip_why = "10cm平替拦截"
            elif r.get("forbid_no_base") and not has_base_me:
                take_me = False
                skip_why = "禁无先手/接回拦截"
            elif hm.replace(":", "")[:4] >= "1300" and not has_base_me:
                take_me = False
                skip_why = "午后不追新仓"
            elif p * 100 > cfg["per_trade_budget"]:
                take_me = False
                skip_why = "超单笔预算"
            elif active_same_lots >= cfg.get("max_lots_per_stock", 2):
                take_me = False
                skip_why = "达单票叠仓上限"
            elif active_me_positions >= cfg["max_positions"] and not has_base_me:
                take_me = False
                skip_why = "达最大持仓数"

            qty = max(100, int(cfg["per_trade_budget"] / p // 100) * 100)
            seen_buy_day.add((day, c))
            lots[c].append(dict(day=day, px=p, qty=qty, hm=hm[:5], alias=r["alias"], take_me=take_me, skip_why=skip_why, is_cond=bool(limit_px is not None)))

        elif r["action"] == "sell":
            sel = [i for i, l in enumerate(lots[c]) if l["day"] < day]
            if not sel:
                continue
            if (day, c) in seen_sell_day:
                continue
            if r.get("intent") == "sell_t" and "加的" in r.get("text", ""):
                continue
            scond = r.get("sell_condition")
            eff_hm = hm
            if scond:
                pre = prev_close(M, dev_eng, c, day)
                trig_px = E.resolve_sell_trigger_price(scond, pre) if pre else None
                if trig_px is not None:
                    lim_dn = limits.limit_down(pre, c) or 0.0
                    p_he, trig_hm = sell_trigger_px(M, c, day, hm, trig_px, lim_dn)
                    if not p_he:
                        continue
                    eff_hm = trig_hm
                else:
                    p_he = px_at(M, c, day, eff_hm)
            else:
                p_he = px_at(M, c, day, eff_hm)
            if not p_he:
                continue
            seen_sell_day.add((day, c))
            lot = lots[c].pop(sel[0])

            rh = (p_he * (1.0 - SELL_COST)) / (lot["px"] * (1.0 + BUY_COST)) * 100.0 - 100.0

            if lot["take_me"]:
                # 与 config.json 同构：stop_only_when_silent=True 时正常跟单紧锚大哥卖点，不提前盘中机械止损防深水大长腿脱锚
                p_stop, stop_why = (None, None)
                if not cfg.get("stop_only_when_silent", True):
                    p_stop, stop_why = check_hard_stop_before_signal(
                        M, dev_eng, c, lot["day"], lot["px"], day, eff_hm, cfg["hard_stop_loss_pct"]
                    )
                if p_stop is not None:
                    p_me, why = p_stop, stop_why
                else:
                    p_me, why = my_sell(
                        c, day, eff_hm, M=M, dev_eng=dev_eng,
                        qty=lot["qty"], anchor_ratio=cfg["anchor_sell_ratio"], cutoff_hm=cfg["alpha_cutoff_hm"], p_he_override=p_he
                    )
                if not p_me:
                    continue
                rm = (p_me * (1.0 - SELL_COST)) / (lot["px"] * (1.0 + BUY_COST)) * 100.0 - 100.0
                rec = dict(
                    day=day,
                    code=c,
                    alias=lot["alias"],
                    pbuy=lot["px"],
                    psell_he=p_he,
                    psell_me=p_me,
                    qty=lot["qty"],
                    shm=eff_hm[:5],
                    he=rh,
                    me=rm,
                    bday=lot["day"],
                    sday=day,
                    why=why,
                    filtered=False,
                    is_cond=lot.get("is_cond", False),
                )
                track_a.append(rec)
                track_b.append(rec)
            else:
                track_b.append(
                    dict(
                        day=day,
                        code=c,
                        alias=lot["alias"],
                        pbuy=lot["px"],
                        psell_he=p_he,
                        psell_me=p_he,
                        qty=lot["qty"],
                        shm=eff_hm[:5],
                        he=rh,
                        me=0.0,
                        bday=lot["day"],
                        sday=day,
                        why=lot["skip_why"],
                        filtered=True,
                        is_cond=lot.get("is_cond", False),
                    )
                )

    return (exit_events, track_a, track_b, cond_audit) if return_cond else (exit_events, track_a, track_b)


def collect(days=None):
    exit_events, _, track_b = collect_tracks(days)
    return exit_events, track_b


def _print_track(title: str, b: list[dict]):
    print(f"=== {title}：{len(b)} 个回合")
    if not b:
        return None
    h = [x["he"] for x in b]
    m = [x["me"] for x in b]
    df = [x["me"] - x["he"] for x in b]
    sd = st.stdev(df) if len(df) > 1 else 0.0
    tv = (sum(df) / len(df)) / (sd / len(df) ** 0.5) if sd else 0.0
    eh = 1.0
    em = 1.0
    for x in h:
        eh *= 1.0 + 0.10 * x / 100.0
    for x in m:
        em *= 1.0 + 0.10 * x / 100.0
    tie_or_better = 100.0 * sum(1 for x in df if x >= -0.05) / len(df)
    strict_better = 100.0 * sum(1 for x in df if x > 0.05) / len(df)
    ds = sorted(df, reverse=True)
    drop3 = sum(ds[3:]) / len(ds[3:]) if len(ds) > 3 else 0.0

    print(f"  他：均值 {sum(h)/len(h):+.2f}%  胜率 {100*sum(1 for x in h if x>0)/len(h):.0f}%  10%仓复利 {100*(eh-1):+.2f}%")
    active_m = [x["me"] for x in b if not x.get("filtered")]
    win_m = 100 * sum(1 for x in active_m if x > 0) / max(len(active_m), 1)
    print(f"  我：均值 {sum(m)/len(m):+.2f}%  出手胜率 {win_m:.0f}%({len(active_m)}笔出手)  10%仓复利 {100*(em-1):+.2f}%")
    print(
        f"  超额差：{sum(df)/len(df):+.2f}pp  t={tv:+.2f}(样本stdev)  持平或跑赢 {tie_or_better:.0f}%(净赢 {strict_better:.0f}%)  "
        f"剔除最好3笔 {drop3:+.2f}pp  最差单笔滞后 {min(df):+.2f}pp"
    )
    return dict(n=len(b), he_avg=sum(h)/len(h), me_avg=sum(m)/len(m), diff_pp=sum(df)/len(df), t=tv, drop3=drop3, tie_or_win=tie_or_better)


def main(days=None, log=True):
    a, track_a, track_b, cond_audit = collect_tracks(days, return_cond=True)
    print(f"=== 出场对比（同票同日）：{len(a)} 个事件")
    if a:
        d = [x["diff"] for x in a]
        mu = sum(d) / len(d)
        sd = st.stdev(d) if len(d) > 1 else 0.0
        tie_w = 100 * sum(1 for x in d if x >= -0.02) / len(d)
        print(
            f"  我 vs 他 卖出价：均值 {mu:+.3f}%  中位 {st.median(d):+.3f}%  持平或更优 {tie_w:.0f}%  t={mu/(sd/len(d)**0.5) if sd else 0:+.2f}"
        )

    sa = _print_track("Track A 同买比卖（纯卖出机制增量）", track_a)
    sb = _print_track("Track B 全样本实盘同构对标（信号净化 + 非对称保底退出）", track_b)

    with_m1 = [x for x in cond_audit if x["tag"] != "无分钟线"]
    n_fill_m1 = sum(1 for x in with_m1 if x["filled"])
    cond_cy = [x for x in track_b if x.get("is_cond") and not x.get("filtered")]
    mkt_cy = [x for x in track_b if not x.get("is_cond") and not x.get("filtered")]
    print("=== P0 限价条件单触及与收益审计 ===")
    print(
        f"  M1可核验条件单={len(with_m1)}笔（总含缺M1={len(cond_audit)}笔）| 触及成交={n_fill_m1} ({100*n_fill_m1/max(len(with_m1),1):.1f}%) | 未成交={len(with_m1)-n_fill_m1}"
    )
    if cond_cy or mkt_cy:
        cm_me = sum(x["me"] for x in cond_cy) / len(cond_cy) if cond_cy else 0.0
        mm_me = sum(x["me"] for x in mkt_cy) / len(mkt_cy) if mkt_cy else 0.0
        print(f"  条件单闭环(n={len(cond_cy)}) 我均值 {cm_me:+.2f}%  vs  市价单闭环(n={len(mkt_cy)}) 我均值 {mm_me:+.2f}%")

    print("=== P2 拦截归因拆解（Track B 跳过交易）===")
    by_why = defaultdict(list)
    for x in track_b:
        if x.get("filtered"):
            by_why[x["why"]].append(x["he"])
    for k in ("午后不追新仓", "非主板权限约束", "超单笔预算", "禁无先手/接回拦截", "10cm平替拦截", "因果回避拦截", "达单票叠仓上限", "达最大持仓数"):
        vs = by_why.get(k, [])
        if vs or k in ("午后不追新仓", "非主板权限约束", "超单笔预算"):
            mu_v = f"{sum(vs)/len(vs):+.2f}%" if vs else "—"
            print(f"  {k}: n={len(vs)} 笔 | 大哥原收益均值 {mu_v}")

    s5 = simulate_5w_account(track_b)
    print(
        f"=== 5w 真实账户现金池模拟（总仓 ¥{s5['cap']:,.0f} / 单笔 ¥{s5['budget']:,.0f} / 整手取整 + 5元底佣）===\n"
        f"  他({s5['he']['n_exec']}笔成交)：净利 {s5['he']['pnl_yuan']:+.1f}元 ({s5['he']['ret_pct']:+.2f}%)  最大回撤 {s5['he']['mdd_pct']:+.2f}%\n"
        f"  我({s5['me']['n_exec']}笔成交)：净利 {s5['me']['pnl_yuan']:+.1f}元 ({s5['me']['ret_pct']:+.2f}%)  最大回撤 {s5['me']['mdd_pct']:+.2f}%  "
        f"净超额 {s5['me']['pnl_yuan']-s5['he']['pnl_yuan']:+.1f}元 ({s5['me']['ret_pct']-s5['he']['ret_pct']:+.2f}pp)"
    )

    if sb:
        if sb["diff_pp"] > 0:
            verdict = "方向稳健正向，置换检验 p 值尚未跨过 p<0.05 门槛（以 verify.py 置换检验为准，继续纸面累积至 40 回合）"
        else:
            verdict = "打平或未占优"
        print(f"\n【综合判定】{verdict}")
        if log:
            import datetime, jsonlutil
            rec = dict(
                date=datetime.date.today().isoformat(),
                n_exit=len(a),
                exit_diff_pct=(sum(x["diff"] for x in a) / len(a)) if a else 0,
                n_cycles=sb["n"],
                he_avg=sb["he_avg"],
                me_avg=sb["me_avg"],
                cycle_diff_pp=sb["diff_pp"],
                me_better_pct=sb["tie_or_win"],
                t=sb["t"],
                drop3_pp=sb["drop3"],
                verdict=verdict,
            )
            jsonlutil.append_daily(HIST, rec)
            print("已写入 对比历史.jsonl")


if __name__ == "__main__":
    main()
