#!/usr/bin/env python3
"""14:45 收盘前检查 & 14:52 尾盘保护执行（严格遵守 T+1 + 兼容 shares/qty + 当日沉默天数补计 + 先状态后流水原子写）。"""
import datetime, json, os, sys
import paths
from exit_check import quote, decide
import extract as E
import deviation as DEV

BASE = paths.BASE


def load_pos():
    for cand in (os.path.join(BASE, "data", "positions.json"), os.path.join(BASE, "paper_positions.json")):
        if os.path.exists(cand):
            try:
                d = json.load(open(cand, encoding="utf-8"))
                if d:
                    return d, ("纸面" if "paper" in cand else "真实")
            except Exception:
                continue
    return {}, "空仓"


def trading_days_since(start_day: str, today: str, bench: dict) -> int:
    sh = bench.get("sh000001", {})
    if sh:
        cnt = sum(1 for k in sh if start_day < k <= today)
        # 14:52 运行时当日日K尚未在 15:35 入库，若 today 为工作日且未入库则补计 +1
        if today > start_day and today not in sh:
            try:
                if datetime.date.fromisoformat(today).weekday() < 5:
                    cnt += 1
            except Exception:
                pass
        return cnt
    d0 = datetime.date.fromisoformat(start_day)
    d1 = datetime.date.fromisoformat(today)
    cnt = 0
    cur = d0 + datetime.timedelta(days=1)
    while cur <= d1:
        if cur.weekday() < 5:
            cnt += 1
        cur += datetime.timedelta(days=1)
    return cnt


def silence_days_for(code: str, since_day: str, today: str, dev_eng: DEV.DeviationEngine) -> int:
    rows = [r for r in E.collect() if r.get("code") == code and since_day <= r["day"] <= today]
    last_mention = max((r["day"] for r in rows), default=since_day)
    return trading_days_since(last_mention, today, dev_eng.bench)


def main():
    day = datetime.date.today().isoformat()
    pos, src = load_pos()
    codes = list(pos) if pos else []
    dev_eng = DEV.DeviationEngine(auto_fetch=False)

    out = [f"# 收盘前检查 {day}", ""]
    if not codes:
        out.append(f"**空仓**（{src}） —— 无需操作。")
        out.append("")
        out.append('（要启用真实持仓监控，请建 `data/positions.json`：`{"600410": {"qty": 1000, "cost": 16.5, "date": "2026-11-25"}}`）')
    else:
        q = quote(codes)
        import intraday_follow as IF
        cfg = IF.load_cfg()
        cap = float(cfg.get("total_capital", 50000))
        out.append(f"持仓来源：**{src}**（{len(codes)} 只｜风控基准总仓 ¥{cap:,.0f}）")
        out.append("")
        out.append("| 代码 | 名称 | 现价 | 昨收 | T+1状态 | 异动剩余空间 | 仓位/成本预警 | 判定 |")
        out.append("|---|---|---|---|---|---|---|---|")
        for c in codes:
            h = pos[c]
            bdate = h.get("date", "")
            qty = int(h.get("qty", h.get("shares", 0)))
            cost = float(h.get("cost", 0.0))
            t1_tag = "🔒今日新仓(不可卖)" if bdate >= day else (f"✅可卖({bdate}入)" if bdate else "✅可卖")
            dv = dev_eng.premarket_headroom(c, day)
            hr_str = f"{dv['effective_headroom_pct']:+.1f}%(上限{dv['max_safe_px']:.2f})" if dv else "—"
            d = decide(c, q.get(c))
            if bdate >= day:
                d = f"T+1锁定｜({d})"
            nm = (q.get(c) or {}).get("name", h.get("name", "?"))
            px = (q.get(c) or {}).get("px")
            pre = (q.get(c) or {}).get("pre", "?")
            warns = []
            if px and qty > 0:
                wt = (px * qty) / cap * 100.0 if cap > 0 else 0.0
                if wt >= 40.0:
                    warns.append(f"⚠️重仓{wt:.0f}%")
                if cost > 0 and px < cost * 1.02:
                    warns.append(f"⚠️薄垫{(px/cost-1)*100:+.1f}%")
            warn_str = " ".join(warns) if warns else "正常"
            out.append(f"| {c} | {nm} | {px if px is not None else '?'} | {pre} | {t1_tag} | {hr_str} | {warn_str} | {d} |")
        out.append("")
        out.append("依据：138 万样本走留表 + 沪深10日100%/30日200%异动偏离值实时上限 + 单票仓位(<40%)/薄垫(<2%)红线。")

    txt = "\n".join(out)
    f = os.path.join(BASE, f"收盘前检查-{day}.md")
    tmp = f + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(txt)
    os.replace(tmp, f)
    print(txt)
    print(f"\n已写入 {os.path.basename(f)}")


