#!/usr/bin/env python3
"""五档盘口采集与特征提取：腾讯 qt.gtimg.cn 实时买卖五档 + 内外盘 + 封单额/板上卖压。"""
import argparse
import glob
import json
import os
import time
import urllib.request

try:
    from . import extract, limits, paths
except ImportError:
    import extract, limits, paths

PROXY = {"http": "http://127.0.0.1:PORT", "https": "http://127.0.0.1:PORT"}
_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler(PROXY))
_PROXY_OPENER.addheaders = [("User-Agent", "Mozilla/5.0")]
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DIRECT_OPENER.addheaders = [("User-Agent", "Mozilla/5.0")]


def _flt(f, idx, default=0.0):
    if idx >= len(f):
        return default
    v = f[idx].strip()
    if not v:
        return default
    try:
        return float(v)
    except ValueError:
        return default


def _int(f, idx, default=0):
    return int(round(_flt(f, idx, float(default))))


def _sym(code: str) -> str:
    return ("sh" if code[0] in "56" else "sz") + code


def _fetch_text(url: str, timeout: int = 8) -> str:
    for op in (_DIRECT_OPENER, _PROXY_OPENER):
        try:
            txt = op.open(url, timeout=timeout).read().decode("gbk", "ignore")
            if '="' in txt:
                return txt
        except Exception:
            continue
    return ""


def parse_gtimg_line(line: str, ts: str = None) -> dict | None:
    """解析单行腾讯 qt.gtimg.cn 行情报文并返回完整五档盘口特征字典。"""
    if not line:
        return None
    raw = line.strip()
    if '="' in raw:
        raw = raw.split('="', 1)[1]
    raw = raw.rstrip('";\r\n ')
    if not raw:
        return None
    f = raw.split("~")
    if len(f) < 38:
        return None

    code = f[2].strip()
    name = f[1].strip()
    if not code:
        return None

    try:
        px = float(f[3])
        pre = float(f[4])
    except (ValueError, IndexError):
        return None

    open_px = _flt(f, 5)
    vol_shou = _int(f, 6)
    outer_vol = _int(f, 7)
    inner_vol = _int(f, 8)
    hi = _flt(f, 33)
    lo = _flt(f, 34)
    amt_wan = _flt(f, 37)
    turnover_pct = _flt(f, 38)
    circ_mv_yi = _flt(f, 44)
    tot_mv_yi = _flt(f, 45)

    vwap = (amt_wan * 1e4 / (vol_shou * 100)) if vol_shou > 0 else px
    pct = ((px / pre - 1) * 100) if pre > 0 else 0.0
    dev_vwap = ((px / vwap - 1) * 100) if vwap > 0 else 0.0
    pos = ((px - lo) / (hi - lo) * 100) if hi > lo else 50.0

    bids = [[_flt(f, 9 + 2 * i), _int(f, 10 + 2 * i)] for i in range(5)]
    asks = [[_flt(f, 19 + 2 * i), _int(f, 20 + 2 * i)] for i in range(5)]

    bid_depth_yuan = sum(p * v * 100 for p, v in bids if p > 0)
    ask_depth_yuan = sum(p * v * 100 for p, v in asks if p > 0)
    bid_ask_ratio = bid_depth_yuan / max(ask_depth_yuan, 1.0)
    book_imbalance = (bid_depth_yuan - ask_depth_yuan) / max(bid_depth_yuan + ask_depth_yuan, 1.0)
    outer_ratio = outer_vol / max(outer_vol + inner_vol, 1)

    raw_up = _flt(f, 47)
    lim_up = raw_up if raw_up > 0 else (limits.limit_price(pre, code) or 0.0)
    raw_dn = _flt(f, 48)
    lim_dn = raw_dn if raw_dn > 0 else (limits.limit_down(pre, code) or 0.0)

    is_limit_up = bool(lim_up > 0 and px >= lim_up - 0.005)
    seal_amt_yuan = (bids[0][1] * 100 * lim_up) if (is_limit_up and bids[0][0] >= lim_up - 0.005) else 0.0
    seal_lt_1yi_warn = bool(is_limit_up and 0 < seal_amt_yuan < 1e8)

    if not is_limit_up and lim_up > 0:
        ceil_ask_amt_yuan = float(sum(
            v * 100 * lim_up for p, v in asks if p > 0 and abs(p - lim_up) < 0.005
        ))
    else:
        ceil_ask_amt_yuan = 0.0

    is_limit_down = bool(lim_dn > 0 and px <= lim_dn + 0.005)
    floor_seal_amt_yuan = (asks[0][1] * 100 * lim_dn) if is_limit_down else 0.0

    quote_ts = ts if ts is not None else (
        f[30].strip() if len(f) > 30 and f[30].strip() else time.strftime("%Y%m%d%H%M%S")
    )

    return {
        "code": code,
        "name": name,
        "ts": quote_ts,
        "px": px,
        "pre": pre,
        "open": open_px,
        "hi": hi,
        "lo": lo,
        "vwap": vwap,
        "pct": pct,
        "dev_vwap": dev_vwap,
        "pos": pos,
        "vol_shou": vol_shou,
        "amt_wan": amt_wan,
        "turnover_pct": turnover_pct,
        "circ_mv_yi": circ_mv_yi,
        "tot_mv_yi": tot_mv_yi,
        "in_sweet_mv": 15.0 <= circ_mv_yi <= 50.0,
        "bids": bids,
        "asks": asks,
        "bid_depth_yuan": bid_depth_yuan,
        "ask_depth_yuan": ask_depth_yuan,
        "bid_ask_ratio": bid_ask_ratio,
        "book_imbalance": book_imbalance,
        "outer_vol": outer_vol,
        "inner_vol": inner_vol,
        "outer_ratio": outer_ratio,
        "lim_up": lim_up,
        "lim_dn": lim_dn,
        "is_limit_up": is_limit_up,
        "seal_amt_yuan": seal_amt_yuan,
        "seal_lt_1yi_warn": seal_lt_1yi_warn,
        "ceil_ask_amt_yuan": ceil_ask_amt_yuan,
        "is_limit_down": is_limit_down,
        "floor_seal_amt_yuan": floor_seal_amt_yuan,
    }


