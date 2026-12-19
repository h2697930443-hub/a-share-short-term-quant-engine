#!/usr/bin/env python3
"""护栏：每日自检三件事
1) 备份关键数据（单盘故障会全部丢失）
2) 信号断流检测（消息有，但提取出 0 条指令 → 说明解析器可能被改版打穿）
3) 别名漂移提醒（他有新票不在别名表里）
"""
import os, json, glob, tarfile, datetime, subprocess
import paths, extract as E

BASE=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BKDIR=os.path.join(BASE,"data","backup")

# 不可再生的数据：必须每天备份（m1 只有 20 天窗口、竞价与实时五档盘口无法回补）
IRREPLACEABLE=["data/cache/m1_cache.json","data/cache/auction","data/cache/orderbook"]
# 可重建但费时的：每周备一次
REBUILDABLE=["data/cache/daily_qfq.json","data/cache/daily_long.json","data/cache/biaoge","data/cache/fundflow_daily.json","data/cache/index_bench.json","data/cache/imitation_model.json"]

CRITICAL=["ledger.jsonl","决策状态表.csv","评估历史.jsonl","门槛历史.jsonl",
          "监控历史.jsonl","样本进度.jsonl","假设结果.jsonl","持仓.csv",
          "data/config.json","data/follow_cur.json","data/positions.json",
          "paper_positions.json","paper_trades.csv","paper_trades.jsonl",
          "一页纸.md","交接说明书.md","他的选票逻辑-2026-11-26.md",
          "选股与买卖点学习报告.md","结论总表.md","执行规范-卖点.md","系统说明.md","运维手册.md"]

def backup(keep=30, full=False):
    os.makedirs(BKDIR, exist_ok=True)
    day=datetime.date.today().strftime("%Y%m%d")
    out=os.path.join(BKDIR, f"short-{day}.tar.gz")
    if os.path.exists(out):
        print(f"备份已存在：{os.path.basename(out)}")
    else:
        with tarfile.open(out,"w:gz") as t:
            for f in CRITICAL:
                p=os.path.join(BASE,f)
                if os.path.exists(p): t.add(p, arcname=f"短线/{f}")
            # 复盘日结
            for p in sorted(glob.glob(os.path.join(BASE,"复盘","*.md"))):
                t.add(p, arcname="短线/复盘/"+os.path.basename(p))
            # 不可再生数据：每天备
            for rel in IRREPLACEABLE:
                p2=os.path.join(BASE,rel)
                if os.path.isdir(p2):
                    for f2 in glob.glob(os.path.join(p2,"*.json*")):
                        t.add(f2, arcname="短线/"+rel+"/"+os.path.basename(f2))
                elif os.path.exists(p2):
                    t.add(p2, arcname="短线/"+rel)
            # 可重建但费时的：每周（周六全量）备一次
            if full:
                for rel in REBUILDABLE:
                    p2=os.path.join(BASE,rel)
                    if os.path.isdir(p2):
                        for f2 in glob.glob(os.path.join(p2,"*.json")):
                            t.add(f2, arcname="短线/"+rel+"/"+os.path.basename(f2))
                    elif os.path.exists(p2):
                        t.add(p2, arcname="短线/"+rel)
            # 飞书归档（最重要且不可再生）：每周做全量，平日只备最近 7 天
            arch="/workspace/feishu-agent-bridge/data/archive"
            files=sorted(glob.glob(f"{arch}/*/*.jsonl"))
            pick=files if full else files[-7:]
            for p in pick:
                t.add(p, arcname="archive/"+p.split("/")[-2]+"/"+p.split("/")[-1])
        print(f"备份完成：{os.path.basename(out)}（{os.path.getsize(out)//1024} KB）")
    files=sorted(glob.glob(os.path.join(BKDIR,"short-*.tar.gz")))
    for old in files[:-keep]:
        os.remove(old); print("清理旧备份", os.path.basename(old))

def signal_drop():
    today=datetime.date.today().isoformat()
    arch=os.path.join("/workspace/feishu-agent-bridge/data/archive")
    n_msg=0
    for chat in E.CHATS:
        p=f"{arch}/{chat}/{today}.jsonl"
        if os.path.exists(p): n_msg+=sum(1 for _ in open(p))
    rows=E.collect([today])
    print(f"今日消息 {n_msg} 条，提取指令 {len(rows)} 条")
    if n_msg>=20 and len(rows)==0:
        print("⚠️ 有消息但提取出 0 条指令 → 解析器可能失效，检查 extract.py 与消息格式")
        return False
    return True

