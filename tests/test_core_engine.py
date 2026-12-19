#!/usr/bin/env python3
"""核心引擎单元测试集 v2.1：覆盖语义解析器、异动偏离值、因果对标、T+1状态机、零价停牌保护与 Walk-Forward 验证。"""
import json, os, sys
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENG = os.path.join(ROOT, "engine")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if ENG not in sys.path:
    sys.path.insert(0, ENG)

import extract as E
import deviation as DEV
import vs_brother as VB
import verify as VF
import intraday_follow as IF
import closing_check as CC
import imitation_learner as IL
import intraday_watch as IW


def test_alias_mapping_critical_fixes():
    E.reload_aliases()
    assert E.ALIAS["九阳"] == "002242"
    assert E.ALIAS["百洋"] == "002696"
    assert E.ALIAS["中南"] == "601098"
    for bad in ("机器人", "机器", "统一", "好想", "ETF", "海洋"):
        assert bad not in E.ALIAS


def test_extract_refusal_reply_not_buy():
    msg = dict(day="2026-11-24", hm="11:30:14", body="不用 > 回复：做空间龙：大哥买的药明康德还用加仓嘛")
    assert E.extract_message(msg) == []


def test_extract_clause_isolation_and_scoped_modifiers():
    # 1) 跨句动词不串染
    msg1 = dict(day="2026-11-25", hm="09:28:04", body="昨天华胜没走的兄弟，我觉得可以开盘直接先出，看情况切到真视通来")
    res1 = {r["code"]: r for r in E.extract_message(msg1)}
    assert res1["600410"]["action"] == "sell"
    assert res1.get("002771", {}).get("action") != "sell"

    # 2) M4: 第一句的"没有先手的不要买"绝不能污染同帖第二句独立新开仓标的！
    msg2 = dict(
        day="2026-11-10",
        hm="09:28:38",
        body="青岛食品，开盘下杀加一笔，没有先手的兄弟就不要买了\n广百股份，0轴附近建个仓",
    )
    res2 = {r["code"]: r for r in E.extract_message(msg2)}
    assert res2["001219"]["forbid_no_base"] is True
    assert res2["001219"]["eligible_follow"] is False
    assert res2["002187"]["forbid_no_base"] is False
    assert res2["002187"]["eligible_follow"] is True

    # 3) M4: "低吸真视通，冲高后再落袋" 主动作是 buy 而非 sell
    msg3 = dict(day="2026-11-26", hm="09:32:00", body="开盘低吸一笔真视通，冲高后再落袋")
    res3 = E.extract_message(msg3)
    assert len(res3) == 1 and res3[0]["action"] == "buy"


def test_extract_proxy_10cm_tagging():
    msg = dict(day="2026-11-24", hm="09:28:12", body="有创业板权限的可以考虑开盘介入一点莱美药业，没有权限的就开盘进一点药明康德")
    res = {r["code"]: r for r in E.extract_message(msg)}
    assert res["300006"]["action"] == "buy" and res["300006"]["is_proxy_10cm"] is False and res["300006"]["eligible_follow"] is True
    assert res["603259"]["action"] == "buy" and res["603259"]["is_proxy_10cm"] is True and res["603259"]["eligible_follow"] is False


def test_extract_glued_feishu_card_splitting():
    msg = dict(
        day="2026-11-06",
        hm="09:27:54",
        body="广百开盘考虑直接撤退芒果开盘也考虑直接落袋你们的鲁阳我建议开盘5秒钟不翻红也撤退青岛等下杀再考虑加仓做T",
    )
    res = {r["code"]: r for r in E.extract_message(msg)}
    assert res["002187"]["action"] == "sell"
    assert res["300413"]["action"] == "sell"
    assert res["002088"]["action"] == "sell"
    assert res["001219"]["action"] == "buy" and res["001219"]["intent"] == "t_add"
    assert res["001219"]["forbid_no_base"] is False


def test_deviation_exact_exchange_redlines():
    eng = DEV.DeviationEngine(auto_fetch=False)
    d1 = eng.postclose_deviation("603278", "2026-10-29")
    assert d1 is not None and 99.8 <= d1["max_dev_10d"] < 100.0 and d1["triggered_100"] is False

    d2 = eng.postclose_deviation("002685", "2026-11-25")
    assert d2 is not None and d2["max_dev_10d"] >= 100.0 and d2["triggered_100"] is True

    hr = eng.premarket_headroom("002771", "2026-11-26")
    assert hr is not None and 8.0 <= hr["effective_headroom_pct"] <= 9.5 and hr["at_redline"] is True


