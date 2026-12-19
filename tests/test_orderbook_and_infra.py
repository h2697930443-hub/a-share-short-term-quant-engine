#!/usr/bin/env python3
"""五档盘口解析、涨跌停边界、监控信号与运维健康状态机单元测试。"""
import datetime
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "engine")
for p in (ROOT, ENGINE):
    if p not in sys.path:
        sys.path.insert(0, p)

import intraday_watch
import limits
import ops_status
import orderbook_capture as ob


def _make_gtimg_line(
    code="002771",
    name="真视通",
    px=19.34,
    pre=18.73,
    open_px=17.65,
    vol_shou=10000,
    outer_vol=6000,
    inner_vol=4000,
    bids=None,
    asks=None,
    ts="20261126141136",
    hi=19.50,
    lo=17.41,
    amt_wan=1900.0,
    turnover_pct=12.5,
    circ_mv_yi=34.93,
    tot_mv_yi=40.57,
    lim_up="20.60",
    lim_dn="16.86",
):
    bids = bids or [(19.34, 100), (19.33, 200), (19.32, 300), (19.31, 400), (19.30, 500)]
    asks = asks or [(19.35, 50), (19.36, 100), (19.37, 150), (19.38, 200), (19.39, 250)]
    f = [""] * 50
    f[0] = "51"
    f[1] = name
    f[2] = code
    f[3] = f"{px:.2f}"
    f[4] = f"{pre:.2f}"
    f[5] = f"{open_px:.2f}"
    f[6] = str(vol_shou)
    f[7] = str(outer_vol)
    f[8] = str(inner_vol)
    for i in range(5):
        bp, bv = bids[i] if i < len(bids) else (0.0, 0)
        ap, av = asks[i] if i < len(asks) else (0.0, 0)
        f[9 + 2 * i] = f"{bp:.2f}"
        f[10 + 2 * i] = str(bv)
        f[19 + 2 * i] = f"{ap:.2f}"
        f[20 + 2 * i] = str(av)
    f[30] = ts
    f[33] = f"{hi:.2f}"
    f[34] = f"{lo:.2f}"
    f[37] = f"{amt_wan:.2f}"
    f[38] = f"{turnover_pct:.2f}"
    f[44] = f"{circ_mv_yi:.2f}"
    f[45] = f"{tot_mv_yi:.2f}"
    f[47] = str(lim_up)
    f[48] = str(lim_dn)
    prefix = "sh" if code[0] in "56" else "sz"
    return f'v_{prefix}{code}="' + "~".join(f) + '";'


def test_parse_gtimg_normal_stock():
    line = _make_gtimg_line()
    d = ob.parse_gtimg_line(line)
    assert d is not None
    assert d["code"] == "002771"
    assert d["name"] == "真视通"
    assert d["ts"] == "20261126141136"
    assert d["px"] == pytest.approx(19.34)
    assert d["pre"] == pytest.approx(18.73)
    assert d["vwap"] == pytest.approx(1900.0 * 1e4 / (10000 * 100))  # 19.00
    assert d["pct"] == pytest.approx((19.34 / 18.73 - 1) * 100)
    assert d["dev_vwap"] == pytest.approx((19.34 / 19.0 - 1) * 100)
    assert d["pos"] == pytest.approx((19.34 - 17.41) / (19.50 - 17.41) * 100)
    assert d["in_sweet_mv"] is True
    assert len(d["bids"]) == 5 and len(d["asks"]) == 5
    assert d["bid_depth_yuan"] > d["ask_depth_yuan"]
    assert d["bid_ask_ratio"] == pytest.approx(d["bid_depth_yuan"] / d["ask_depth_yuan"])
    assert 0 < d["book_imbalance"] < 1
    assert d["outer_ratio"] == pytest.approx(0.6)
    assert d["is_limit_up"] is False
    assert d["is_limit_down"] is False
    assert d["seal_amt_yuan"] == 0.0
    assert d["seal_lt_1yi_warn"] is False
    assert d["ceil_ask_amt_yuan"] == 0.0
    assert d["floor_seal_amt_yuan"] == 0.0


