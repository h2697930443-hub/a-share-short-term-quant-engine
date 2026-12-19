#!/usr/bin/env python3
"""沪深交易所严重异动偏离值（10日100% / 30日200%）与绕异动识别引擎。

核心实盘验证基准：
- 上证主板(60xxxx)对标 sh000001（如 2026-10-29 大业股份 10日偏离 +99.96%，次日压制 9.8%）
- 深证主板(00xxxx)对标 sz399107 深证A指（如 2026-11-25 华东重机尾盘因深指跳水达 +100.02% 触发严重异动；
  2026-11-26 真视通盘前剩余空间 +8.3%）
- 创业板(30xxxx)对标 sz399102 创业板综（回退 sz399006）
- 科创板(688xxx)对标 sh000688 科创50（回退 sh000001）

严格遵守无未来函数原则：
- premarket_headroom(code, day): 仅使用 < day 的历史收盘价计算 T 日允许的最大不触发异动涨幅；
  支持传入 idx_live_pct（当日实时指数涨跌幅%）动态耦合盘中/尾盘竞价生死线。
- postclose_deviation(code, day): 计算截至 day 收盘已实现的 10日/30日最大偏离值（用于复盘核验是否已触发）。
"""
import json, os, time, urllib.request
import paths
import limits

BENCH_CACHE = os.path.join(paths.CACHE, "index_bench.json")
DQ_CACHE = os.path.join(paths.CACHE, "daily_qfq.json")
DC_CACHE = os.path.join(paths.CACHE, "daily_cache.json")

PROXY = {"http": "http://127.0.0.1:PORT", "https": "http://127.0.0.1:PORT"}


def _opener(use_proxy=True):
    if use_proxy:
        op = urllib.request.build_opener(urllib.request.ProxyHandler(PROXY))
    else:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    op.addheaders = [("User-Agent", "Mozilla/5.0")]
    return op


def _fetch_qq_kline(sym, count=160):
    u = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{count},qfq"
    for use_p in (False, True):
        try:
            raw = _opener(use_p).open(u, timeout=8).read().decode("utf-8", "ignore")
            dd = json.loads(raw)["data"][sym]
            rows = dd.get("qfqday") or dd.get("day") or []
            out = {}
            for r in rows:
                if len(r) >= 5:
                    out[r[0]] = dict(o=float(r[1]), c=float(r[2]), h=float(r[3]), l=float(r[4]))
            if out:
                return out
        except Exception:
            continue
    return {}


def _ordinary_dev_threshold(code: str) -> float:
    """沪深交易规则 5.4.2 条：连续3个交易日内收盘涨幅偏离值阈值（双创 30%，主板 20%）。"""
    if code.startswith(("300", "301", "688")):
        return 0.30
    return 0.20


def _scan_ordinary_triggers(ks: list[str], sd: dict, bd: dict, ord_thresh: float, start_idx: int = 0) -> tuple[list[int], int]:
    """扫描序列中触发普通异动（5.4.2 条：连续3个交易日内涨幅偏离值累计达 20%/30%）的下标列表及最新重置锚点。
    每次触发普通异动公告后，下一轮普通异动从触发日收盘重新起算。
    """
    trig_indices = []
    anchor = max(0, start_idx)
    for idx_t in range(max(1, anchor + 1), len(ks)):
        p_t = sd[ks[idx_t]]["c"]
        i_t = bd[ks[idx_t]]["c"]
        lo_b = max(anchor, idx_t - 3)
        hit = False
        for b_pos in range(lo_b, idx_t):
            dv = (p_t / sd[ks[b_pos]]["c"] - 1.0) - (i_t / bd[ks[b_pos]]["c"] - 1.0)
            if dv >= ord_thresh - 1e-9:
                hit = True
                break
        if hit:
            trig_indices.append(idx_t)
            anchor = idx_t
    return trig_indices, anchor