def test_vs_brother_colon_timestamp_and_single_lot():
    fake_m = {
        "000001": {
            "202611260930": {"o": 10.0, "c": 10.1, "h": 10.2, "l": 9.9, "v": 100},
            "202611260933": {"o": 10.1, "c": 10.9, "h": 10.9, "l": 10.0, "v": 100},
            "202611260934": {"o": 10.2, "c": 10.3, "h": 10.3, "l": 10.1, "v": 100},
            "202611260959": {"o": 9.5, "c": 9.4, "h": 9.6, "l": 9.4, "v": 100},
            "202611261313": {"o": 10.5, "c": 10.6, "h": 10.6, "l": 10.4, "v": 100},
            "202611261400": {"o": 10.8, "c": 10.8, "h": 10.9, "l": 10.7, "v": 100},
        }
    }
    assert VB.px_at(fake_m, "000001", "2026-11-26", "09:27:21") == 10.0
    # 09:33:08 信号严禁使用 09:33 收盘价 10.9，必须取次分钟 09:34 开盘价 10.2
    assert VB.px_at(fake_m, "000001", "2026-11-26", "09:33:08") == 10.2
    # 单手 100 股早盘喊卖应 100% 同步保底卖出
    p_1lot, why_1lot = VB.my_sell("000001", "2026-11-26", "09:33:08", M=fake_m, qty=100)
    assert p_1lot == 10.2 and "单手100%" in why_1lot
    # 200 股早盘喊卖拆半：100股@10.2 + 100股@13:13午后强势(10.6) = 10.4
    p_2lot, why_2lot = VB.my_sell("000001", "2026-11-26", "09:33:08", M=fake_m, qty=200)
    assert abs(p_2lot - 10.4) < 1e-6 and "午后强势@1313" in why_2lot


def test_b1_b2_m3_intraday_follow_state_machine(tmp_path, monkeypatch):
    # [B2] 停牌零价报文绝不能返回 0 价触发止损或除零
    pos_file = tmp_path / "paper_positions.json"
    cur_file = tmp_path / "follow_cur.json"
    csv_file = tmp_path / "trades.csv"
    jl_file = tmp_path / "trades.jsonl"
    monkeypatch.setattr(IF, "POS_FILE", str(pos_file))
    monkeypatch.setattr(IF, "CUR_FILE", str(cur_file))
    monkeypatch.setattr(IF, "TRADES_CSV", str(csv_file))
    monkeypatch.setattr(IF, "TRADES_JSONL", str(jl_file))

    # 模拟昨日持仓 + 隔夜残留 pending_alpha
    pos_data = {
        "600410": {
            "name": "华胜",
            "cost": 18.0,
            "qty": 400,
            "date": "2026-11-25",
            "note": "引擎跟单",
            "pending_alpha": {"ref_px": 18.5, "signal_hm": "09:40", "day": "2026-11-25"},
        },
        "002771": {"name": "真视通", "cost": 17.79, "qty": 600, "date": "2026-11-26", "note": "引擎跟单"},
    }
    IF.atomic_json(str(pos_file), pos_data)

    # 1) 停牌 quote 返回 None 时，昨日持仓绝不被硬止损清掉，但跨日残留 pending_alpha 会被自动清理
    monkeypatch.setattr(IF, "quote", lambda c: None)
    chg, logs = IF.check_ongoing_guards_and_alpha(pos_data, "2026-11-26", "0935", IF.load_cfg(), dry=False)
    assert chg is True and logs == []
    assert "pending_alpha" not in pos_data["600410"]
    assert "600410" in pos_data

    # 2) [B1] board_buy 未到涨停板附近时不锁死 done_keys，后续涨到涨停附近时可正常买入！
    fake_rows = [
        {"day": "2026-11-26", "hm": "09:27:00", "code": "601188", "alias": "龙江", "action": "buy", "intent": "board_buy", "is_proxy_10cm": False, "forbid_no_base": False, "text": "龙江涨停打板"},
        # [B3] 同日 11:00 的 veto 不能事后拦截 09:27 的买单，但会拦截 11:10 的买单
        {"day": "2026-11-26", "hm": "10:00:00", "code": "002088", "alias": "鲁阳", "action": "veto", "intent": "veto", "text": "鲁阳放弃"},
        {"day": "2026-11-26", "hm": "10:05:00", "code": "002088", "alias": "鲁阳", "action": "buy", "intent": "open_buy", "is_proxy_10cm": False, "forbid_no_base": False, "text": "鲁阳低吸"},
        # [M3] 早盘连续两条卖出华胜指令，只拆半一次（400 -> 200），绝不二次拆成 100！
        {"day": "2026-11-26", "hm": "09:31:00", "code": "600410", "alias": "华胜", "action": "sell", "intent": "sell_close", "text": "华胜撤退"},
        {"day": "2026-11-26", "hm": "09:35:00", "code": "600410", "alias": "华胜", "action": "sell", "intent": "sell_close", "text": "华胜先出哦"},
    ]
    monkeypatch.setattr(E, "collect", lambda days=None: fake_rows)
    monkeypatch.setattr(IF, "load_cfg", lambda: dict(per_trade_budget=12000, max_positions=5, only_mainboard=True, hard_stop_loss_pct=-8.0, silence_timeout_days=3, anchor_sell_ratio=0.5, alpha_cutoff_hm="1400"))

    # 第一轮轮询（09:36 早盘）：601188 现价 4.10（涨停 4.40，未到 4.40*0.985=4.334）-> 观察不锁死 done_keys
    class FakeDT1(IF.datetime.datetime):
        @classmethod
        def now(cls):
            return cls(2026, 11, 26, 9, 36, 0)

    monkeypatch.setattr(IF.datetime, "datetime", FakeDT1)
    q_map_1 = {
        "600410": {"p": 18.2, "pre": 18.0, "hi": 18.5, "lo": 17.9, "vwap": 18.1, "pos": 50.0, "dev_vwap": 0.5, "lim_up": 19.8},
        "601188": {"p": 4.10, "pre": 4.00, "hi": 4.15, "lo": 4.00, "vwap": 4.08, "pos": 66.0, "dev_vwap": 0.5, "lim_up": 4.40},
        "002088": {"p": 12.0, "pre": 12.0, "hi": 12.2, "lo": 11.8, "vwap": 12.0, "pos": 50.0, "dev_vwap": 0.0, "lim_up": 13.2},
    }
    monkeypatch.setattr(IF, "quote", lambda c: q_map_1.get(c))
    monkeypatch.setattr(IF.datetime, "date", type("FakeDate", (IF.datetime.date,), {"today": classmethod(lambda cls: cls(2026, 11, 26))}))
    IF.main(dry=False)

    p_after_1 = json.load(open(pos_file))
    cur_after_1 = json.load(open(cur_file))
    # 华胜只拆半一次剩 200 股，鲁阳被因果 veto 拦截，龙江尚未买入且不在 done_keys 中
    assert p_after_1["600410"]["qty"] == 200
    assert "002088" not in p_after_1
    assert "601188" not in p_after_1
    assert not any("601188" in k for k in cur_after_1["done"])

    # 第二轮轮询（模拟 10:10 龙江冲到 4.38 >= 4.40*0.985 且未封死；同时检验 10:05 鲁阳被 10:00 veto 拦截）：
    class FakeDT(IF.datetime.datetime):
        @classmethod
        def now(cls):
            return cls(2026, 11, 26, 10, 10, 0)
    monkeypatch.setattr(IF.datetime, "datetime", FakeDT)
    q_map_1["601188"]["p"] = 4.38
    IF.main(dry=False)
    p_after_2 = json.load(open(pos_file))
    assert "601188" in p_after_2


