#!/usr/bin/env python3
"""市场情绪周期（几冰/高潮/退潮）、科技vs抱团跷跷板与板块内身位节点引擎。

严格防未来函数（Point-in-Time）：
- premarket_env(day): 站在 day 开盘前，仅使用 < day（即 T-1 及以前）的数据计算环境温度、连冰计数、
  昨日跌停地板数、科技vs抱团跷跷板差值、是否处于破高度0跌停见顶预警。
- stock_node_features(code, day): 站在 day 开盘前，仅使用 < day 数据计算个股连板身位、板块涨停容量、
  是否为板块身位龙头、首板是否诞生于情绪冰点节点（born_on_ice_node）、前日是否上龙虎榜等特征。
"""
import glob, json, os, re
from collections import defaultdict
import paths
import limits

POOL_DIR = paths.THS
BIAOGE_DIR = os.path.join(paths.CACHE, "biaoge")
DP_PATH = os.path.join(paths.CACHE, "daily_pool.json")
DQ_PATH = os.path.join(paths.CACHE, "daily_qfq.json")
DC_PATH = os.path.join(paths.CACHE, "daily_cache.json")
BENCH_PATH = os.path.join(paths.CACHE, "index_bench.json")


class SentimentNodeEngine:
    def __init__(self, dq: dict = None, bench: dict = None):
        if dq is None:
            dq = {}
            for p in (DP_PATH, DQ_PATH, DC_PATH):
                if os.path.exists(p):
                    try:
                        raw_d = json.load(open(p, encoding="utf-8"))
                        for k, v in raw_d.items():
                            if isinstance(v, dict):
                                dq.setdefault(k, {}).update(v)
                    except Exception:
                        pass
        if bench is None:
            if os.path.exists(BENCH_PATH):
                bench = json.load(open(BENCH_PATH))
            else:
                import deviation as DEV
                bench = DEV.load_benchmarks(refresh=False)
        self.dq = dq
        self.bench = bench
        self._ths_cache = {}
        self._lhb_cache = {}
        self._ladder_cache = {}
        self._env_series = None
        self._trading_days = sorted(self.bench.get("sh000001", {}).keys())
        if not self._trading_days and self.dq:
            sample = next(iter(self.dq.values()))
            self._trading_days = sorted(sample.keys())

        # 预计算全池每日等权涨跌幅（全长周期无偏差冰点基准）及跌停/涨停兜底计数
        self._daily_ld_cnt = defaultdict(int)
        self._daily_lu_cnt = defaultdict(int)
        _ret_sum = defaultdict(float)
        _ret_cnt = defaultdict(int)
        for code, series in self.dq.items():
            if len(code) != 6 or code.startswith("5") or len(series) < 5:
                continue
            ks = sorted(series.keys())
            for i in range(1, len(ks)):
                d = ks[i]
                pre = series[ks[i - 1]]["c"]
                if pre <= 0:
                    continue
                c = series[d]["c"]
                _ret_sum[d] += (c / pre - 1.0) * 100.0
                _ret_cnt[d] += 1
                lp = limits.limit_price(pre, code)
                ld = limits.limit_down(pre, code)
                if c >= lp - 0.005:
                    self._daily_lu_cnt[d] += 1
                elif c <= ld + 0.005:
                    self._daily_ld_cnt[d] += 1
        self._daily_ew_ret = {d: (_ret_sum[d] / _ret_cnt[d]) for d in _ret_cnt if _ret_cnt[d] >= 50}

    def trading_days_before(self, day: str) -> list[str]:
        return [d for d in self._trading_days if d < day]

    def ths_pool(self, day: str) -> list[dict]:
        if day in self._ths_cache:
            return self._ths_cache[day]
        f = os.path.join(POOL_DIR, day.replace("-", "") + ".json")
        out = []
        if os.path.exists(f):
            try:
                out = json.load(open(f)).get("data", {}).get("info", []) or []
            except Exception:
                out = []
        self._ths_cache[day] = out
        return out

    def biaoge_ladder(self, day: str) -> dict:
        if day in self._ladder_cache:
            return self._ladder_cache[day]
        f = os.path.join(BIAOGE_DIR, f"{day}-ladder.json")
        out = {}
        if os.path.exists(f):
            try:
                out = json.load(open(f)).get("data") or {}
            except Exception:
                out = {}
        self._ladder_cache[day] = out
        return out

    def lhb_codes(self, day: str) -> set[str]:
        if day in self._lhb_cache:
            return self._lhb_cache[day]
        f = os.path.join(BIAOGE_DIR, f"{day}-lhb.json")
        s = set()
        if os.path.exists(f):
            try:
                items = (json.load(open(f)).get("data") or {}).get("items") or []
                s = {it.get("stock_code") for it in items if it.get("stock_code")}
            except Exception:
                s = set()
        self._lhb_cache[day] = s
        return s

    def _day_raw_metrics(self, d: str, prev_d: str | None) -> dict:
        lad = self.biaoge_ladder(d)
        pool = self.ths_pool(d)

        has_full_lu = bool(lad.get("limit_up_count") or pool)
        lu = lad.get("limit_up_count") or (len(pool) if pool else self._daily_lu_cnt.get(d, 0))
        ld = lad.get("limit_down_count")
        if ld is None:
            ld = self._daily_ld_cnt.get(d, 0)
        seal_rate = lad.get("seal_rate")
        broken_rate = lad.get("broken_rate")
        max_lb = lad.get("highest_level") or 0

        if pool and not max_lb:
            lv = []
            for x in pool:
                m = re.search(r"(\d+)板", x.get("high_days") or "")
                lv.append(int(m.group(1)) if m else 1)
            max_lb = max(lv) if lv else 1
        if pool and broken_rate is None:
            opens = sum(1 for x in pool if int(x.get("open_num") or 0) > 0)
            broken_rate = round(opens / max(len(pool), 1) * 100.0, 1)

        # 昨日涨停今日平均溢价（衡量接力赚钱效应）
        prev_lu_prem = 0.0
        if prev_d:
            prev_pool = self.ths_pool(prev_d)
            rets = []
            if prev_pool:
                for x in prev_pool:
                    c = x.get("code")
                    sd = self.dq.get(c, {})
                    if prev_d in sd and d in sd and sd[prev_d]["c"] > 0:
                        rets.append((sd[d]["c"] / sd[prev_d]["c"] - 1.0) * 100.0)
            if rets:
                prev_lu_prem = sum(rets) / len(rets)

        sh = self.bench.get("sh000001", {})
        cy = self.bench.get("sz399102", {}) or self.bench.get("sz399006", {})
        kc = self.bench.get("sh000688", {})
        sh_ret = (sh[d]["c"] / sh[prev_d]["c"] - 1.0) * 100.0 if (prev_d and d in sh and prev_d in sh) else 0.0
        cy_ret = (cy[d]["c"] / cy[prev_d]["c"] - 1.0) * 100.0 if (prev_d and d in cy and prev_d in cy) else sh_ret
        kc_ret = (kc[d]["c"] / kc[prev_d]["c"] - 1.0) * 100.0 if (prev_d and d in kc and prev_d in kc) else cy_ret
        tech_ret = 0.5 * cy_ret + 0.5 * kc_ret

        ew_pool_ret = self._daily_ew_ret.get(d, 0.0)
        # 冰点节点严格定义：优先采用跨全周期一致的「全池等权跌超 2%」；在具备全市场涨停池文件时补充「涨停<35且接力负溢价」
        # 绝不在缺少全市场涨停池文件（has_full_lu=False）的历史区间用子集涨停数与 35/38 比较，彻底杜绝历史假冰点污染
        is_ice = (ew_pool_ret < -2.0) or (has_full_lu and lu < 35 and prev_lu_prem < 0.0)
        is_climax = (has_full_lu and lu > 78) or (max_lb >= 7 and ld == 0)

        return dict(
            day=d,
            lu_count=int(lu),
            ld_count=int(ld),
            max_lb=int(max_lb),
            seal_rate=float(seal_rate) if seal_rate is not None else 65.0,
            broken_rate=float(broken_rate) if broken_rate is not None else 35.0,
            prev_lu_prem=round(prev_lu_prem, 2),
            ew_pool_ret=round(ew_pool_ret, 2),
            sh_ret=round(sh_ret, 2),
            tech_ret=round(tech_ret, 2),
            # 科技vs抱团跷跷板：科技跌但昨日涨停溢价抗跌 -> 抱团顺风(>0)
            huddle_vs_tech=round(prev_lu_prem - tech_ret, 2),
            is_ice=is_ice,
            is_climax=is_climax,
            climax_zero_ld_warn=bool(max_lb >= 7 and ld == 0),
            index_crash_warn=bool(sh_ret <= -1.8),
        )

    def _ensure_env_series(self):
        if self._env_series is not None:
            return
        self._env_series = {}
        ice_streak = 0
        idx_dn_streak = 0
        days = self._trading_days
        for i, d in enumerate(days):
            prev_d = days[i - 1] if i > 0 else None
            m = self._day_raw_metrics(d, prev_d)
            if m["is_ice"]:
                ice_streak += 1
            else:
                ice_streak = 0
            if m["sh_ret"] < -0.1:
                idx_dn_streak += 1
            else:
                idx_dn_streak = 0
            m["ice_streak"] = ice_streak
            m["idx_dn_streak"] = idx_dn_streak
            # 大哥环境分类：冰点衰竭节点（>=2连冰） / 高潮见顶预警 / 抱团温床（大盘小跌震荡且非退潮） / 退潮风险
            if m["climax_zero_ld_warn"] or m["is_climax"]:
                phase = "高潮预警"
            elif ice_streak >= 2:
                phase = f"情绪{ice_streak}连冰(衰竭节点)"
            elif ice_streak == 1:
                phase = "首冰分歧"
            elif m["ld_count"] >= 20:
                phase = "退潮杀跌"
            elif -1.2 <= m["sh_ret"] <= 0.6 and m["max_lb"] >= 4:
                phase = "震荡抱团舒适区"
            else:
                phase = "常规轮动"
            m["phase"] = phase
            self._env_series[d] = m

    def env_on_close(self, day: str) -> dict | None:
        self._ensure_env_series()
        return self._env_series.get(day)

    def premarket_env(self, day: str) -> dict:
        """站在 day 开盘前可观测到的 T-1 环境状态（零未来函数）。"""
        self._ensure_env_series()
        past = [d for d in self._trading_days if d < day]
        if not past:
            return dict(
                prev_day="",
                lu_count=50,
                ld_count=5,
                max_lb=4,
                seal_rate=65.0,
                broken_rate=35.0,
                prev_lu_prem=0.0,
                sh_ret=0.0,
                tech_ret=0.0,
                huddle_vs_tech=0.0,
                ice_streak=0,
                idx_dn_streak=0,
                climax_zero_ld_warn=False,
                index_crash_warn=False,
                phase="未知",
            )
        m = dict(self._env_series[past[-1]])
        m["prev_day"] = past[-1]
        return m

    def stock_node_features(self, code: str, day: str) -> dict:
        """站在 day 盘前，计算个股在 T-1 收盘后的身位、题材梯队、冰点节点与筹码暴露特征（零未来函数）。"""
        self._ensure_env_series()
        sd = self.dq.get(code, {})
        ks = sorted(k for k in sd if k < day)
        if len(ks) < 5:
            return dict(
                boards=0,
                lim_cnt_10d=0,
                ret_5d=0.0,
                ret_10d=0.0,
                prev_pct=0.0,
                prev_close=0.0,
                low_price_pref=0,
                theme="",
                theme_lu_count=0,
                is_theme_leader=0,
                born_on_ice_node=0,
                prev_on_lhb=0,
                circ_mv_yi=0.0,
                in_sweet_mv=0,
            )

        prev_d = ks[-1]
        p_prev = sd[prev_d]["c"]
        p_prev2 = sd[ks[-2]]["c"]
        prev_pct = (p_prev / p_prev2 - 1.0) * 100.0 if p_prev2 > 0 else 0.0
        ret_5d = (p_prev / sd[ks[max(0, len(ks) - 6)]]["c"] - 1.0) * 100.0
        ret_10d = (p_prev / sd[ks[max(0, len(ks) - 11)]]["c"] - 1.0) * 100.0

        # 计算连板数 & 找到这轮连板的首板日期
        boards = 0
        first_board_day = None
        for j in range(len(ks) - 1, 0, -1):
            lp = limits.limit_price(sd[ks[j - 1]]["c"], code)
            if sd[ks[j]]["c"] >= lp - 0.005:
                boards += 1
                first_board_day = ks[j]
            else:
                break

        # 近10日涨停次数（识别趋势抱团核心，哪怕断板）
        lim_cnt_10d = 0
        sub = ks[-11:]
        for j in range(1, len(sub)):
            lp = limits.limit_price(sd[sub[j - 1]]["c"], code)
            if sd[sub[j]]["c"] >= lp - 0.005:
                lim_cnt_10d += 1
                if first_board_day is None:
                    first_board_day = sub[j]

        # 首板是否诞生于情绪冰点日（大哥：'冰点首板往往是穿越新周期的真龙节点'）
        born_on_ice = 0
        if first_board_day and first_board_day in self._env_series:
            # 首板当日或前一日处于冰点
            fb_idx = self._trading_days.index(first_board_day) if first_board_day in self._trading_days else -1
            if self._env_series[first_board_day]["is_ice"]:
                born_on_ice = 1
            elif fb_idx > 0 and self._env_series[self._trading_days[fb_idx - 1]]["is_ice"]:
                born_on_ice = 1

        # 同花顺涨停池里的板块与板块身位
        pool = self.ths_pool(prev_d)
        theme = ""
        theme_lu_count = 0
        is_theme_leader = 0
        circ_mv_yi = 0.0
        if pool:
            theme_groups = defaultdict(list)
            me_item = None
            for x in pool:
                t = (x.get("reason_type") or "").split("+")[0].strip()
                m = re.search(r"(\d+)板", x.get("high_days") or "")
                b_lv = int(m.group(1)) if m else 1
                ft = int(x.get("first_limit_up_time") or 9999999999)
                theme_groups[t].append((b_lv, -ft, x.get("code")))
                if x.get("code") == code:
                    me_item = (t, b_lv, ft, x)
            if me_item:
                theme, my_lv, my_ft, raw_x = me_item
                grp = theme_groups.get(theme, [])
                theme_lu_count = len(grp)
                if grp:
                    max_lv = max(g[0] for g in grp)
                    if my_lv >= max_lv:
                        is_theme_leader = 1
                cv = float(raw_x.get("currency_value") or 0.0)
                if cv > 0:
                    circ_mv_yi = round(cv / 1e8, 2)

        prev_on_lhb = 1 if code in self.lhb_codes(prev_d) else 0

        return dict(
            boards=boards,
            lim_cnt_10d=lim_cnt_10d,
            ret_5d=round(ret_5d, 2),
            ret_10d=round(ret_10d, 2),
            prev_pct=round(prev_pct, 2),
            prev_close=p_prev,
            low_price_pref=1 if p_prev <= 25.0 else 0,  # 大哥偏好中低股价易走连板
            theme=theme,
            theme_lu_count=theme_lu_count,
            is_theme_leader=is_theme_leader,
            born_on_ice_node=born_on_ice,
            prev_on_lhb=prev_on_lhb,
            circ_mv_yi=circ_mv_yi,
            in_sweet_mv=1 if (15.0 <= circ_mv_yi <= 55.0) else 0,
        )


if __name__ == "__main__":
    import sys
    eng = SentimentNodeEngine()
    day = sys.argv[1] if len(sys.argv) > 1 else __import__("datetime").date.today().isoformat()
    env = eng.premarket_env(day)
    print(f"=== {day} 盘前环境（基于 {env['prev_day']} 收盘）===")
    print(
        f"  阶段:{env['phase']} | 涨停:{env['lu_count']} 跌停:{env['ld_count']} 最高板:{env['max_lb']} "
        f"| 连冰:{env['ice_streak']} | 昨涨停溢价:{env['prev_lu_prem']:+.2f}% | 抱团vs科技差:{env['huddle_vs_tech']:+.2f}%"
    )
    for c in ["002771", "002685", "600410", "002242"]:
        nf = eng.stock_node_features(c, day)
        print(f"  {c}: 连板={nf['boards']} 近10日板={nf['lim_cnt_10d']} 冰点节点={nf['born_on_ice_node']} 题材={nf['theme']}({nf['theme_lu_count']}) 龙头={nf['is_theme_leader']}")