BENCH_MAP = {
    "sh_main": "sh000001",
    "star": "sh000688",
    "sz_main": "sz399107",
    "chinext": "sz399102",
}


def bench_symbol_for(code: str) -> str:
    if code.startswith("688"):
        return "sh000688"
    if code.startswith("6"):
        return "sh000001"
    if code.startswith(("300", "301")):
        return "sz399102"
    return "sz399107"


def load_benchmarks(refresh=False) -> dict:
    bench = {}
    if os.path.exists(BENCH_CACHE) and not refresh:
        try:
            bench = json.load(open(BENCH_CACHE))
        except Exception:
            bench = {}
    need = ["sh000001", "sh000688", "sz399107", "sz399102", "sz399006"]
    dirty = False
    for sym in need:
        if sym not in bench or len(bench[sym]) < 60 or refresh:
            got = _fetch_qq_kline(sym, count=280)
            if got:
                bench[sym] = got
                dirty = True
    if dirty and bench:
        tmp = BENCH_CACHE + ".tmp"
        json.dump(bench, open(tmp, "w"))
        os.replace(tmp, BENCH_CACHE)
    return bench


class DeviationEngine:
    def __init__(self, stock_daily: dict = None, bench_daily: dict = None, auto_fetch: bool = True):
        if stock_daily is None:
            stock_daily = {}
            for p in (DQ_CACHE, DC_CACHE):
                if os.path.exists(p):
                    try:
                        d = json.load(open(p))
                        for k, v in d.items():
                            if isinstance(v, dict):
                                stock_daily.setdefault(k, {}).update(v)
                    except Exception:
                        pass
        self.stocks = stock_daily
        self.bench = bench_daily if bench_daily is not None else load_benchmarks(refresh=False)
        self.auto_fetch = auto_fetch

    def ensure_stock(self, code: str, up_to_day: str = None):
        d = self.stocks.get(code, {})
        need_fetch = (len(d) < 35) or (up_to_day and d and max(d) < up_to_day)
        if need_fetch and self.auto_fetch:
            sym = ("sh" if code[0] in "56" else "sz") + code
            got = _fetch_qq_kline(sym, count=80)
            if got:
                merged = dict(d)
                merged.update(got)
                self.stocks[code] = merged
        return self.stocks.get(code, {})

    def save_daily_cache(self, codes: list[str] = None):
        dc = json.load(open(DC_CACHE)) if os.path.exists(DC_CACHE) else {}
        for c in (codes or list(self.stocks.keys())):
            if c in self.stocks and self.stocks[c]:
                # 只存近 90 天保持 daily_cache 轻量快速
                ks = sorted(self.stocks[c].keys())[-90:]
                dc[c] = {k: self.stocks[c][k] for k in ks}
        tmp = DC_CACHE + ".tmp"
        json.dump(dc, open(tmp, "w"))
        os.replace(tmp, DC_CACHE)

    def ensure_bench(self, bsym: str, up_to_day: str = None):
        b = self.bench.get(bsym, {})
        if (not b or (up_to_day and max(b) < up_to_day)) and self.auto_fetch:
            got = _fetch_qq_kline(bsym, count=280)
            if got:
                self.bench[bsym] = got
                tmp = BENCH_CACHE + ".tmp"
                json.dump(self.bench, open(tmp, "w"))
                os.replace(tmp, BENCH_CACHE)
        return self.bench.get(bsym, {})

    def postclose_deviation(self, code: str, day: str) -> dict | None:
        """计算截至 day 收盘已实现的滚动偏离值（仅用 <= day 数据）。"""
        sd = self.ensure_stock(code, day)
        bsym = bench_symbol_for(code)
        bd = self.ensure_bench(bsym, day)
        if not bd and bsym == "sz399102":
            bd = self.ensure_bench("sz399006", day)
        if not bd and bsym == "sh000688":
            bd = self.ensure_bench("sh000001", day)
        ks = sorted(k for k in sd if k <= day and k in bd)
        if len(ks) < 2 or ks[-1] != day:
            return None

        p_now = sd[day]["c"]
        i_now = bd[day]["c"]

        max10 = -999.0
        base10 = None
        for w in range(1, min(10, len(ks) - 1) + 1):
            bday = ks[-1 - w]
            dev = (p_now / sd[bday]["c"] - 1.0 - (i_now / bd[bday]["c"] - 1.0)) * 100.0
            if dev > max10:
                max10 = dev
                base10 = (w, bday)

        max30 = -999.0
        base30 = None
        for w in range(1, min(30, len(ks) - 1) + 1):
            bday = ks[-1 - w]
            dev = (p_now / sd[bday]["c"] - 1.0 - (i_now / bd[bday]["c"] - 1.0)) * 100.0
            if dev > max30:
                max30 = dev
                base30 = (w, bday)

        ord_th = _ordinary_dev_threshold(code)
        ord_trigs, _ = _scan_ordinary_triggers(ks, sd, bd, ord_th, start_idx=max(0, len(ks) - 18))
        ord_10d = sum(1 for i in ord_trigs if i >= len(ks) - 10)

        return dict(
            code=code,
            day=day,
            bench=bsym,
            max_dev_10d=round(max10, 2),
            win_10d=base10,
            max_dev_30d=round(max30, 2),
            win_30d=base30,
            ord_trig_10d=ord_10d,
            triggered_100=(max10 >= 100.0),
            triggered_200=(max30 >= 200.0),
            triggered_4x_ord=(ord_10d >= 4),
        )

    def premarket_headroom(self, code: str, day: str, idx_live_pct: float = 0.0) -> dict | None:
        """无未来函数：站在 day 盘前/盘中，仅基于 < day 的历史收盘价 + 当日预期/实时指数涨幅 idx_live_pct(%)，
        计算今天不触发 10日100% 与 30日200% 严重异动的最大安全价格与剩余涨幅空间(%)。
        注意：若过去9天内已触发过一次100%严重异动，交易所会重置10日异动起算点，此处同时返回原始滚动空间与重置后空间。
        """
        sd = self.ensure_stock(code)
        bsym = bench_symbol_for(code)
        bd = self.ensure_bench(bsym)
        if not bd and bsym == "sz399102":
            bd = self.ensure_bench("sz399006")
        if not bd and bsym == "sh000688":
            bd = self.ensure_bench("sh000001")

        ks = sorted(k for k in sd if k < day and k in bd)
        if len(ks) < 3:
            return None

        prev_day = ks[-1]
        p_prev = sd[prev_day]["c"]
        i_prev = bd[prev_day]["c"]
        i_today = i_prev * (1.0 + idx_live_pct / 100.0)
        lim_up = limits.limit_price(p_prev, code)
        lim_pct = (lim_up / p_prev - 1.0) * 100.0

        # 检测最近 9 个交易日内是否已触发过一次 >=100% 异动（触发日之后起算点重置为触发日收盘）
        last_trig_idx = None
        for idx_pos in range(max(1, len(ks) - 9), len(ks)):
            p_t = sd[ks[idx_pos]]["c"]
            i_t = bd[ks[idx_pos]]["c"]
            start_lo = last_trig_idx if last_trig_idx is not None else max(0, idx_pos - 10)
            for b_pos in range(start_lo, idx_pos):
                if idx_pos - b_pos > 10:
                    continue
                dv = (p_t / sd[ks[b_pos]]["c"] - 1.0) - (i_t / bd[ks[b_pos]]["c"] - 1.0)
                if dv >= 1.00:
                    last_trig_idx = idx_pos
                    break

        # 10日 100% 红线：今天是第 T 天，起算基准下标 b_pos 满足 (len(ks) - b_pos) <= 10，即 k = 1..9 个历史日之前（含 prev_day 共 k+1..10 日）
        # 注意：w=10 表示 P_today / P_{ks[-10]}（跨度10个交易日涨幅）
        min_safe_px_10 = float("inf")
        bind_10 = None
        lo_bound_10 = max(0, len(ks) - 10)
        if last_trig_idx is not None and last_trig_idx > lo_bound_10:
            lo_bound_10 = last_trig_idx

        for b_pos in range(lo_bound_10, len(ks)):
            bday = ks[b_pos]
            idx_ret = i_today / bd[bday]["c"] - 1.0
            # (P_today / P_base - 1) - idx_ret < 1.00  =>  P_today < P_base * (2.00 + idx_ret)
            safe_p = sd[bday]["c"] * (2.00 + idx_ret)
            if safe_p < min_safe_px_10:
                min_safe_px_10 = safe_p
                bind_10 = bday

        # 30日 200% 红线：w <= 30 -> b_pos >= len(ks) - 30
        min_safe_px_30 = float("inf")
        bind_30 = None
        lo_bound_30 = max(0, len(ks) - 30)
        for b_pos in range(lo_bound_30, len(ks)):
            bday = ks[b_pos]
            idx_ret = i_today / bd[bday]["c"] - 1.0
            safe_p = sd[bday]["c"] * (3.00 + idx_ret)
            if safe_p < min_safe_px_30:
                min_safe_px_30 = safe_p
                bind_30 = bday

        # 5.4.3(一) 红线：连续 10 个交易日内 4 次出现 5.4.2 普通异动（连续3日偏离达 20%/30%）
        # 若过去 9 个交易日内（且在上次严重异动重置后）已触发 >=3 次普通异动，则今日一旦再触发普通异动即构成第 4 次严重异动！
        ord_th = _ordinary_dev_threshold(code)
        ord_scan_start = max(0, len(ks) - 16)
        if last_trig_idx is not None and last_trig_idx > ord_scan_start:
            ord_scan_start = last_trig_idx
        ord_trigs, ord_anchor = _scan_ordinary_triggers(ks, sd, bd, ord_th, start_idx=ord_scan_start)
        ord_recent_9d = [i for i in ord_trigs if i >= max(len(ks) - 9, (last_trig_idx + 1 if last_trig_idx is not None else 0))]
        min_safe_px_4ord = float("inf")
        bind_4ord = None
        if len(ord_recent_9d) >= 3:
            for b_pos in range(max(ord_anchor, len(ks) - 3), len(ks)):
                bday = ks[b_pos]
                idx_ret = i_today / bd[bday]["c"] - 1.0
                safe_p = sd[bday]["c"] * (1.0 + ord_th + idx_ret)
                if safe_p < min_safe_px_4ord:
                    min_safe_px_4ord = safe_p
                    bind_4ord = bday

        hr10 = (min_safe_px_10 / p_prev - 1.0) * 100.0
        hr30 = (min_safe_px_30 / p_prev - 1.0) * 100.0
        hr4ord = (min_safe_px_4ord / p_prev - 1.0) * 100.0 if min_safe_px_4ord < float("inf") else 999.0
        eff_hr = min(hr10, hr30, hr4ord)
        eff_px = min(min_safe_px_10, min_safe_px_30, min_safe_px_4ord)
        can_limit_up = eff_px > lim_up

        # 识别「提前断板主动绕异动」形态：
        # 近10日曾有>=3次涨停（辨识度核心），前一日未涨停（主动断板/横盘），且当前有效异动空间在 2%~22% 之间
        lim_cnt_10 = 0
        sub_ks = ks[-11:]
        for j in range(1, len(sub_ks)):
            lp = limits.limit_price(sd[sub_ks[j - 1]]["c"], code)
            if sd[sub_ks[j]]["c"] >= lp - 0.005:
                lim_cnt_10 += 1
        prev_was_lim = False
        if len(ks) >= 2:
            lp_prev = limits.limit_price(sd[ks[-2]]["c"], code)
            prev_was_lim = sd[prev_day]["c"] >= lp_prev - 0.005
        is_active_detour = (lim_cnt_10 >= 3) and (not prev_was_lim) and (1.5 <= eff_hr <= 25.0)

        return dict(
            code=code,
            day=day,
            prev_day=prev_day,
            prev_close=p_prev,
            lim_up=lim_up,
            lim_pct=round(lim_pct, 2),
            bench=bsym,
            idx_live_pct=idx_live_pct,
            headroom_10d_pct=round(hr10, 2),
            bind_day_10d=bind_10,
            headroom_30d_pct=round(hr30, 2),
            bind_day_30d=bind_30,
            ord_trig_9d_cnt=len(ord_recent_9d),
            headroom_4x_ord_pct=(round(hr4ord, 2) if hr4ord < 900 else None),
            bind_day_4x_ord=bind_4ord,
            effective_headroom_pct=round(eff_hr, 2),
            max_safe_px=round(eff_px - 0.01, 2),
            can_limit_up_safely=can_limit_up,
            at_redline=(eff_hr < lim_pct),
            tight_redline=(eff_hr <= 5.0),
            is_active_detour=is_active_detour,
            lim_cnt_10d=lim_cnt_10,
            reset_after_trig=(ks[last_trig_idx] if last_trig_idx is not None else None),
        )

    def market_crowding(self, day: str, candidate_codes: list[str] = None) -> dict:
        """统计全市场（或涨停/强势池）在 day 盘前处于异动压制区（不能安全涨停）的股票数量。
        大哥原话：'十几只票同时面临异动 = 短期情绪高位见顶先行指标'。
        """
        if candidate_codes is None:
            candidate_codes = [c for c, v in self.stocks.items() if len(v) >= 15 and len(c) == 6]
        redline_list = []
        detour_list = []
        for c in candidate_codes:
            sd = self.stocks.get(c)
            if not sd:
                continue
            ks = [k for k in sd if k < day]
            if len(ks) < 6:
                continue
            # 快速初筛：近10日最高涨幅 < 55% 的不可能接近100%异动，跳过以提速百倍
            p_last = sd[ks[-1]]["c"]
            p_min = min(sd[k]["c"] for k in ks[-10:])
            p_min30 = min(sd[k]["c"] for k in ks[-30:])
            if p_last / max(p_min, 0.01) < 1.55 and p_last / max(p_min30, 0.01) < 2.35:
                continue
            r = self.premarket_headroom(c, day)
            if not r:
                continue
            if r["at_redline"]:
                redline_list.append(r)
            if r["is_active_detour"]:
                detour_list.append(r)
        redline_list.sort(key=lambda x: x["effective_headroom_pct"])
        return dict(
            day=day,
            redline_count=len(redline_list),
            crowding_high=(len(redline_list) >= 8),
            redline_stocks=redline_list,
            detour_stocks=detour_list,
        )


if __name__ == "__main__":
    import sys
    eng = DeviationEngine(auto_fetch=True)
    day = sys.argv[1] if len(sys.argv) > 1 else __import__("datetime").date.today().isoformat()
    codes = sys.argv[2].split(",") if len(sys.argv) > 2 else ["002771", "002685", "600410", "002242", "605488"]
    print(f"=== 异动偏离值监控 ({day}) ===")
    for c in codes:
        r = eng.premarket_headroom(c, day)
        if r:
            tag = "⚠️压制(涨停即进异动)" if r["at_redline"] else "✅安全可涨停"
            det = " [主动绕异动形态]" if r["is_active_detour"] else ""
            print(
                f"  {c} 昨收{r['prev_close']:.2f} | 10日空间:{r['headroom_10d_pct']:+.2f}%(锚{r['bind_day_10d']}) "
                f"| 30日空间:{r['headroom_30d_pct']:+.2f}% | 安全上限价:{r['max_safe_px']:.2f} | {tag}{det}"
            )