def test_m1_m5_watch_shares_and_closing_silence(tmp_path):
    # [M1] positions.json 用 shares 字段，且今日买入应标为 T+1 锁定
    by = {}
    tmp_pos = str(tmp_path / "test_watch_pos_v22.json")
    json.dump({"600410": {"shares": 1000, "cost": 16.5, "date": "2026-11-26"}}, open(tmp_pos, "w"))
    IW._merge_positions(tmp_pos, by)
    assert by["600410"]["pos"] == 1000
    assert by["600410"]["date"] == "2026-11-26"

    # [M5] 14:52 当日指数尚未入库时，trading_days_since 应补计当日 +1
    bench = {"sh000001": {"2026-11-23": {}, "2026-11-24": {}, "2026-11-25": {}}}
    assert CC.trading_days_since("2026-11-23", "2026-11-26", bench) == 3


def test_v22_severe_4x_ordinary_deviation_and_clean_ice():
    # 1) 验证沪深交易规则 5.4.3(一)：10日内已触发 3 次普通异动(20%)后，第 4 次临界价会被纳入 max_safe_px！
    dates = [f"2026-11-{i:02d}" for i in range(1, 12)]
    # 构造 10 个交易日内每 2 天涨 21% 回调 6%（累计 10 日总涨幅 < 90% 未触 100%，但已触发 3 次 2日20% 普通异动！）
    pxs = [10.0, 11.0, 12.1, 11.4, 12.5, 13.8, 13.0, 14.3, 15.7, 15.0]
    sd = {d: {"o": p, "c": p, "h": p, "l": p} for d, p in zip(dates[:10], pxs)}
    bd = {d: {"o": 3000.0, "c": 3000.0, "h": 3000.0, "l": 3000.0} for d in dates[:10]}
    eng = DEV.DeviationEngine(stock_daily={"600001": sd}, bench_daily={"sh000001": bd}, auto_fetch=False)
    hr = eng.premarket_headroom("600001", dates[10])
    assert hr is not None
    assert hr["ord_trig_9d_cnt"] >= 3
    assert hr["headroom_4x_ord_pct"] is not None
    # 从锚点 15.7 起算再涨 20% = 18.84，从昨收 15.0 起算今天涨停 16.50；若昨收 15.7 次日再涨 20% 必受 4次普通异动上限约束
    assert hr["max_safe_px"] <= round(15.7 * 1.20, 2)

    # 2) 验证 SentimentNodeEngine 在无涨停池文件的长历史区间严格按全池等权跌超 2% 判冰点，绝不误标 200+ 天
    import sentiment_node as SN
    sn = SN.SentimentNodeEngine()
    sn._ensure_env_series()
    ice_cnt = sum(1 for v in sn._env_series.values() if v["is_ice"])
    assert 20 <= ice_cnt <= 45