def test_parse_gtimg_one_word_limit_down():
    line = _make_gtimg_line(
        code="002685",
        name="华东重机",
        px=7.20,
        pre=8.00,
        open_px=7.20,
        hi=7.20,
        lo=7.20,
        bids=[(0.0, 0)] * 5,
        asks=[(7.20, 50000), (0.0, 0), (0.0, 0), (0.0, 0), (0.0, 0)],
        circ_mv_yi=75.0,
        lim_up="8.80",
        lim_dn="7.20",
    )
    d = ob.parse_gtimg_line(line)
    assert d["is_limit_down"] is True
    assert d["is_limit_up"] is False
    assert d["in_sweet_mv"] is False
    assert d["pos"] == 50.0  # hi == lo
    assert d["floor_seal_amt_yuan"] == pytest.approx(50000 * 100 * 7.20)
    assert d["bid_depth_yuan"] == 0.0
    assert d["book_imbalance"] == pytest.approx(-1.0)


def test_parse_gtimg_limit_up_seal_lt_1yi_warn():
    # 涨停价 20.60, 买一 30000 手 => 30000 * 100 * 20.60 = 61,800,000 < 1亿
    line_weak = _make_gtimg_line(
        px=20.60,
        bids=[(20.60, 30000), (20.59, 100), (20.58, 100), (20.57, 100), (20.56, 100)],
        asks=[(0.0, 0)] * 5,
        lim_up="20.60",
    )
    d_weak = ob.parse_gtimg_line(line_weak)
    assert d_weak["is_limit_up"] is True
    assert d_weak["seal_amt_yuan"] == pytest.approx(61_800_000.0)
    assert d_weak["seal_lt_1yi_warn"] is True

    # 买一 60000 手 => 123,600,000 >= 1亿
    line_strong = _make_gtimg_line(
        px=20.60,
        bids=[(20.60, 60000), (20.59, 100), (20.58, 100), (20.57, 100), (20.56, 100)],
        asks=[(0.0, 0)] * 5,
        lim_up="20.60",
    )
    d_strong = ob.parse_gtimg_line(line_strong)
    assert d_strong["is_limit_up"] is True
    assert d_strong["seal_amt_yuan"] == pytest.approx(123_600_000.0)
    assert d_strong["seal_lt_1yi_warn"] is False


def test_parse_gtimg_ceil_ask_amt_and_limit_fallback():
    # 未涨停但涨停价出现在卖三，且 f[47]/f[48] 为空时回退 limits.limit_price
    line = _make_gtimg_line(
        code="300750",
        px=23.80,
        pre=20.00,  # 20% 创业板涨停价 24.00, 跌停价 16.00
        asks=[(23.85, 10), (23.95, 20), (24.00, 2500), (0.0, 0), (0.0, 0)],
        lim_up="",
        lim_dn="",
    )
    d = ob.parse_gtimg_line(line)
    assert d["lim_up"] == pytest.approx(24.00)
    assert d["lim_dn"] == pytest.approx(16.00)
    assert d["is_limit_up"] is False
    assert d["ceil_ask_amt_yuan"] == pytest.approx(2500 * 100 * 24.00)
    assert ob.parse_gtimg_line("invalid") is None


def test_limits_round_half_up_and_boards():
    # 10% 主板
    assert limits.limit_price(10.00, "000001") == 11.00
    assert limits.limit_price(10.00, "600519") == 11.00
    assert limits.limit_down(10.00, "600519") == 9.00
    # 20% 创业板 / 科创板
    assert limits.limit_price(10.00, "300750") == 12.00
    assert limits.limit_price(10.00, "301001") == 12.00
    assert limits.limit_price(10.00, "688001") == 12.00
    assert limits.limit_down(10.00, "688001") == 8.00
    # 四舍五入到分（round half up）：10.05*1.1=11.055 -> 11.06, 10.25*1.1=11.275 -> 11.28
    assert limits.limit_price(10.05, "000001") == 11.06
    assert limits.limit_price(10.25, "000001") == 11.28
    assert limits.limit_price(10.45, "600000") == 11.50
    assert limits.limit_price(0, "000001") is None