def fetch_quotes(codes: list[str]) -> dict[str, dict]:
    """批量抓取腾讯五档行情，优先走代理失败自动回退直连，每批 50 只。"""
    clean = [str(c).strip() for c in codes if c and str(c).strip().isdigit() and len(str(c).strip()) == 6]
    out: dict[str, dict] = {}
    for i in range(0, len(clean), 50):
        chunk = clean[i : i + 50]
        syms = ",".join(_sym(c) for c in chunk)
        try:
            text = _fetch_text(f"https://qt.gtimg.cn/q={syms}", timeout=8)
        except Exception:
            continue
        for line in text.split(";"):
            parsed = parse_gtimg_line(line)
            if parsed:
                out[parsed["code"]] = parsed
    return out


def _add_codes_from_json(path: str, bucket: set[str]) -> None:
    if not os.path.exists(path):
        return
    try:
        data = json.load(open(path, encoding="utf-8"))
    except Exception:
        return
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(k, str) and k.isdigit() and len(k) == 6:
                bucket.add(k)
            elif isinstance(v, dict) and isinstance(v.get("code"), str):
                bucket.add(v["code"])
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("code"), str):
                bucket.add(item["code"])
            elif isinstance(item, str):
                bucket.add(item)


def target_codes(day: str = None) -> list[str]:
    """自动收集持仓、自选、当日发言标的及最近涨停池代码并去重。"""
    day = day or time.strftime("%Y-%m-%d")
    codes: set[str] = set()

    _add_codes_from_json(os.path.join(paths.BASE, "paper_positions.json"), codes)
    _add_codes_from_json(os.path.join(paths.BASE, "data", "positions.json"), codes)
    _add_codes_from_json(os.path.join(paths.BASE, "watchlist.json"), codes)

    try:
        for row in extract.collect([day]):
            if row.get("code"):
                codes.add(str(row["code"]).strip())
    except Exception:
        pass

    ths_files = sorted(glob.glob(os.path.join(paths.THS, "*.json")))
    if ths_files:
        try:
            ths = json.load(open(ths_files[-1], encoding="utf-8"))
            for it in ths.get("data", {}).get("info", []):
                if it.get("code"):
                    codes.add(str(it["code"]).strip())
        except Exception:
            pass

    return sorted(c for c in codes if len(c) == 6 and c.isdigit() and c[0] in "01356")


def capture_once(tag: str = "snap", codes: list[str] = None) -> int:
    """抓取一次盘口快照并追加写入 paths.CACHE/orderbook/YYYY-MM-DD.jsonl。"""
    targets = codes if codes is not None else target_codes()
    if not targets:
        return 0
    quotes = fetch_quotes(targets)
    if not quotes:
        return 0
    out_dir = os.path.join(paths.CACHE, "orderbook")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{time.strftime('%Y-%m-%d')}.jsonl")
    written = 0
    with open(out_path, "a", encoding="utf-8") as fh:
        for _, q in sorted(quotes.items()):
            rec = dict(q)
            rec["tag"] = tag
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            written += 1
    return written


def main():
    parser = argparse.ArgumentParser(description="五档盘口快照采集")
    parser.add_argument("--codes", type=str, default=None, help="逗号分隔的6位代码")
    parser.add_argument("--tag", type=str, default="snap", help="快照标签")
    args = parser.parse_args()
    codes = [c.strip() for c in args.codes.split(",") if c.strip()] if args.codes else None
    n = capture_once(tag=args.tag, codes=codes)
    print(f"captured {n} quotes (tag={args.tag})")


if __name__ == "__main__":
    main()