def test_v22_5w_capital_guard_and_fifo_addon(tmp_path, monkeypatch):
    pos_file = tmp_path / "paper_positions.json"
    cur_file = tmp_path / "follow_cur.json"
    csv_file = tmp_path / "trades.csv"
    jl_file = tmp_path / "trades.jsonl"
    monkeypatch.setattr(IF, "POS_FILE", str(pos_file))
    monkeypatch.setattr(IF, "CUR_FILE", str(cur_file))
    monkeypatch.setattr(IF, "TRADES_CSV", str(csv_file))
    monkeypatch.setattr(IF, "TRADES_JSONL", str(jl_file))

    # 已有占资 44,000 元，50,000 总仓仅剩 6,000 可用现金 -> 新开仓预算自动截断为 6,000 元（买 600 股 @ 10.0，而非 1200 股）
    pos_data = {
        "600001": {"name": "甲", "cost": 22.0, "qty": 1000, "date": "2026-11-25", "note": "引擎跟单"},
        "600002": {"name": "乙", "cost": 22.0, "qty": 1000, "date": "2026-11-25", "note": "引擎跟单"},
    }
    IF.atomic_json(str(pos_file), pos_data)
    fake_rows = [
        {"day": "2026-11-26", "hm": "09:32:00", "code": "600001", "alias": "甲", "action": "buy", "intent": "t_add", "is_proxy_10cm": False, "forbid_no_base": True, "text": "甲下杀加一笔"},
        {"day": "2026-11-26", "hm": "13:30:00", "code": "600001", "alias": "甲", "action": "sell", "intent": "sell_close", "text": "甲先撤退"},
    ]
    monkeypatch.setattr(E, "collect", lambda days=None: fake_rows)
    monkeypatch.setattr(IF, "load_cfg", lambda: dict(total_capital=50000, per_trade_budget=12000, max_positions=4, max_lots_per_stock=2, only_mainboard=True, hard_stop_loss_pct=-8.0, stop_only_when_silent=True, silence_timeout_days=3, anchor_sell_ratio=0.5, alpha_cutoff_hm="1400"))
    monkeypatch.setattr(IF, "quote", lambda c: {"p": 20.0, "pre": 22.0, "hi": 22.0, "lo": 19.8, "vwap": 20.5, "pos": 20.0, "dev_vwap": -2.4, "lim_up": 24.2})
    class FakeDT(IF.datetime.datetime):
        @classmethod
        def now(cls):
            return cls(2026, 11, 26, 13, 35, 0)
    monkeypatch.setattr(IF.datetime, "datetime", FakeDT)
    monkeypatch.setattr(IF.datetime, "date", type("FakeDate", (IF.datetime.date,), {"today": classmethod(lambda cls: cls(2026, 11, 26))}))
    # 先在早盘 09:35 触发隔夜底仓加仓（可用 6000 元 / 20 元 = 300 股，总持仓变为 1000 可卖 + 300 T+1锁定 = 1300 股）
    class FakeDT_AM(IF.datetime.datetime):
        @classmethod
        def now(cls):
            return cls(2026, 11, 26, 9, 35, 0)
    monkeypatch.setattr(IF.datetime, "datetime", FakeDT_AM)
    IF.main(dry=False)
    p_am = json.load(open(pos_file))
    assert p_am["600001"]["qty"] == 1300

    # 午后 13:35 喊卖：仅能卖出昨日底仓 1000 股，今日新加的 300 股受 T+1 保护保留！
    monkeypatch.setattr(IF.datetime, "datetime", FakeDT)
    IF.main(dry=False)
    p_pm = json.load(open(pos_file))
    assert p_pm["600001"]["qty"] == 300
    assert p_pm["600001"]["date"] == "2026-11-26"


def test_p0_buy_condition_parsing_and_zhenshitong_unfilled():
    # 1) 真视通 11-26 09:27 "-8%左右" -> limit=17.32，当日最低 17.43 -> 必须判定「未触及限价」
    m1 = dict(day="2026-11-26", hm="09:27:21", body="真视通，开盘如果下杀，有-8%左右的机会，可以考虑加一笔，昨天没进的兄弟也可以考虑抄一笔，-8%左右")
    r1 = E.extract_message(m1)[0]
    assert r1["buy_condition"] == {"type": "pct", "value": -0.08, "ref": "prev_close", "soft": True, "optional": True}
    lim_px = E.resolve_limit_price(r1["buy_condition"], 18.73)
    assert lim_px == 17.23
    M = VB._load_m1()
    px, tag = VB.limit_trigger_px(M, "002771", "2026-11-26", "09:27:21", lim_px, 20.60)
    assert px is None and tag == "未触及限价"

    # 2) 绝对价、0轴、杀不到就算了、止损百分比排除
    m2 = dict(day="2026-10-20", hm="09:32:00", body="冰山需要7.26低吸")
    assert E.extract_message(m2)[0]["buy_condition"] == {"type": "abs", "value": 7.26, "soft": False, "optional": False}

    m3 = dict(day="2026-10-20", hm="09:29:00", body="九阳开盘下杀到0轴附近可以考虑吸一笔")
    assert E.extract_message(m3)[0]["buy_condition"] == {"type": "pct", "value": 0.0, "ref": "prev_close", "soft": True, "optional": False}

    m4 = dict(day="2026-10-22", hm="09:26:00", body="九阳股份，如果能杀到-5或者-6%左右可以考虑吸一笔，杀不到就算了")
    assert E.extract_message(m4)[0]["buy_condition"] == {"type": "pct", "value": -0.05, "ref": "prev_close", "soft": True, "optional": True}

    m5 = dict(day="2026-11-20", hm="10:13:00", body="去抄一下513310，现价去抄，止损为0.5%，也就是说亏0.5%就撤退")
    assert E.extract_message(m5)[0]["buy_condition"] is None