def test_ops_status_before_schedule_no_false_alarm(tmp_path):
    base_dir = tmp_path / "proj"
    data_dir = base_dir / "data"
    biaoge_dir = data_dir / "cache" / "biaoge"
    biaoge_dir.mkdir(parents=True)

    # 昨日（2026-11-25 周三）有产出，今日（2026-11-26 周四）尚未生成
    (base_dir / "收盘前检查-2026-11-25.md").write_text("ok", encoding="utf-8")
    (biaoge_dir / "2026-11-25-ladder.json").write_text("{}", encoding="utf-8")

    closing_plist = {
        "Label": "cn.short.closing",
        "StartCalendarInterval": [{"Hour": 14, "Minute": 45, "Weekday": w} for w in range(1, 6)],
    }
    biaoge_plist = {
        "Label": "cn.short.biaoge",
        "StartCalendarInterval": [{"Hour": 20, "Minute": 30, "Weekday": w} for w in range(1, 6)],
    }

    # 14:15 尚未到 14:45+10 与 20:30+10 -> 不误报 ⚠️
    now_intraday = datetime.datetime(2026, 11, 26, 14, 15, 0)
    row_close = ops_status.evaluate_job(closing_plist, so=600, st="11-25 14:45", now=now_intraday, data_dir=str(data_dir))
    row_biaoge = ops_status.evaluate_job(biaoge_plist, so=84, st="11-25 21:26", now=now_intraday, data_dir=str(data_dir))
    assert row_close[2] == "⏳" and row_close[3] == "未到点(昨已产出)"
    assert row_biaoge[2] == "⏳" and row_biaoge[3] == "未到点(昨已产出)"

    # 15:00 已过 14:45+10 且今日无收盘前检查产物 -> 正常报警 ⚠️
    now_after = datetime.datetime(2026, 11, 26, 15, 0, 0)
    row_close_late = ops_status.evaluate_job(closing_plist, so=600, st="11-26 14:46", now=now_after, data_dir=str(data_dir))
    assert row_close_late[2] == "⚠️" and row_close_late[3] == "跑了但无产出"

    # 今日产物补齐后 -> ✅
    (base_dir / "收盘前检查-2026-11-26.md").write_text("today ok", encoding="utf-8")
    row_close_ok = ops_status.evaluate_job(closing_plist, so=600, st="11-26 14:46", now=now_after, data_dir=str(data_dir))
    assert row_close_ok[2] == "✅"


def test_intraday_watch_signals_and_load(tmp_path, monkeypatch):
    # 测试封单跌破1亿 & 尾盘大单异动
    item_pos = {"code": "605488", "name": "福莱新", "prev_low": 47.0, "pos": 200}
    c_seal = {
        "p": 54.57,
        "pre": 49.61,
        "vwap": 52.00,
        "vol": 500000,
        "lim_up": 54.57,
        "is_limit_up": True,
        "seal_amt_yuan": 50_000_000.0,
    }
    ev_seal = intraday_watch.evaluate_tick(
        item_pos, c_seal, None, 1000.0, {}, now_dt=datetime.datetime(2026, 11, 26, 14, 10, 0)
    )
    assert any(tag == "封单跌破1亿" for tag, _ in ev_seal)

    p0_tail = {"p": 50.00, "vwap": 49.50, "vol": 400000}
    c_tail = {
        "p": 49.60,
        "pre": 49.61,
        "vwap": 49.50,
        "vol": 416000,
        "lim_up": 54.57,
        "is_limit_up": False,
        "seal_amt_yuan": 0.0,
    }
    ev_tail = intraday_watch.evaluate_tick(
        item_pos, c_tail, p0_tail, 1003.0, {}, now_dt=datetime.datetime(2026, 11, 26, 14, 35, 0)
    )
    assert any(tag == "尾盘大单异动" for tag, _ in ev_tail)

    # 测试 load() 合并 paper_positions.json 与 data/positions.json
    wl_p = tmp_path / "watchlist.json"
    pp_p = tmp_path / "paper_positions.json"
    dp_p = tmp_path / "positions.json"
    wl_p.write_text(json.dumps([{"code": "002771", "name": "真视通", "prev_low": 12.2, "cost": 0, "pos": 0}]), encoding="utf-8")
    pp_p.write_text(json.dumps({"605488": {"name": "福莱新", "cost": 49.04, "qty": 200}}), encoding="utf-8")
    dp_p.write_text(json.dumps({"002771": {"name": "真视通", "cost": 18.0, "qty": 300}}), encoding="utf-8")

    monkeypatch.setattr(intraday_watch, "WATCH", str(wl_p))
    monkeypatch.setattr(intraday_watch, "PAPER_POS", str(pp_p))
    monkeypatch.setattr(intraday_watch, "DATA_POS", str(dp_p))
    merged = {x["code"]: x for x in intraday_watch.load()}
    assert merged["605488"]["pos"] == 200
    assert merged["002771"]["pos"] == 300
