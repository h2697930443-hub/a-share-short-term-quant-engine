import datetime
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
READER = "/home/user/feishu-groups-mac-reader"
for p in (ROOT, READER):
    if p not in sys.path:
        sys.path.insert(0, p)

import feishu_watchd as fw
import intraday_watch as iw


def _setup_empty_pos(monkeypatch, direct_push=True):
    monkeypatch.setattr(fw, "_load_positions", lambda: {})
    monkeypatch.setattr(iw, "DATA_POS", "/tmp/nonexistent_positions_guard_test.json")
    monkeypatch.setattr(iw, "_estimate_full_day_turnover_yi", lambda now_dt=None: 16000.0)
    monkeypatch.setattr(iw, "_calc_pre_3d_pct", lambda code, today_str: 5.0)
    monkeypatch.setattr(iw, "BROTHER_DIRECT_PUSH", direct_push)


def test_today_msg_zero_push_with_empty_pos(tmp_path, monkeypatch):
    _setup_empty_pos(monkeypatch)
    archive_dir = tmp_path / "oc_REDACTED_CHAT_ID"
    archive_dir.mkdir(parents=True)
    day_file = archive_dir / "2026-12-16.jsonl"
    row = {
        "text": "新帖\n发布时间： 2026-12-16 09:57:45\n情绪这会在回暖修复，常山今天大概率也要翘的，圣阳继续埋伏",
        "ts": 1797386328261,
    }
    day_file.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")

    monkeypatch.setattr(iw, "ARCHIVE_BASE", str(tmp_path))
    monkeypatch.setattr(
        iw,
        "quote",
        lambda codes: {
            "000158": {"pre": 22.66, "p": 20.39},
            "002580": {"pre": 15.50, "p": 15.29},
        },
    )
    pushed = []
    monkeypatch.setattr(iw, "push", lambda title, body: pushed.append((title, body)))

    cnt = iw.poll_brother_archive(
        set(),
        init_only=False,
        now_dt=datetime.datetime(2026, 12, 16, 9, 58, 0),
    )
    assert cnt == 0
    assert pushed == []


def test_limit_down_hard_block(monkeypatch):
    _setup_empty_pos(monkeypatch)
    adv = fw.build_action_advice(
        "常山低吸一笔",
        msg_time="2026-12-16 10:05:00",
        pre_close=22.66,
        stock_name="常山北明",
        cur_price=20.39,
        cur_pct=-10.02,
    )
    assert adv.startswith("🔴【跳过】")
    assert "严禁接飞刀" in adv


def test_multi_stock_sentence_no_cross_contamination(tmp_path, monkeypatch):
    _setup_empty_pos(monkeypatch)
    archive_dir = tmp_path / "oc_REDACTED_CHAT_ID"
    archive_dir.mkdir(parents=True)
    day_file = archive_dir / "2026-12-16.jsonl"
    row = {
        "text": "新帖\n发布时间： 2026-12-16 10:15:00\n常山继续拿着，圣阳水下-3%可以低吸一笔",
        "ts": 1797387300000,
    }
    day_file.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")

    monkeypatch.setattr(iw, "ARCHIVE_BASE", str(tmp_path))
    monkeypatch.setattr(
        iw,
        "quote",
        lambda codes: {
            "000158": {"pre": 22.66, "p": 20.39},
            "002580": {"pre": 15.50, "p": 15.29},
        },
    )
    pushed = []
    monkeypatch.setattr(iw, "push", lambda title, body: pushed.append((title, body)))

    cnt = iw.poll_brother_archive(
        set(),
        init_only=False,
        now_dt=datetime.datetime(2026, 12, 16, 10, 15, 20),
    )
    assert cnt == 1
    assert len(pushed) == 1
    title, body = pushed[0]
    assert title == "操盘·圣阳"
    assert "15.11~15.19" in body
    assert "常山" not in body


def test_vague_buy_requires_price_or_live_quote(monkeypatch):
    _setup_empty_pos(monkeypatch)
    no_price_adv = fw.build_action_advice(
        "圣阳可以上",
        msg_time="2026-12-16 10:20:00",
        pre_close=None,
        stock_name="圣阳股份",
        cur_price=None,
        cur_pct=None,
    )
    assert no_price_adv.startswith("⚪【纯观察】")

    with_price_adv = fw.build_action_advice(
        "圣阳可以上",
        msg_time="2026-12-16 10:20:00",
        pre_close=15.50,
        stock_name="圣阳股份",
        cur_price=15.29,
        cur_pct=-1.35,
    )
    assert with_price_adv.startswith("🟡【半仓买】")
    assert "15.29" in with_price_adv