def test_sealed_limit_down_blocks_fake_sell(tmp_path, monkeypatch):
    pos_file = tmp_path / "paper_positions.json"
    cur_file = tmp_path / "follow_cur.json"
    csv_file = tmp_path / "trades.csv"
    jl_file = tmp_path / "trades.jsonl"
    monkeypatch.setattr(IF, "POS_FILE", str(pos_file))
    monkeypatch.setattr(IF, "CUR_FILE", str(cur_file))
    monkeypatch.setattr(IF, "TRADES_CSV", str(csv_file))
    monkeypatch.setattr(IF, "TRADES_JSONL", str(jl_file))

    IF.atomic_json(str(pos_file), {"600410": {"name": "华胜", "cost": 18.0, "qty": 400, "date": "2026-11-26", "note": "引擎跟单"}})
    fake_rows = [{"day": "2026-11-27", "hm": "13:15:00", "code": "600410", "alias": "华胜", "action": "sell", "intent": "sell_close", "text": "华胜撤退"}]
    monkeypatch.setattr(E, "collect", lambda days=None: fake_rows)
    monkeypatch.setattr(IF, "load_cfg", lambda: dict(total_capital=50000, per_trade_budget=12000, max_positions=4, max_lots_per_stock=2, only_mainboard=True, hard_stop_loss_pct=-8.0, stop_only_when_silent=True, silence_timeout_days=3, anchor_sell_ratio=0.5, alpha_cutoff_hm="1400"))

    # 第一轮：一字跌停封死（p == lim_down == 16.20, bid1_vol == 0）-> 绝不假成交，且不锁死 done_keys
    q_sealed = {"p": 16.20, "pre": 18.00, "hi": 16.20, "lo": 16.20, "vwap": 16.20, "pos": 0.0, "dev_vwap": 0.0, "lim_up": 19.80, "lim_down": 16.20, "bid1_vol": 0.0}
    monkeypatch.setattr(IF, "quote", lambda c: q_sealed)
    IF._run_main(IF.datetime.datetime(2026, 11, 27, 13, 16, 0), dry=False, day_override=None)
    p1 = json.load(open(pos_file))
    assert "600410" in p1 and p1["600410"]["qty"] == 400

    # 第二轮：跌停撬板（p=16.50 > 16.20, bid1_vol=500）-> 立即卖出平仓！
    q_open = dict(q_sealed, p=16.50, bid1_vol=500.0)
    monkeypatch.setattr(IF, "quote", lambda c: q_open)
    IF._run_main(IF.datetime.datetime(2026, 11, 27, 13, 16, 10), dry=False, day_override=None)
    p2 = json.load(open(pos_file))
    assert "600410" not in p2


def test_b5_walk_forward_strict_no_future_and_full_denominator():
    # 构造合成样本验证：池外正样本计入分母，且仅用 day < d 训练
    samples = []
    actual_by_day = {}
    days = [f"2026-11-{10+i:02d}" for i in range(8)]
    for i, d in enumerate(days):
        actual_by_day[d] = {"000001", "000002"} if i < 7 else {"999999"}  # 最后一天正样本完全在池外！
        for c_idx in range(10):
            code = f"{c_idx+1:06d}"
            y = 1 if code in actual_by_day[d] else 0
            x = [float(y) * 2.0 + 0.1 * c_idx] + [0.0] * 14
            samples.append({"day": d, "code": code, "y": y, "x": x})
    res = IL.train_and_eval_selector(samples, actual_by_day)
    # 前5天 warmup，后3天评估（第6、7天命中，第8天因正样本 999999 在池外必计入分母且未命中 -> Hit@5 = 2/3 = 66.7% < 100%！）
    assert res["eval_days"] == 3
    assert abs(res["hit5_rate"] - 66.7) < 0.2


def test_v24_audit_p0_p1_extract_regressions():
    # 1) 2026-11-27 09:54 福莱翻红卖出条件单
    m_fulai = dict(day="2026-11-27", hm="09:54:26", body="福莱新材，翻红的话把昨天进的T出去")
    r_fulai = E.extract_message(m_fulai)
    assert len(r_fulai) == 1
    assert r_fulai[0]["action"] == "sell" and r_fulai[0]["intent"] == "sell_t"
    assert r_fulai[0]["sell_condition"] == {"type": "pct", "value": 0.0, "op": ">=", "ref": "prev_close", "label": "翻红"}
    assert E.resolve_sell_trigger_price(r_fulai[0]["sell_condition"], 51.89) == 51.89

    # 2) 2026-11-25 14:04/14:09 莱美条件卖单
    m_lm1 = dict(day="2026-11-25", hm="14:04:27", body="莱美0轴附近把先手T出去")
    assert E.extract_message(m_lm1)[0]["sell_condition"]["value"] == 0.0
    m_lm2 = dict(day="2026-11-25", hm="14:09:30", body="莱美0轴附近，-1%以内把昨天的先手出掉哈")
    assert E.extract_message(m_lm2)[0]["sell_condition"]["value"] == -0.01

    # 3) 2026-11-27 10:13 真视通"都不用看"不再误判为 veto
    m_zst = dict(day="2026-11-27", hm="10:13:12", body="真视通都不用看，尾盘肯定是4个点")
    r_zst = E.extract_message(m_zst)
    assert len(r_zst) == 1 and r_zst[0]["action"] == "hold"

    # 4) 2026-11-27 14:30 九阳跑啊 & 10:10 华胜减仓回复绑定
    m_jy = dict(day="2026-11-27", hm="14:30:29", body="九阳跑啊，这位置风险很大")
    assert E.extract_message(m_jy)[0]["action"] == "sell"
    m_hs = dict(day="2026-11-27", hm="10:10:28", body="今天可以减仓吧 > 回复：我在大A搬砖：大哥，华胜今天可以走了吗")
    r_hs = E.extract_message(m_hs)
    assert len(r_hs) == 1 and r_hs[0]["code"] == "600410" and r_hs[0]["action"] == "sell"

    # 5) 2026-11-20 11:47 513310 不生成假 sell_close；09:39 "你们在哪出的"不生成 sell
    m_513 = dict(
        day="2026-11-20",
        hm="11:47:15",
        body="下午开盘，考虑把华胜天成接回来，然后再抄一下513310，假设下午指数反弹不了直接撤退",
    )
    r_513 = {r["code"]: r for r in E.extract_message(m_513)}
    assert r_513["513310"]["action"] == "buy"
    m_ask = dict(day="2026-11-20", hm="09:39:46", body="华胜这开盘就能拉，应该大部分能在0轴附近出吧，你们在哪出的")
    assert all(r["action"] != "sell" for r in E.extract_message(m_ask))


