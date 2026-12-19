#!/usr/bin/env python3
"""竞价采集：每个交易日 09:26 抓当日集合竞价数据（9:15-9:25），逐日累积。
这是唯一还没被否定的入场维度——只能向前攒，不能回补历史。
数据源：腾讯（今开/昨收，不限流）+ 东财盘前分时（成交量，可能限流，失败即跳过）。
"""
import json, os, sys, time, urllib.request
try:
    from . import limits, paths
except ImportError:
    import limits, paths

OUT=os.path.join(paths.CACHE,"auction")
OP=urllib.request.build_opener(urllib.request.ProxyHandler({"http":"http://127.0.0.1:PORT","https":"http://127.0.0.1:PORT"}))
OP.addheaders=[("User-Agent","Mozilla/5.0")]
DIRECT=urllib.request.build_opener(urllib.request.ProxyHandler({}))
DIRECT.addheaders=[("User-Agent","Mozilla/5.0")]

def _flt(f, idx, default=0.0):
    if idx >= len(f): return default
    v = f[idx].strip()
    if not v: return default
    try: return float(v)
    except ValueError: return default

def _int(f, idx, default=0):
    return int(round(_flt(f, idx, float(default))))

def _fetch_text(url, timeout=8):
    for op in (DIRECT, OP):
        try:
            t = op.open(url, timeout=timeout).read().decode("gbk", "ignore")
            if '="' in t:
                return t
        except Exception:
            continue
    return ""

def tencent_batch(codes):
    out={}
    for i in range(0,len(codes),50):
        chunk=codes[i:i+50]
        q=",".join(("sh" if c[0] in "56" else "sz")+c for c in chunk)
        try:
            t=_fetch_text(f"https://qt.gtimg.cn/q={q}",timeout=8)
        except Exception:
            continue
        for line in t.split(";"):
            if '="' not in line: continue
            f=line.split('="',1)[1].rstrip('";\r\n ').split("~")
            if len(f)<40: continue
            code=f[2].strip()
            try:
                pre=float(f[4])
                op=float(f[5]) if f[5] and float(f[5])>0 else None
                ts=f[30].strip() if len(f)>30 else ""
                vol_first=_flt(f,6)
                amt_first=_flt(f,37)*1e4
                bid1=_flt(f,9); bid1_vol=_int(f,10)
                bid2_vol=_int(f,12)
                ask1=_flt(f,19); ask1_vol=_int(f,20)
                ask2_vol=_int(f,22)
                circ_mv_yi=_flt(f,44)
                raw_up=_flt(f,47); raw_dn=_flt(f,48)
                lim_up=raw_up if raw_up>0 else (limits.limit_price(pre, code) or 0.0)
                lim_dn=raw_dn if raw_dn>0 else (limits.limit_down(pre, code) or 0.0)
                bid1_amt=(bid1*bid1_vol*100) if bid1>0 else 0.0
                ask1_amt=(ask1*ask1_vol*100) if ask1>0 else 0.0
                unmatched_amt_yuan=round(bid1_amt-ask1_amt, 2)
                out[code]=dict(name=f[1], open=op, pre=pre,
                               px=float(f[3]), vol_first=vol_first, amt_first=amt_first,
                               bid1=bid1, ask1=ask1,
                               bid1_vol=bid1_vol, bid2_vol=bid2_vol,
                               ask1_vol=ask1_vol, ask2_vol=ask2_vol,
                               circ_mv_yi=circ_mv_yi, lim_up=lim_up, lim_dn=lim_dn,
                               unmatched_amt_yuan=unmatched_amt_yuan, ts=ts)
            except Exception:
                continue
    return out

def target_codes():
    """当日候选：他的名字表全部 + 今日涨停池（若有）"""
    ALIAS=json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),"alias.json")))
    codes=set(c for c in ALIAS.values() if c.isdigit() and len(c)==6)
    import glob
    f=sorted(glob.glob(os.path.join(paths.THS,"*.json")))
    if f:
        try:
            for it in json.load(open(f[-1]))["data"]["info"]: codes.add(it["code"])
        except Exception: pass
    return sorted(codes)

def main(day=None):
    # 时间窗口守卫：只在 09:25-09:40 采集当日，避免盘中/收盘后写入错误数据
    now=time.localtime()
    hm=now.tm_hour*100+now.tm_min
    if day is None and not (925<=hm<=940):
        print(f"跳过：当前 {now.tm_hour:02d}:{now.tm_min:02d} 不在竞价窗口(09:25-09:40)")
        return
    day=day or time.strftime("%Y-%m-%d")
    os.makedirs(OUT, exist_ok=True)
    p=os.path.join(OUT,f"{day}.json")
    if os.path.exists(p):
        print("今日已采集", p); return
    codes=target_codes()
    # 竞价结果可能延迟发布：最多重试 3 次，拿不到"真实今开"就不写文件（留给下次补）
    for attempt in range(3):
        q=tencent_batch(codes)
        rec={}
        real=0
        for c,v in q.items():
            if not v["pre"]: continue
            ap=v["open"]
            if ap and ap>0:
                real+=1
            gap=(ap/v["pre"]-1)*100 if ap else None
            rec[c]=dict(
                name=v["name"], pre=v["pre"], auction_px=ap, gap_pct=gap,
                vol_first=v["vol_first"], amt_first=v["amt_first"],
                bid1=v["bid1"], ask1=v["ask1"],
                bid1_vol=v["bid1_vol"], bid2_vol=v["bid2_vol"],
                ask1_vol=v["ask1_vol"], ask2_vol=v["ask2_vol"],
                circ_mv_yi=v["circ_mv_yi"], lim_up=v["lim_up"], lim_dn=v["lim_dn"],
                unmatched_amt_yuan=v["unmatched_amt_yuan"],
            )
        # 关键校验：行情时间戳必须是"今天 09:25 之后"，否则拿到的还是昨天的今开
        today=day.replace("-","")
        fresh=sum(1 for v in q.values() if str(v.get("ts","")).startswith(today) and len(v.get("ts",""))>=12 and v["ts"][8:12]>="0925")
        got=len(rec); ok=real
        if got>=30 and ok>=got*0.5 and fresh>=got*0.5:
            tmp=p+".tmp"; json.dump(rec, open(tmp,"w"), ensure_ascii=False); os.replace(tmp,p)
            print(f"{day}: 采集 {got} 只，其中 {ok} 只有真实竞价价（{100*ok/got:.0f}%）")
            try:
                import shadow_pick as SP
                SP.predict(day, use_auction=True)
                SP.write_report()
            except Exception:
                pass
            return
        print(f"  第{attempt+1}次：有效竞价价 {ok}/{got}、今日时间戳 {fresh}/{got}，不足 50%，等 30 秒重试")
        time.sleep(30)
    print(f"{day}: 竞价数据未就绪，本次不写文件（下次运行可补）")

if __name__=="__main__":
    main(sys.argv[1] if len(sys.argv)>1 else None)
