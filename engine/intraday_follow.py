#!/usr/bin/env python3
"""盘中跟单引擎 v2.1（严格 T+1 + 因果信号净化 + 半仓锚定保底/半仓增强退出 + 状态优先幂等落盘）。

经独立对抗审核加固：
1. 严格 A 股 T+1：当日买入仓位（date >= day）绝不在当日平仓；新交易日自动清理隔夜残留 pending_alpha。
2. 停牌与异常零价保护：quote() 强制校验 p > 0 且 pre > 0，并使用 ProxyHandler({}) 真正绕过故障环境代理直连回退。
3. 打板确认单(board_buy)非阻塞轮询：未到涨停板附近(lim*0.985)且在 13:00 前不写入 done_keys，后续冲板可正常捕获。
4. 因果同日 veto：仅当回避信号时间 <= 买入信号时间才拦截，杜绝盘后回放同日未来函数。
5. 状态机防重入与先状态后流水：上午重复喊卖不二次拆半；仅 1 手(100股)无法拆半时直接 100% 同步跟卖保底；
   先原子更新 paper_positions.json 与 data/follow_cur.json，再按幂等键写入 paper_trades.jsonl / paper_trades.csv。
"""
import csv, datetime, fcntl, json, os, sys, urllib.request
import paths
import limits
import extract as E
import deviation as DEV

BASE = paths.BASE
CFG_FILE = os.path.join(BASE, "data", "config.json")
CUR_FILE = os.path.join(BASE, "data", "follow_cur.json")
POS_FILE = os.path.join(BASE, "paper_positions.json")
TRADES_CSV = os.path.join(BASE, "paper_trades.csv")
TRADES_JSONL = os.path.join(BASE, "paper_trades.jsonl")

PROXY = {"http": "http://127.0.0.1:PORT", "https": "http://127.0.0.1:PORT"}
_PROXY_OP = urllib.request.build_opener(urllib.request.ProxyHandler(PROXY))
_PROXY_OP.addheaders = [("User-Agent", "Mozilla/5.0")]
_DIRECT_OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DIRECT_OP.addheaders = [("User-Agent", "Mozilla/5.0")]

SLIP = 0.0003
COM = 0.00025
STAMP = 0.0005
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
            cfg.update(json.load(open(CFG_FILE)))
        except Exception:
            pass
    return cfg


def _realized_pnl() -> float:
    tot = 0.0
    if os.path.exists(TRADES_JSONL):
        for line in open(TRADES_JSONL, encoding="utf-8"):
            try:
                x = json.loads(line)
                if x.get("pnl") is not None:
                    tot += float(x["pnl"])
                elif x.get("cost") and x.get("qty") and x.get("ret") is not None:
                    tot += float(x["cost"]) * int(x["qty"]) * float(x["ret"]) / 100.0
            except Exception:
                continue
    return tot


def _get_lots(h: dict) -> list[dict]:
    if h.get("lots"):
        return [dict(l) for l in h["lots"] if int(l.get("qty", 0)) > 0]
    q = int(h.get("qty", h.get("shares", 0)))
    return [dict(qty=q, cost=float(h["cost"]), date=h.get("date", ""))] if q > 0 else []


def _sync_pos_from_lots(pos: dict, code: str, name: str, lots: list[dict], note: str = "引擎跟单", pa: dict = None):
    lots = [l for l in lots if int(l.get("qty", 0)) > 0]
    if not lots:
        pos.pop(code, None)
        return
    tot_q = sum(int(l["qty"]) for l in lots)
    avg_c = round(sum(int(l["qty"]) * float(l["cost"]) for l in lots) / tot_q, 4)
    min_d = min(l["date"] for l in lots)
    rec = dict(name=name, cost=avg_c, qty=tot_q, date=min_d, note=note, lots=lots)
    if pa:
        rec["pending_alpha"] = pa
    pos[code] = rec