def test_v24_no_intraminute_lookahead_and_mtm_5w():
    # 信号在 09:35，即使 09:35 整根分钟线收盘/最低已跌破限价，也不得用 09:35 信号分钟成交，必须等 09:36+
    fake_m = {
        "600001": {
            "202611260935": {"o": 10.2, "c": 9.5, "h": 10.3, "l": 9.4, "v": 100},
            "202611260936": {"o": 10.1, "c": 10.2, "h": 10.2, "l": 10.0, "v": 100},
        }
    }
    px, tag = VB.limit_trigger_px(fake_m, "600001", "2026-11-26", "09:35:40", 9.60, 11.00)
    assert px is None and tag == "未触及限价"

    # 卖出条件单：09:54 喊翻红(>=10.00)，即使 09:54 整根分钟线收盘已达 10.05，也不得在 09:54 成交；09:55 未翻红(h=9.95)，09:58 翻红(h=10.05) -> 应在 09:58 成交
    fake_m2 = {
        "600001": {
            "202611260954": {"o": 9.8, "c": 10.05, "h": 10.08, "l": 9.75, "v": 100},
            "202611260955": {"o": 9.85, "c": 9.90, "h": 9.95, "l": 9.85, "v": 100},
            "202611260958": {"o": 9.95, "c": 10.02, "h": 10.05, "l": 9.95, "v": 100},
        }
    }
    spx, shm = VB.sell_trigger_px(fake_m2, "600001", "2026-11-26", "09:54:26", 10.00)
    assert spx == 10.00 and shm == "09:58:00"

    # 5w 盯市回撤测试：持仓期间某日收盘价暴跌 -20%，即使最终平仓微赚，mdd_pct 必须反映盘中持仓浮亏
    tb = [dict(bday="2026-11-20", sday="2026-11-24", shm="14:00", code="600001", pbuy=10.0, psell_he=10.2, psell_me=10.2, he=1.8, me=1.8, filtered=False)]
    dq = {"600001": {"2026-11-20": {"c": 10.0}, "2026-11-23": {"c": 8.0}, "2026-11-24": {"c": 10.2}}}
    s5 = VB.simulate_5w_account(tb, cfg={"total_capital": 50000, "per_trade_budget": 10000}, dq=dq)
    assert s5["me"]["mdd_pct"] < -3.0


def test_v24_intraday_follow_sell_cond_and_t1_retry(tmp_path, monkeypatch):
    assert not hasattr(IF, "_touched_since")
    pos_file = tmp_path / "paper_positions.json"
    cur_file = tmp_path / "follow_cur.json"
    csv_file = tmp_path / "trades.csv"
    jl_file = tmp_path / "trades.jsonl"
    hb_file = tmp_path / "hb.json"
    monkeypatch.setattr(IF, "POS_FILE", str(pos_file))
    monkeypatch.setattr(IF, "CUR_FILE", str(cur_file))
    monkeypatch.setattr(IF, "TRADES_CSV", str(csv_file))
    monkeypatch.setattr(IF, "TRADES_JSONL", str(jl_file))
    monkeypatch.setattr(IF, "HEARTBEAT_FILE", str(hb_file))

    # 昨日底仓 605488(pre=51.89) + 今日新仓 002771(T+1锁定)
    IF.atomic_json(str(pos_file), {
        "605488": {"name": "福莱", "cost": 49.0, "qty": 200, "date": "2026-11-26", "note": "引擎跟单"},
        "002771": {"name": "真视通", "cost": 18.0, "qty": 400, "date": "2026-11-27", "note": "引擎跟单"},
    })
    fake_rows = [
        {"day": "2026-11-27", "hm": "09:54:26", "code": "605488", "alias": "福莱", "action": "sell", "intent": "sell_t", "sell_condition": {"type": "pct", "value": 0.0, "op": ">=", "ref": "prev_close"}, "text": "福莱翻红T出去"},
        {"day": "2026-11-27", "hm": "09:50:00", "code": "002771", "alias": "真视通", "action": "sell", "intent": "sell_close", "text": "真视通出掉"},
    ]
    monkeypatch.setattr(E, "collect", lambda days=None: fake_rows)
    monkeypatch.setattr(IF, "load_cfg", lambda: dict(total_capital=50000, per_trade_budget=12000, max_positions=4, max_lots_per_stock=2, only_mainboard=True, hard_stop_loss_pct=-8.0, stop_only_when_silent=True, silence_timeout_days=3, anchor_sell_ratio=0.5, alpha_cutoff_hm="1400"))

    # 1) 09:55 福莱现价 50.39 (< 51.89 未翻红) -> 不卖（不写 done_keys）；真视通 T+1 锁定 -> 明确终止当日卖出信号（写入 done_keys）
    q1 = {
        "605488": {"p": 50.39, "pre": 51.89, "hi": 51.0, "lo": 49.5, "vwap": 50.2, "pos": 50.0, "dev_vwap": 0.3, "lim_up": 57.08, "lim_down": 46.70, "bid1_vol": 100.0},
        "002771": {"p": 18.50, "pre": 18.00, "hi": 18.8, "lo": 17.9, "vwap": 18.3, "pos": 60.0, "dev_vwap": 1.0, "lim_up": 19.80, "lim_down": 16.20, "bid1_vol": 100.0},
    }
    monkeypatch.setattr(IF, "quote", lambda c: q1.get(c))
    IF._run_main(IF.datetime.datetime(2026, 11, 27, 9, 55, 0), dry=False, day_override=None)
    p1 = json.load(open(pos_file))
    c1 = json.load(open(cur_file))
    assert p1["605488"]["qty"] == 200
    assert not any("605488" in k for k in c1["done"])
    assert any("002771" in k for k in c1["done"])

    # 2) 10:02 福莱现价 52.10 (>= 51.89 翻红!) -> 执行早盘拆半卖 100 股
    q1["605488"]["p"] = 52.10
    IF._run_main(IF.datetime.datetime(2026, 11, 27, 10, 2, 0), dry=False, day_override=None)
    p2 = json.load(open(pos_file))
    assert p2["605488"]["qty"] == 100