def link_health_state():
    """飞书链路：该有消息的日子没有消息 → 说明抓取断了。"""
    import subprocess, sys as _sys
    try:
        r=subprocess.run([_sys.executable,"link_health.py"], capture_output=True, text=True,
                         cwd=os.path.dirname(os.path.abspath(__file__)), timeout=60)
        line=(r.stdout or "").strip().splitlines()
        print(line[0] if line else "链路检查：无输出")
        if r.returncode!=0 and len(line)>1:
            for x in line[1:6]: print(x)
    except Exception as e:
        print("链路检查失败", e)

def auction_state():
    """竞价数据不可回补：每天必须确认到手，缺了就报警（并尝试补抓）。"""
    import os as _os
    from datetime import date, datetime
    now=datetime.now()
    if now.weekday()>=5: print("竞价：周末跳过"); return
    if now.hour<9 or (now.hour==9 and now.minute<40):
        print("竞价：尚未到采集时间（09:26）"); return
    d=date.today().isoformat()
    p=_os.path.join(BASE,"data","cache","auction",f"{d}.json")
    if _os.path.exists(p):
        try:
            import json as _j
            n=len(_j.load(open(p)))
            print(f"竞价：今日已采集 {n} 只 ✅")
        except Exception:
            print("竞价：文件存在但读取失败 ⚠️")
        return
    print("竞价：❌ 今日缺失（不可回补！）尝试补抓…")
    try:
        import subprocess
        r=subprocess.run(["python3","auction_capture.py"], cwd=_os.path.dirname(_os.path.abspath(__file__)), timeout=180)
        print("  补抓结果：", "成功" if _os.path.exists(p) else "仍失败（需人工查 launchd cn.short.auction）")
    except Exception as e:
        print("  补抓异常", e)

def biaoge_state():
    """彪哥财经：token 只有 1 天 → 检查今日数据是否抓到（空壳也算缺），顺便换新账号注册。"""
    import os as _os, json as _j, subprocess
    from datetime import date
    d=date.today().isoformat()
    base=_os.path.join(BASE,"data","cache","biaoge")
    need=[f"{d}-{k}.json" for k in ("ladder","lhb","breadth","concepts")]
    def _bad(n):
        fp=_os.path.join(base,n)
        if not _os.path.exists(fp): return True
        try:
            dd=_j.load(open(fp)).get("data") or {}
            if "ladder" in n: return (dd.get("limit_up_count") or 0)==0
            if "lhb" in n or "concepts" in n: return not dd.get("items")
            if "breadth" in n: return ((dd.get("up") or 0)+(dd.get("down") or 0))==0
        except Exception:
            return True
        return False
    miss=[n for n in need if _bad(n)]
    if not miss:
        print("彪哥财经：今日 4/4 已就绪（token 每日自动换新账号）")
        return
    print(f"彪哥财经：今日缺/空 {len(miss)}/4，尝试抓取…")
    try:
        subprocess.run(["python3","biaoge_fetch.py",d],
                       cwd=_os.path.dirname(_os.path.abspath(__file__)), timeout=180)
        miss=[n for n in need if _bad(n)]
        print(f"  补抓后仍缺 {len(miss)}/4（若是盘前属正常，收盘后再抓）" if miss else "  已补齐")
    except Exception as e:
        print("  抓取失败", e)

def alias_drift():
    try:
        r=subprocess.run(["python3","alias_expand.py"],capture_output=True,text=True,cwd=os.path.dirname(os.path.abspath(__file__)),timeout=120)
        tail=[l for l in r.stdout.splitlines() if "可新增别名" in l]
        if tail:
            n=int(tail[0].split()[1]) if tail[0].split()[1].isdigit() else 0
            print(f"别名检查：{tail[0]}")
            if n>0: print(f"  ⚠️ 有 {n} 个新简称可加，已自动写入 alias.json（下次运行生效）")
    except Exception as e:
        print("别名检查失败", e)

if __name__=="__main__":
    is_full = datetime.date.today().weekday()==5   # 周六做全量
    backup(full=is_full)
    if is_full: print("（周六：全量归档备份）")
    print()
    ok=signal_drop(); print()
    biaoge_state()
    auction_state()
    link_health_state()
    alias_drift()