def atomic_json(path: str, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def quote(code: str) -> dict | None:
    sym = ("sh" if code[0] in "56" else "sz") + code
    for op in (_DIRECT_OP, _PROXY_OP):
        try:
            t = op.open(f"https://qt.gtimg.cn/q={sym}", timeout=6).read().decode("gbk", "ignore")
            if '="' not in t:
                continue
            f = t.split('="', 1)[1].rstrip('";\r\n ').split("~")
            if len(f) < 38:
                continue
            p = float(f[3])
            pre = float(f[4])
            # 停牌或集合竞价未开出有效价时 p <= 0，严禁返回 0 价误触发止损或除零崩溃
            if p <= 0 or pre <= 0:
                return None
            hi = float(f[33]) if f[33] else p
            lo = float(f[34]) if f[34] else p
            vol = float(f[6]) if f[6] else 0.0
            amt = float(f[37]) * 1e4 if f[37] else 0.0
            vwap = amt / (vol * 100.0) if vol > 0 else p
            pos = (p - lo) / (hi - lo) * 100.0 if hi > lo else 50.0
            dev_vwap = (p / vwap - 1.0) * 100.0 if vwap > 0 else 0.0
            lim_up = float(f[47]) if len(f) > 47 and f[47] and float(f[47]) > 0 else limits.limit_price(pre, code)
            lim_down = float(f[48]) if len(f) > 48 and f[48] and float(f[48]) > 0 else limits.limit_down(pre, code)
            bid1_vol = float(f[10]) if len(f) > 10 and f[10] else 0.0
            return dict(p=p, pre=pre, hi=hi, lo=lo, vwap=vwap, pos=pos, dev_vwap=dev_vwap, lim_up=lim_up, lim_down=lim_down, bid1_vol=bid1_vol)
        except Exception:
            continue
    return None


def _is_sealed_limit_down(q: dict) -> bool:
    """判定是否一字跌停封死（买一挂单量为 0 且现价处于跌停价，无法卖出成交）。"""
    ld = q.get("lim_down")
    if ld is None or ld <= 0:
        return False
    return q["p"] <= ld + 0.005 and q.get("bid1_vol", 1.0) <= 0.0


def _existing_trade_ids() -> set[str]:
    ids = set()
    if os.path.exists(TRADES_JSONL):
        for line in open(TRADES_JSONL, encoding="utf-8"):
            try:
                r = json.loads(line)
                if r.get("tid"):
                    ids.add(r["tid"])
            except Exception:
                continue
    return ids


def log_trade(day: str, hm: str, code: str, name: str, side: str, px: float, qty: int, note: str, cost_basis: float = None):
    tid = f"{day}|{hm[:5]}|{code}|{side}|{qty}|{note}"
    if tid in _existing_trade_ids():
        return
    amt = round(px * qty, 2)
    ret_pct = None
    pnl_val = None
    if side == "卖出" and cost_basis and cost_basis > 0:
        buy_amt = cost_basis * qty
        sell_amt = px * qty
        buy_fee = max(buy_amt * COM, 5.0) + buy_amt * SLIP
        sell_fee = max(sell_amt * COM, 5.0) + sell_amt * (STAMP + SLIP)
        pnl_val = round((sell_amt - sell_fee) - (buy_amt + buy_fee), 2)
        ret_pct = round(pnl_val / (buy_amt + buy_fee) * 100.0, 3)

    if side == "卖出" and ret_pct is not None:
        rec = dict(
            tid=tid,
            day=day,
            hm=hm,
            code=code,
            name=name,
            side=side,
            sell=round(px, 3),
            qty=int(qty),
            amount=amt,
            buy=round(cost_basis, 3) if cost_basis else None,
            cost=round(cost_basis, 3) if cost_basis else None,
            ret=ret_pct,
            pnl=pnl_val,
            note=note,
        )
        with open(TRADES_JSONL, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # CSV 全量读取后 .tmp 原子替换，保证与文档声明一致的原子性
    rows_csv = []
    if os.path.exists(TRADES_CSV) and os.path.getsize(TRADES_CSV) > 0:
        with open(TRADES_CSV, "r", encoding="utf-8", newline="") as f:
            rows_csv = list(csv.reader(f))
    if not rows_csv:
        rows_csv = [["日期", "时间", "代码", "名称", "方向", "价格", "数量", "金额", "备注"]]
    note_str = f"{note}(净{ret_pct:+.2f}%)" if ret_pct is not None else note
    new_row = [day, hm, code, name, side, f"{px:.2f}", str(qty), f"{amt:.1f}", note_str]
    if new_row not in rows_csv:
        rows_csv.append(new_row)
        tmp_csv = TRADES_CSV + ".tmp"
        with open(tmp_csv, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(rows_csv)
        os.replace(tmp_csv, TRADES_CSV)

    try:
        import orderbook_capture as OBC
        OBC.capture_once(tag=f"exec_{side}", codes=[code])
    except Exception:
        pass


def sell_policy(hm: str):
    h = hm.replace(":", "")[:4]
    if "1300" <= h <= "1500":
        return ("立即100%", "午后窗口：置换检验超额 +1.46pp（p<0.001），全仓同步跟卖")
    return ("半仓锚定+半仓增强", "13:00前窗口：50%立即锚定保底，50%挂保护等反抽/14:00兜底")


def check_ongoing_guards_and_alpha(pos: dict, day: str, now_hm4: str, cfg: dict, dry: bool = False) -> tuple[bool, list[tuple]]:
    """每轮轮询检查：0) 清理跨日残留 pending_alpha；1) 可卖仓位 -8% 硬止损；2) pending_alpha 触发条件。
    返回 (pos_changed, pending_trade_logs) 以保证先原子更新持仓再写流水。
    """
    changed = False
    logs = []
    dev_eng = DEV.DeviationEngine(auto_fetch=False)

    for code in list(pos.keys()):
        h = pos[code]
        # 清理非当日遗留的 pending_alpha（例如前一日因涨停封死留仓过夜）
        pa = h.get("pending_alpha")
        if pa and pa.get("day") != day:
            if not dry:
                h.pop("pending_alpha", None)
                changed = True
            pa = None

        lots = _get_lots(h)
        sellable_lots = [l for l in lots if l["date"] < day]
        locked_lots = [l for l in lots if l["date"] >= day]
        if not sellable_lots:
            continue  # T+1 锁死，今日无隔夜可卖底仓
        q = quote(code)
        if not q:
            continue
        if _is_sealed_limit_down(q):
            print(f"{now_hm4} 🔒 跌停封死卖不出 {h.get('name', code)}({code}) {q['p']:.2f}（买一量=0）→ 持续等待开板")
            continue
        qty = sum(int(l["qty"]) for l in sellable_lots)
        sell_cost_basis = sum(int(l["qty"]) * float(l["cost"]) for l in sellable_lots) / qty
        pnl_pct = (q["p"] / sell_cost_basis - 1.0) * 100.0

        # 1) -8% 硬止损：引擎跟单仓位默认锚定大哥卖点不提前被深水洗盘震出（防止大长腿日脱锚跑输）；
        #    仅对非跟单手工仓，或显式关闭 stop_only_when_silent 时执行盘中机械止损
        if pnl_pct <= cfg["hard_stop_loss_pct"] and (not cfg.get("stop_only_when_silent", True) or h.get("note") != "引擎跟单"):
            print(f"{now_hm4} 🛑 硬止损触发 {h.get('name', code)}({code}) {q['p']:.2f} ({pnl_pct:+.2f}%) → 清出可卖仓 {qty} 股")
            if not dry:
                _sync_pos_from_lots(pos, code, h.get("name", code), locked_lots, note=h.get("note", "引擎跟单"))
                changed = True
                logs.append((day, f"{now_hm4[:2]}:{now_hm4[2:]}:00", code, h.get("name", code), "卖出", q["p"], qty, "硬止损-8%", sell_cost_basis))
            continue

        # 2) 检查当日挂起中的增强半仓 (pending_alpha)
        if not pa:
            continue
        if q["p"] >= q["lim_up"] - 0.005:
            continue  # 已封死涨停，格局持有

        ref_px = float(pa.get("ref_px") or q["p"])
        dv = dev_eng.premarket_headroom(code, day)
        red_ceil = dv["max_safe_px"] if (dv and dv["at_redline"] and dv["max_safe_px"]) else None

        trig_reason = None
        if red_ceil and q["p"] >= red_ceil * 0.992 and q["p"] > ref_px:
            trig_reason = f"异动上限止盈({red_ceil:.2f})"
        elif now_hm4 >= "1015" and q["p"] <= ref_px * 0.965 and q["dev_vwap"] <= -1.5:
            trig_reason = "破位熔断保护"
        elif now_hm4 >= "1300" and q["pos"] >= 75 and q["dev_vwap"] >= 1.5:
            trig_reason = f"午后强势止盈(pos={q['pos']:.0f}%)"
        elif now_hm4 >= cfg["alpha_cutoff_hm"]:
            trig_reason = f"{cfg['alpha_cutoff_hm'][:2]}:{cfg['alpha_cutoff_hm'][2:]}规则兜底"

        if trig_reason:
            pa_qty = int(pa.get("qty", qty))
            pa_qty = min(pa_qty, qty)
            print(f"{now_hm4} ✅ 增强半仓平仓 {h.get('name', code)}({code}) {q['p']:.2f} × {pa_qty}｜{trig_reason}")
            if not dry:
                rem_sellable = []
                to_sub = pa_qty
                for sl in sellable_lots:
                    sq = int(sl["qty"])
                    if to_sub >= sq:
                        to_sub -= sq
                    else:
                        rem_sellable.append(dict(sl, qty=sq - to_sub))
                        to_sub = 0
                _sync_pos_from_lots(pos, code, h.get("name", code), rem_sellable + locked_lots, note=h.get("note", "引擎跟单"))
                changed = True
                logs.append((day, f"{now_hm4[:2]}:{now_hm4[2:]}:00", code, h.get("name", code), "卖出", q["p"], pa_qty, f"增强半仓:{trig_reason}", sell_cost_basis))

    return changed, logs


LOCK_FILE = os.path.join(BASE, "data", "intraday_follow.lock")
HEARTBEAT_FILE = os.path.join(BASE, "data", "follow_heartbeat.json")
REAL_CONFIRM_FILE = os.path.join(BASE, "data", "pending_real_confirms.json")


def _record_real_confirm_prompt(r: dict):
    """记录大哥当日买卖/加仓信号，供后续向用户核对实盘是否成交及成交股数/均价。"""
    try:
        items = json.load(open(REAL_CONFIRM_FILE, encoding="utf-8")) if os.path.exists(REAL_CONFIRM_FILE) else []
    except Exception:
        items = []
    k = (r["day"], r["hm"][:5], r["code"], r["action"])
    if any((x.get("day"), (x.get("hm") or "")[:5], x.get("code"), x.get("action")) == k for x in items):
        return
    items.append(
        dict(
            day=r["day"],
            hm=r["hm"][:5],
            code=r["code"],
            alias=r.get("alias", r["code"]),
            action=r["action"],
            intent=r.get("intent", ""),
            text=r.get("text", "")[:80],
            confirmed=False,
        )
    )
    atomic_json(REAL_CONFIRM_FILE, items[-100:])


def _write_heartbeat(now: datetime.datetime, day: str, done_cnt: int):
    try:
        atomic_json(
            HEARTBEAT_FILE,
            dict(ts=now.isoformat(timespec="seconds"), day=day, hm=now.strftime("%H:%M:%S"), pid=os.getpid(), done_cnt=done_cnt),
        )
    except Exception:
        pass


def main(dry: bool = False, day_override: str = None):
    now = datetime.datetime.now()
    if day_override:
        dry = True
    if not dry and not day_override:
        if now.weekday() >= 5:
            return
        m = now.hour * 60 + now.minute
        if not ((565 <= m <= 692) or (780 <= m <= 901)):
            if now.minute % 30 == 0 and now.second < 10:
                print(f"{now:%H:%M} 非交易时段(心跳)")
            return

    lock_fh = None
    if not dry and not day_override:
        os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
        lock_fh = open(LOCK_FILE, "w")
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"{now:%H:%M:%S} 锁冲突跳过（另一实例正在执行）")
            lock_fh.close()
            return

    try:
        _run_main(now, dry=dry, day_override=day_override)
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()
            except Exception:
                pass


def _run_main(now: datetime.datetime, dry: bool = False, day_override: str = None):

    cfg = load_cfg()
    day = day_override or datetime.date.today().isoformat()
    now_hm4 = now.strftime("%H%M") if not day_override else "1405"

    pos = json.load(open(POS_FILE, encoding="utf-8")) if os.path.exists(POS_FILE) else {}
    trade_logs = []

    chg_guard, guard_logs = check_ongoing_guards_and_alpha(pos, day, now_hm4, cfg, dry=dry)
    if chg_guard and not dry:
        atomic_json(POS_FILE, pos)
        for lg in guard_logs:
            log_trade(*lg)

    if not dry and not day_override:
        try:
            import watchlist as WL
            WL.sync_watchlist([day], write=True)
        except Exception:
            pass

    allrows = E.collect([day])
    if not day_override:
        allrows = [r for r in allrows if (r.get("hm") or "").replace(":", "")[:4] <= now_hm4]
    # 因果 veto 字典：记录每只票当日最早一次被明确否决的时刻，仅拦截 >= 该时刻的买单
    veto_earliest = {}
    for r in allrows:
        if r["action"] == "veto" and r.get("code"):
            c0 = r["code"]
            if c0 not in veto_earliest or r["hm"] < veto_earliest[c0]:
                veto_earliest[c0] = r["hm"]

    rows = [r for r in allrows if r["action"] in ("buy", "sell") and r.get("code") and "09:25" <= r["hm"][:5] <= "15:00"]

    cur = json.load(open(CUR_FILE, encoding="utf-8")) if os.path.exists(CUR_FILE) else {"day": day, "done": []}
    if cur.get("day") != day:
        cur = {"day": day, "done": []}
    done_keys = set(cur.get("done", []))

    new = []
    for r in rows:
        rk = f"{r['day']}|{r['hm'][:5]}|{r['code']}|{r['action']}|{r.get('intent','')}"
        if rk not in done_keys:
            new.append((rk, r))

    if not new:
        if not dry:
            _write_heartbeat(now, day, len(done_keys))
        if day_override or dry or (now.minute % 5 == 0 and now.second < 10):
            print(f"{now:%H:%M} 无新指令（今日已处理 {len(done_keys)} 条）")
        return

    seen_today = {c for c, h in pos.items() if h.get("date") == day}
    pos_changed = False

    for rk, r in new:
        if not dry and not day_override:
            _record_real_confirm_prompt(r)
        hm = r.get("hm") or "09:30:00"
        code = r["code"]
        q = quote(code)
        if not q:
            print(f"{hm[:5]} {r['alias']} 取价失败或停牌（稍后重试）")
            continue

        lim = q["lim_up"]
        is_one_word = abs(q["hi"] - q["lo"]) < 1e-9 and q["p"] >= lim - 0.01

        if r["action"] == "buy":
            h4 = hm.replace(":", "")[:4]
            if cfg["only_mainboard"] and code[:3] not in MAINBOARD:
                done_keys.add(rk)
                print(f"{hm[:5]} 跳过 {r['alias']}({code}) — 非主板（可在 data/config.json 开启）")
                continue
            if code in veto_earliest and veto_earliest[code] <= hm:
                done_keys.add(rk)
                print(f"{hm[:5]} 跳过 {r['alias']} — 当日此前已明确回避(veto@{veto_earliest[code][:5]})")
                continue
            if r.get("is_proxy_10cm"):
                done_keys.add(rk)
                print(f"{hm[:5]} 跳过 {r['alias']}({code}) — 信号净化：无20cm权限的低弹性主板平替票")
                continue
            cur_lots = _get_lots(pos[code]) if code in pos else []
            has_base = any(l["date"] < day for l in cur_lots)
            if r.get("forbid_no_base") and not has_base:
                done_keys.add(rk)
                print(f"{hm[:5]} 跳过 {r['alias']}({code}) — 信号净化：明确禁无先手或纯T出接回指令，空仓不跟")
                continue
            if (h4 >= "1300" or now_hm4 >= "1300") and not has_base:
                done_keys.add(rk)
                print(f"{hm[:5]} 跳过 {r['alias']} — 13:00后不开新仓（午后追高负期望）")
                continue
            if code in seen_today or any(l["date"] >= day for l in cur_lots):
                done_keys.add(rk)
                print(f"{hm[:5]} 买 {r['alias']} 今日已操作过该票 → 同日不重复加仓")
                continue
            if len(cur_lots) >= cfg.get("max_lots_per_stock", 2):
                done_keys.add(rk)
                print(f"{hm[:5]} 买 {r['alias']} 单票已达 {len(cur_lots)} 份预算上限 → 不再叠仓")
                continue
            if code not in pos and len(pos) >= cfg["max_positions"]:
                done_keys.add(rk)
                print(f"{hm[:5]} 买 {r['alias']} 已达最大持仓只数({cfg['max_positions']}) → 跳过")
                continue
            if is_one_word or q["p"] >= lim - 0.01:
                # 封死涨停买不到：暂不锁死 done_keys，若早盘开板回封或盘中可检视（13:00后自动截止）
                print(f"{hm[:5]} 买 {r['alias']} 当前已封涨停 {q['p']:.2f} → 暂无法买入")
                continue
            if r.get("intent") == "board_buy" and q["p"] < lim * 0.985:
                # 关键：不加入 done_keys！保留待触发状态，后续轮询一旦冲至涨停板 1.5% 内即可捕获跟买
                print(f"{hm[:5]} 观察 {r['alias']} 打板确认单(现价{q['p']:.2f}未到涨停{lim:.2f}附近) → 持续盯盘待冲板")
                continue
            cond = r.get("buy_condition")
            limit_px = E.resolve_limit_price(cond, q["pre"]) if cond else None
            if limit_px is not None and q["p"] > limit_px:
                if cond.get("optional") and now_hm4 >= "1457":
                    done_keys.add(rk)
                    print(f"{hm[:5]} 过期撤销 {r['alias']} optional 条件单(限价{limit_px:.2f}未触及)")
                else:
                    print(f"{hm[:5]} 挂单观察 {r['alias']} 条件价 {limit_px:.2f}（现价{q['p']:.2f}未触及）→ 不提前抢买")
                continue

            used_cash = sum(float(v.get("cost", 0)) * int(v.get("qty", v.get("shares", 0))) for v in pos.values())
            avail_cash = float(cfg.get("total_capital", 50000)) + _realized_pnl() - used_cash
            eff_budget = min(float(cfg["per_trade_budget"]), avail_cash)
            if q["p"] * 100 > eff_budget:
                done_keys.add(rk)
                print(f"{hm[:5]} 买 {r['alias']} 单手 ¥{q['p']*100:,.0f} 超可用预算(¥{eff_budget:,.0f}) → 跳过")
                continue

            qty = max(100, int(eff_budget / q["p"] // 100) * 100)
            seen_today.add(code)
            done_keys.add(rk)
            if not dry:
                new_lots = cur_lots + [dict(qty=qty, cost=q["p"], date=day)]
                old_pa = pos[code].get("pending_alpha") if code in pos else None
                _sync_pos_from_lots(pos, code, r["alias"], new_lots, note="引擎跟单", pa=old_pa)
                pos_changed = True
                trade_logs.append((day, hm, code, r["alias"], "买入", q["p"], qty, f"引擎跟单:{r.get('intent','open_buy')}", None))
            print(f"{hm[:5]} ✅ 纸面买入 {r['alias']}({code}) {q['p']:.2f} × {qty} = ¥{q['p']*qty:,.0f}")

        elif r["action"] == "sell":
            if _is_sealed_limit_down(q):
                # 跌停封死无法成交：不锁死 done_keys、不假成交平仓，等待 10 秒轮询开板再出
                print(f"{hm[:5]} 🔒 跌停封死卖不出 {r['alias']}({code}) {q['p']:.2f}（买一量=0）→ 挂单等待开板")
                continue
            scond = r.get("sell_condition")
            trig_px = E.resolve_sell_trigger_price(scond, q["pre"]) if scond else None
            if trig_px is not None and q["p"] < trig_px:
                if now_hm4 >= "1457":
                    done_keys.add(rk)
                    print(f"{hm[:5]} 过期撤销 {r['alias']} 条件卖单(触发价{trig_px:.2f}未触及)")
                else:
                    print(f"{hm[:5]} 挂单观察卖出条件 {r['alias']} 触发价 {trig_px:.2f}（现价{q['p']:.2f}未达）→ 暂不卖出")
                continue
            try:
                import position as P, sell_exec as SE
                real = {x["代码"]: x for x in P.load()}
                if code in real:
                    print(SE.advise(SE.quote(code), float(real[code]["成本"])))
            except Exception:
                pass

            pol, why = sell_policy(hm)
            print(f"{hm[:5]} 卖出信号 {r['alias']}({code}) → {pol}｜{why}")

            if code not in pos:
                done_keys.add(rk)
                print(f"{hm[:5]} 卖 {r['alias']} 当前无持仓")
                continue
            h = pos[code]
            all_lots = _get_lots(h)
            sellable_lots = [l for l in all_lots if l["date"] < day]
            locked_lots = [l for l in all_lots if l["date"] >= day]
            if not sellable_lots:
                # A股当日不可卖且次日游标重置：明确终止本条当日卖出信号（次日按新信号或尾盘走留表处理）
                done_keys.add(rk)
                print(f"{hm[:5]} 🔒 T+1当日不可卖：{r['alias']}({code}) 为今日({h.get('date')})新开仓，本条卖出信号当日终止")
                continue
            if r.get("intent") == "sell_t" and "加的" in r.get("text", ""):
                done_keys.add(rk)
                print(f"{hm[:5]} ℹ️ {r['alias']} 为日内加仓部分T出指令，底仓未加仓保持不动")
                continue

            done_keys.add(rk)
            seen_today.add(code)

            h4 = hm.replace(":", "")[:4]
            # 与 vs_brother.py FIFO 对齐：优先平出最早一笔隔夜底仓 lot
            target_lot = sellable_lots[0]
            rest_sellable = sellable_lots[1:]
            total_qty = int(target_lot["qty"])
            lot_cost = float(target_lot["cost"])
            if h4 >= "1300":
                if not dry:
                    _sync_pos_from_lots(pos, code, h.get("name", r["alias"]), rest_sellable + locked_lots, note=h.get("note", "引擎跟单"))
                    pos_changed = True
                    trade_logs.append((day, hm, code, h.get("name", r["alias"]), "卖出", q["p"], total_qty, "午后100%同步跟卖", lot_cost))
                print(f"{hm[:5]} ✅ 纸面全卖 {r['alias']} {q['p']:.2f} × {total_qty} → {(q['p']/lot_cost-1)*100:+.2f}%")
            else:
                if h.get("pending_alpha") and h["pending_alpha"].get("day") == day:
                    print(f"{hm[:5]} ℹ️ {r['alias']} 已处早盘半仓保护观察中（余 {total_qty} 股），不重复拆半")
                    continue
                anchor_qty = (int(total_qty * cfg["anchor_sell_ratio"]) // 100) * 100
                rem_qty = total_qty - anchor_qty
                if anchor_qty >= 100 and rem_qty >= 100:
                    if not dry:
                        rem_lot = [dict(target_lot, qty=rem_qty)]
                        pa_obj = dict(ref_px=q["p"], signal_hm=hm[:5], day=day, qty=rem_qty)
                        _sync_pos_from_lots(pos, code, h.get("name", r["alias"]), rem_lot + rest_sellable + locked_lots, note=h.get("note", "引擎跟单"), pa=pa_obj)
                        pos_changed = True
                        trade_logs.append((day, hm, code, h.get("name", r["alias"]), "卖出", q["p"], anchor_qty, "早盘50%锚定保底", lot_cost))
                    print(
                        f"{hm[:5]} ✅ 早盘锚定半卖 {r['alias']} {q['p']:.2f} × {anchor_qty}（余 {rem_qty} 股挂保护博反抽，参考价 {q['p']:.2f}）"
                    )
                else:
                    if not dry:
                        _sync_pos_from_lots(pos, code, h.get("name", r["alias"]), rest_sellable + locked_lots, note=h.get("note", "引擎跟单"))
                        pos_changed = True
                        trade_logs.append((day, hm, code, h.get("name", r["alias"]), "卖出", q["p"], total_qty, "单手100%同步保底", lot_cost))
                    print(f"{hm[:5]} ✅ 单手100%同步保底卖出 {r['alias']} {q['p']:.2f} × {total_qty}")

    # 严格先原子持久化持仓与游标状态，再落盘幂等成交日志（防止进程中断造成重复卖出）
    if not dry:
        if pos_changed:
            atomic_json(POS_FILE, pos)
        atomic_json(CUR_FILE, {"day": day, "done": sorted(done_keys)})
        _write_heartbeat(now, day, len(done_keys))
        for lg in trade_logs:
            log_trade(*lg)


if __name__ == "__main__":
    dry = "--dry" in sys.argv
    dov = None
    for a in sys.argv[1:]:
        if a.count("-") == 2 and len(a) == 10:
            dov = a
    main(dry=dry, day_override=dov)