def test_empty_pos_sell_signals_stay_silent(tmp_path, monkeypatch):
    _setup_empty_pos(monkeypatch)
    archive_dir = tmp_path / "oc_REDACTED_CHAT_ID"
    archive_dir.mkdir(parents=True)
    day_file = archive_dir / "2026-12-16.jsonl"
    rows = [
        {"text": "新帖\n发布时间： 2026-12-16 09:27:32\n梦网科技，考虑挂跌停出", "ts": 1797384487794},
        {"text": "新帖\n发布时间： 2026-12-16 09:36:57\n荣联翘板了，你们还有的先出了", "ts": 1797385040986},
    ]
    day_file.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    monkeypatch.setattr(iw, "ARCHIVE_BASE", str(tmp_path))
    monkeypatch.setattr(
        iw,
        "quote",
        lambda codes: {
            "002123": {"pre": 7.43, "p": 6.86},
            "002642": {"pre": 12.44, "p": 11.20},
        },
    )
    pushed = []
    monkeypatch.setattr(iw, "push", lambda title, body: pushed.append((title, body)))

    cnt = iw.poll_brother_archive(
        set(),
        init_only=False,
        now_dt=datetime.datetime(2026, 12, 16, 9, 37, 10),
    )
    assert cnt == 0
    assert pushed == []