def execute_close(day_override: str = None, dry: bool = False):
    """14:52 尾盘保护执行（写盘路径强制持共享互斥锁 + day_override 强制只读禁写 + 跌停封死不假成交）。"""
    import fcntl
    import intraday_follow as IF

    if day_override:
        dry = True
    day = day_override or datetime.date.today().isoformat()
    pap = os.path.join(BASE, "paper_positions.json")

    lock_fh = None
    if not dry:
        os.makedirs(os.path.dirname(IF.LOCK_FILE), exist_ok=True)
        lock_fh = open(IF.LOCK_FILE, "w")
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)

    try:
        if not os.path.exists(pap):
            print("无纸面持仓文件")
            return
        pos = json.load(open(pap, encoding="utf-8")) or {}
        if not pos:
            print("纸面空仓，无需动作")
            return

        cfg = IF.load_cfg()
        dev_eng = DEV.DeviationEngine(auto_fetch=False)
        q = quote(list(pos))
        keep = {}
        pending_logs = []

        for c, h in pos.items():
            bdate = h.get("date", "")
            qty = int(h.get("qty", h.get("shares", 0)))
            if bdate >= day:
                keep[c] = h
                print(f"  {c} {h.get('name','')}: 🔒 今日买入({bdate}) T+1锁定 → 保留过夜")
                continue

            qi = q.get(c) or {}
            px = qi.get("px")
            d = decide(c, qi)
            if not px or px <= 0:
                keep[c] = h
                print(f"  {c} 取价失败或停牌 → 保留")
                continue

            iq = IF.quote(c)
            if iq and IF._is_sealed_limit_down(iq):
                keep[c] = h
                print(f"  {c} {h.get('name','')}: 🔒 跌停封死卖不出 {iq['p']:.2f}（买一量=0）→ 保留过夜")
                continue

            pnl = (px / h["cost"] - 1.0) * 100.0
            sil_days = silence_days_for(c, bdate, day, dev_eng) if bdate else 0
            # 1) 硬止损 -8%：引擎跟单仓位仅在大哥沉默断联(>=silence_timeout_days)或配置关闭 stop_only_when_silent 时强平，避免龙头洗盘脱锚
            allow_hard_stop = (not cfg.get("stop_only_when_silent", True)) or (h.get("note") != "引擎跟单") or (sil_days >= cfg["silence_timeout_days"])
            if allow_hard_stop and pnl <= cfg["hard_stop_loss_pct"]:
                pending_logs.append((day, "14:52:00", c, h.get("name", c), "卖出", px, qty, "尾盘-8%硬止损", h["cost"]))
                print(f"  {c} {h.get('name','')}: 🛑 尾盘硬止损 {pnl:+.2f}% → 平仓")
                continue

            # 2) 早盘挂起未平的增强半仓：未封板则兜底平出；若封死涨停保留过夜则清除当日 pending_alpha
            if h.get("pending_alpha"):
                if "绝不卖" not in d and "持有过夜" not in d:
                    pending_logs.append((day, "14:52:00", c, h.get("name", c), "卖出", px, qty, "尾盘增强半仓兜底", h["cost"]))
                    print(f"  {c} {h.get('name','')}: 增强半仓尾盘兜底 → 平仓 {pnl:+.2f}%")
                    continue
                else:
                    h = dict(h)
                    h.pop("pending_alpha", None)

            # 3) 引擎跟单仓位：检查沉默超时孤儿保护
            if h.get("note") == "引擎跟单":
                sil_days = silence_days_for(c, bdate, day, dev_eng) if bdate else 0
                if sil_days >= cfg["silence_timeout_days"] and ("必须卖" in d):
                    pending_logs.append((day, "14:52:00", c, h.get("name", c), "卖出", px, qty, f"沉默{sil_days}日孤儿仓保护", h["cost"]))
                    print(f"  {c} {h.get('name','')}: ⚠️ 大哥已沉默 {sil_days} 交易日且尾盘转弱({d}) → 保护平仓 {pnl:+.2f}%")
                    continue
                keep[c] = h
                print(f"  {c} {h.get('name','')}: 引擎跟单(沉默{sil_days}日) → 等大哥卖出信号（不强平）")
                continue

            # 4) 其它手工/非跟单纸面仓位：按走留表执行
            if "绝不卖" in d or "持有过夜" in d:
                keep[c] = h
                print(f"  {c} {h.get('name','')}: {d} → 保留")
            else:
                pending_logs.append((day, "14:52:00", c, h.get("name", c), "卖出", px, qty, f"走留表:{d}", h["cost"]))
                print(f"  {c} {h.get('name','')}: {d} → 平仓 {pnl:+.2f}%")

        # 先原子写持仓文件，再追加幂等成交日志
        if not dry:
            IF.atomic_json(pap, keep)
            for lg in pending_logs:
                IF.log_trade(*lg)
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()
            except Exception:
                pass


if __name__ == "__main__":
    if "--execute" in sys.argv:
        execute_close()
    else:
        main()