def test_v24_closing_day_override_dry_and_sync_stale_fail(tmp_path, monkeypatch):
    # 1) closing_check.execute_close(day_override=...) 强制 dry=True 禁写实盘文件
    pap = tmp_path / "paper_positions.json"
    pap.write_text(json.dumps({"600410": {"name": "华胜", "cost": 18.0, "qty": 200, "date": "2026-11-25", "note": "手工"}}), encoding="utf-8")
    monkeypatch.setattr(CC, "BASE", str(tmp_path))
    monkeypatch.setattr(CC, "quote", lambda cs: {"600410": {"px": 16.0, "pre": 18.0, "open": 17.5, "high": 17.5, "low": 15.9, "lim_up": 19.8, "name": "华胜"}})
    monkeypatch.setattr(IF, "quote", lambda c: {"p": 16.0, "pre": 18.0, "lim_down": 16.2, "bid1_vol": 100.0})
    CC.execute_close(day_override="2026-11-27")
    assert json.loads(pap.read_text(encoding="utf-8"))["600410"]["qty"] == 200

    # 2) sync_daily_qfq 返回陈旧数据（未含 latest_mkt_day）时必须抛 RuntimeError 阻断下游
    import sync_daily_qfq as SDQ
    dq_file = tmp_path / "daily_qfq.json"
    dq_file.write_text(json.dumps({"600410": {"2026-11-25": {"o": 10.0, "c": 10.0, "h": 10.0, "l": 10.0}}}), encoding="utf-8")
    monkeypatch.setattr(SDQ, "DQ_PATH", str(dq_file))
    monkeypatch.setattr(SDQ, "ALIAS_PATH", str(tmp_path / "no_alias.json"))
    monkeypatch.setattr(SDQ, "LOCK_PATH", str(tmp_path / "sdq.lock"))
    monkeypatch.setattr(SDQ.DEV, "load_benchmarks", lambda refresh=True: {"sh000001": {"2026-11-27": {"c": 3400.0}}})
    monkeypatch.setattr(SDQ, "_fetch_one", lambda c, cnt: (c, {"2026-11-26": {"o": 10.0, "c": 10.0, "h": 10.0, "l": 10.0}}))
    with pytest.raises(RuntimeError):
        SDQ.sync(target_day="2026-11-27")


def test_watchlist_auto_alias_and_no_blind_buy(tmp_path, monkeypatch):
    import watchlist as WL
    alias_tmp = tmp_path / "alias.json"
    alias_tmp.write_text("{}", encoding="utf-8")
    wl_tmp = tmp_path / "watchlist.json"
    monkeypatch.setattr(WL, "ALIAS_PATH", str(alias_tmp))
    monkeypatch.setattr(WL, "WATCHLIST_PATH", str(wl_tmp))
    monkeypatch.setattr(E, "ALIAS_PATH", str(alias_tmp))
    monkeypatch.setattr(E, "ALIAS", {})
    monkeypatch.setattr(E, "msgs", lambda d: [{"day": "2026-12-03", "hm": "09:00:59", "body": "兄弟们早上好，华映科技，皖通科技，奥雅股份也可以先加入自选观察"}])

    res = WL.sync_watchlist(["2026-12-03"], write=True)
    added = res["added_aliases"]
    assert added["华映科技"] == "000536"
    assert added["皖通科技"] == "002331"
    assert added["奥雅股份"] == "300949"
    # 只盯不买：该消息绝不生成 buy 指令
    ext = E.extract_message({"day": "2026-12-03", "hm": "09:00:59", "body": "兄弟们早上好，华映科技，皖通科技，奥雅股份也可以先加入自选观察"})
    assert all(r["action"] != "buy" for r in ext)