def test_holding_pos_sells_never_dropped_on_clause_split(tmp_path, monkeypatch):
    pos = {
        "000158": {"name": "常山北明", "qty": 300, "avail_qty": 300, "cost": 24.68, "date": "2026-12-14"},
        "002123": {"name": "梦网科技", "qty": 500, "avail_qty": 500, "cost": 8.47, "date": "2026-12-14"},
        "002642": {"name": "荣联科技", "qty": 300, "avail_qty": 300, "cost": 13.80, "date": "2026-12-11"},
    }
    monkeypatch.setattr(fw, "_load_positions", lambda: pos)
    pos_file = tmp_path / "positions.json"
    pos_file.write_text(json.dumps(pos, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(iw, "DATA_POS", str(pos_file))
    monkeypatch.setattr(iw, "ARCHIVE_BASE", str(tmp_path))
    monkeypatch.setattr(iw, "BROTHER_DIRECT_PUSH", True)
    monkeypatch.setattr(iw, "_estimate_full_day_turnover_yi", lambda now_dt=None: 13500.0)
    monkeypatch.setattr(iw, "_calc_pre_3d_pct", lambda code, today_str: 0.0)
    monkeypatch.setattr(
        iw,
        "quote",
        lambda codes: {
            "000158": {"pre": 20.39, "p": 18.94},
            "002123": {"pre": 7.43, "p": 6.69},
            "002642": {"pre": 12.44, "p": 11.20},
        },
    )

    archive_dir = tmp_path / "oc_REDACTED_CHAT_ID"
    archive_dir.mkdir(parents=True)

    # Case 1 & 2 on 2026-12-16 morning (polled in real time within 300s window)
    (archive_dir / "2026-12-16.jsonl").write_text(
        "\n".join([
            json.dumps({"text": "新帖\n发布时间： 2026-12-16 09:27:32\n梦网科技，考虑挂跌停出", "ts": 1797384487794}, ensure_ascii=False),
            json.dumps({"text": "新帖\n发布时间： 2026-12-16 09:36:57\n荣联翘板了，你们还有的先出了", "ts": 1797385040986}, ensure_ascii=False),
        ]) + "\n",
        encoding="utf-8",
    )
    pushed_16 = []
    seen_16 = set()
    monkeypatch.setattr(iw, "push", lambda t, b: pushed_16.append((t, b)))
    iw.poll_brother_archive(seen_16, init_only=False, now_dt=datetime.datetime(2026, 12, 16, 9, 28, 0))
    iw.poll_brother_archive(seen_16, init_only=False, now_dt=datetime.datetime(2026, 12, 16, 9, 37, 10))
    assert len(pushed_16) == 2
    assert any("梦网科技" in b and "卖" in b for _, b in pushed_16)
    assert any("荣联科技" in b and "卖" in b for _, b in pushed_16)

    # Case 3 on 2026-12-17 afternoon: 常山北明，考虑直接撤退了
    (archive_dir / "2026-12-17.jsonl").write_text(
        json.dumps({"text": "新帖\n发布时间： 2026-12-17 13:28:08\n常山北明，考虑直接撤退了", "ts": 1797485288000}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    pushed_17 = []
    monkeypatch.setattr(iw, "push", lambda t, b: pushed_17.append((t, b)))
    cnt_17 = iw.poll_brother_archive(set(), init_only=False, now_dt=datetime.datetime(2026, 12, 17, 13, 28, 20))
    assert cnt_17 == 1
    assert "常山北明" in pushed_17[0][1] and ("全卖" in pushed_17[0][1] or "卖" in pushed_17[0][1])


def test_1259_lunch_buy_blocked(tmp_path, monkeypatch):
    _setup_empty_pos(monkeypatch)
    archive_dir = tmp_path / "oc_REDACTED_CHAT_ID"
    archive_dir.mkdir(parents=True)
    (archive_dir / "2026-12-16.jsonl").write_text(
        json.dumps({"text": "新帖\n发布时间： 2026-12-16 12:59:35\n光迅科技，开盘可以考虑吸一点，建个仓", "ts": 1797397175000}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(iw, "ARCHIVE_BASE", str(tmp_path))
    monkeypatch.setattr(iw, "quote", lambda codes: {"002281": {"pre": 106.89, "p": 105.80}})
    pushed = []
    monkeypatch.setattr(iw, "push", lambda t, b: pushed.append((t, b)))
    cnt = iw.poll_brother_archive(set(), init_only=False, now_dt=datetime.datetime(2026, 12, 16, 12, 59, 45))
    assert cnt == 1
    assert "🔴【跳过】" in pushed[0][1] and "不开新仓" in pushed[0][1]


def test_shrunk_market_and_3d_acceleration_gates(monkeypatch):
    _setup_empty_pos(monkeypatch)
    adv_shrunk = fw.build_action_advice(
        "圣阳水下-3%可以低吸一笔",
        msg_time="2026-12-17 10:10:00",
        pre_close=15.50,
        stock_name="圣阳股份",
        cur_price=15.05,
        cur_pct=-2.90,
        pre_3d_pct=2.0,
        est_market_yi=13514.0,
    )
    assert adv_shrunk.startswith("🔴【跳过】")
    assert "两市缩量" in adv_shrunk

    adv_accel = fw.build_action_advice(
        "五洲新春可以买一笔",
        msg_time="2026-12-17 09:40:00",
        pre_close=64.60,
        stock_name="五洲新春",
        cur_price=65.50,
        cur_pct=1.39,
        pre_3d_pct=21.5,
        est_market_yi=16500.0,
    )
    assert adv_accel.startswith("🔴【跳过】")
    assert "前3日已大涨" in adv_accel


def test_20cm_non_mainboard_silenced_by_alias_and_code(tmp_path, monkeypatch):
    _setup_empty_pos(monkeypatch)
    archive_dir = tmp_path / "oc_REDACTED_CHAT_ID"
    archive_dir.mkdir(parents=True)
    (archive_dir / "2026-12-18.jsonl").write_text(
        json.dumps({"text": "新帖\n发布时间： 2026-12-18 09:38:06\n莱美药业，3个点左右考虑吸一笔", "ts": 1797557886000}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(iw, "ARCHIVE_BASE", str(tmp_path))
    monkeypatch.setattr(iw, "quote", lambda codes: {"300006": {"pre": 6.99, "p": 7.35, "open": 7.36}})
    pushed = []
    monkeypatch.setattr(iw, "push", lambda t, b: pushed.append((t, b)))
    cnt = iw.poll_brother_archive(set(), init_only=False, now_dt=datetime.datetime(2026, 12, 18, 9, 38, 20))
    assert cnt == 0
    assert pushed == []


def test_high_open_gap_over_5pct_blocked(monkeypatch):
    _setup_empty_pos(monkeypatch)
    adv = fw.build_action_advice(
        "圣阳可以买一笔",
        msg_time="2026-12-18 09:35:00",
        pre_close=15.50,
        stock_name="圣阳股份",
        open_pct=5.5,
        cur_price=16.30,
        cur_pct=5.16,
        pre_3d_pct=3.0,
        est_market_yi=16500.0,
        stock_code="002580",
    )
    assert adv.startswith("🔴【跳过】")
    assert "高开" in adv


def test_default_mode_queues_for_ai_review_without_direct_push(tmp_path, monkeypatch):
    _setup_empty_pos(monkeypatch, direct_push=False)
    archive_dir = tmp_path / "oc_REDACTED_CHAT_ID"
    archive_dir.mkdir(parents=True)
    (archive_dir / "2026-12-18.jsonl").write_text(
        json.dumps({"text": "新帖\n发布时间： 2026-12-18 10:05:00\n圣阳股份，水下-2%左右考虑吸一笔", "ts": 1797559500000}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    inbox_file = tmp_path / "brother_inbox.jsonl"
    monkeypatch.setattr(iw, "ARCHIVE_BASE", str(tmp_path))
    monkeypatch.setattr(iw, "BROTHER_INBOX_PATH", str(inbox_file))
    monkeypatch.setattr(iw, "quote", lambda codes: {"002580": {"pre": 15.50, "p": 15.19, "open": 15.40}})
    pushed = []
    monkeypatch.setattr(iw, "push", lambda t, b: pushed.append((t, b)))

    cnt = iw.poll_brother_archive(set(), init_only=False, now_dt=datetime.datetime(2026, 12, 18, 10, 5, 10))
    assert cnt == 0
    assert pushed == []
    lines = inbox_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert "圣阳股份" in rec["text"]
    assert rec["clauses"][0]["code"] == "002580"