def test_essay_verify_generates_report(tmp_path, monkeypatch):
    import essay_verify as EV
    out_md = tmp_path / "小作文验证报告.md"
    monkeypatch.setattr(EV, "OUT_MD", str(out_md))
    EV.main()
    txt = out_md.read_text(encoding="utf-8")
    assert "大哥晚间小作文预判 vs 次日实际走势验证" in txt
    assert "偏防守/偏空日" in txt


def test_nextday_forecast_predict_and_verify_loop(tmp_path, monkeypatch):
    import nextday_forecast as NF
    # 构造 10 日内逼近 100% 异动红线的合成股票，验证事前能预判出异动监管区，次日下跌后能核验并核对原因一致性
    dq = {
        "600001": {
            f"2026-11-{10+i:02d}": {"o": 10.0 * (1.1 ** i), "c": 10.0 * (1.1 ** i), "h": 10.0 * (1.1 ** i), "l": 10.0 * (1.1 ** i)}
            for i in range(8)
        }
    }
    dq["600001"]["2026-11-18"] = {"o": 18.0, "c": 17.5, "h": 18.5, "l": 17.5}
    sh = {f"2026-11-{10+i:02d}": {"o": 3500.0, "c": 3500.0, "h": 3500.0, "l": 3500.0} for i in range(9)}
    dev_eng = DEV.DeviationEngine(stock_daily=dq, bench_daily={"sh000001": sh}, auto_fetch=False)

    pred = NF.predict_stock_risks("600001", "甲股", "2026-11-17", "2026-11-18", dq, sh, dev_eng, crowd_cnt=2)
    assert any("异动监管区" in t for t in pred["predicted_tags"])

    monkeypatch.setattr(E, "collect", lambda days=None: [])
    ver = NF.verify_past_forecasts([pred], "2026-11-18", dq, sh, dev_eng)
    assert len(ver) == 1
    assert ver[0]["verified"] is True
    assert "命中" in ver[0]["verdict"]


def test_shadow_pick_verify_diagnoses_misses(tmp_path, monkeypatch):
    import shadow_pick as SP
    sf = tmp_path / "shadow.jsonl"
    om = tmp_path / "shadow.md"
    monkeypatch.setattr(SP, "SHADOW_FILE", str(sf))
    monkeypatch.setattr(SP, "OUT_MD", str(om))
    SP._save_shadow([
        {
            "target_day": "2026-12-03",
            "stage": "auction_0926",
            "created_at": "2026-12-03T09:26:30",
            "picks": [{"code": "600001", "name": "甲股", "prob": 0.9, "headroom_pct": 20.0, "gap_pct": 6.0}],
            "all_ranks": {"000536": {"rank": 7, "prob": 0.72, "hr": 76.8}},
            "verified": False,
        }
    ])
    monkeypatch.setattr(E, "collect", lambda days=None: [
        {"day": "2026-12-03", "hm": "09:35:00", "code": "000536", "alias": "华映科技", "action": "buy", "eligible_follow": True}
    ])
    ver = SP.verify("2026-12-03")
    assert len(ver) == 1
    assert ver[0]["hit_cnt"] == 0 and ver[0]["bro_buy_cnt"] == 1
    assert "排第7名" in ver[0]["missed_bro"][0]["why"]
    SP.write_report()
    assert "独立影子选股" in om.read_text(encoding="utf-8")


def test_concentration_guard_and_weekly_retro(tmp_path, monkeypatch):
    # 1) 验证 closing_check.main() 对单票重仓 (>=40%) 与薄利润垫 (<2%) 亮红灯
    pos_f = tmp_path / "data" / "positions.json"
    pos_f.parent.mkdir(parents=True, exist_ok=True)
    pos_f.write_text(json.dumps({"605488": {"name": "福莱新材", "qty": 600, "cost": 50.135, "date": "2026-12-02"}}), encoding="utf-8")
    monkeypatch.setattr(CC, "BASE", str(tmp_path))
    monkeypatch.setattr(CC, "quote", lambda cs: {"605488": {"px": 50.5, "pre": 51.0, "open": 51.0, "high": 51.5, "low": 50.0, "name": "福莱新材"}})
    CC.main()
    import datetime as _dt
    chk_md = (tmp_path / f"收盘前检查-{_dt.date.today().isoformat()}.md").read_text(encoding="utf-8")
    assert "⚠️重仓" in chk_md and "⚠️薄垫" in chk_md

    # 2) 验证 weekly_retro 生成周度复盘报告
    import weekly_retro as WR
    out_wr = tmp_path / "wr.md"
    monkeypatch.setattr(WR, "OUT_MD", str(out_wr))
    WR.main()
    assert "每周错因复盘与系统优化提案" in out_wr.read_text(encoding="utf-8")


def test_extract_1203_fulai_sell_half():
    m = dict(day="2026-12-03", hm="14:50:33", body="福莱先降一下仓位，可以考虑出先手的一半，明天有回流再干回来")
    res = E.extract_message(m)
    assert len(res) == 1 and res[0]["code"] == "605488"
    assert res[0]["action"] == "sell" and res[0]["intent"] == "sell_t"

