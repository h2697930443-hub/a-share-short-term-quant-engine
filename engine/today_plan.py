#!/usr/bin/env python3
"""今日行动清单：整合市场环境、异动偏离值安全上限、真实/纸面持仓、信号净化跟单与模仿学习候选池。"""
import contextlib, datetime, io, json, os, statistics as _st
import paths, extract as E, position as P, sell_exec as SE
import deviation as DEV

BASE = paths.BASE


def today_signals(day):
    rows = E.collect([day]) if day else []
    sells = [r for r in rows if r["action"] == "sell" and r.get("code")]
    veto = {r["code"]: r["alias"] for r in rows if r["action"] == "veto" and r.get("code")}
    return sells, veto


def main(day=None):
    day = day or datetime.date.today().isoformat()
    holds = P.load()
    pap_file = os.path.join(BASE, "paper_positions.json")
    pap_holds = json.load(open(pap_file)) if os.path.exists(pap_file) else {}
    sells, veto = today_signals(day)
    dev_eng = DEV.DeviationEngine(auto_fetch=False)

    L = [f"# 今日行动清单 {day}", ""]
    try:
        import signal_gap as SG
        g = SG.main(quiet=True)
        if g and g.get("gap") and g["gap"] >= 3:
            L.append(f"> ⚠️ 他已连续 {g['gap']} 个交易日没有消息，当前处于「无信号模式」\n")
    except Exception:
        pass

    # 〇、市场环境与异动拥挤度
    try:
        import regime_label as RL, sentiment_node as SN
        ser = RL.series()
        sn = SN.SentimentNodeEngine()
        env = sn.premarket_env(day)
        crowd = dev_eng.market_crowding(day)
        L.append("## 〇、市场环境与异动监管拥挤度（客观口径）")
        if ser:
            last = ser[-1]
            extra = ""
            if last.get("seal") is not None:
                extra = f"、封板率{last['seal']:.0f}%、炸板率{last['broken']:.0f}%"
            L.append(f"- **{last['day']}：{'/'.join(last['tags'])}**　涨停{last['n']}家、最高{last['maxlb']}板{extra}")
        L.append(
            f"- **情绪周期与跷跷板**：`{env['phase']}`｜连冰 `{env['ice_streak']}` 天｜昨跌停 `{env['ld_count']}` 家｜抱团vs科技差 `{env['huddle_vs_tech']:+.2f}%`"
        )
        L.append(
            f"- **全市场异动红线拥挤度**：`{crowd['redline_count']}` 只强势股处于 100%/200% 异动压制区（{'⚠️偏高，警惕高位抱团退潮' if crowd['crowding_high'] else '✅正常'}）"
        )
        L.append("")
    except Exception:
        pass

    # 一、持仓与建仓（真实 + 纸面 + 异动上限价）
    L.append("## 一、持仓与建仓（含 T+1 与异动上限价）")
    if holds:
        for h in holds:
            code = h["代码"]
            cost = float(h["成本"])
            dv = dev_eng.premarket_headroom(code, day)
            hr_txt = f"｜异动空间 `{dv['effective_headroom_pct']:+.2f}%`(安全上限 `{dv['max_safe_px']:.2f}`)" if dv else ""
            try:
                q = SE.quote(code)
                L.append(
                    f"- **[真实] {h['名称']}({code})** 成本{cost:.2f} 现价{q['px']:.2f}（{q['pct']:+.2f}%）位置{q['pos']:.0f}% 距VWAP{q['dev']:+.2f}%{hr_txt}"
                )
            except Exception as e:
                L.append(f"- **[真实] {h['名称']}({code})** 成本{cost:.2f}{hr_txt}（行情获取失败：{e}）")
    else:
        L.append("- **真实账户当前空仓**（启用真实持仓追踪请维护 `持仓.csv` 或 `data/positions.json`）。")

    if pap_holds:
        L.append("- **当前纸面跟单持仓**：")
        for code, ph in pap_holds.items():
            dv = dev_eng.premarket_headroom(code, day)
            hr_txt = f"｜异动空间 `{dv['effective_headroom_pct']:+.2f}%`(安全上限 `{dv['max_safe_px']:.2f}`)" if dv else ""
            t1 = "🔒今日新仓(T+1锁定)" if ph.get("date", "") >= day else f"✅可卖({ph.get('date')}入)"
            L.append(
                f"  - `{code}` **{ph.get('name', code)}**：成本 `{ph['cost']:.2f}` × `{ph['qty']}` 股｜{t1}{hr_txt}"
            )
    else:
        L.append("- **纸面跟单当前空仓**。")

    L.append("- **执行总则**：**他的净化买点 + 我的非对称保底增强卖出**（拦截回避票/无权限10cm平替/空仓做T/13点后追高；13点后喊卖100%跟，13点前喊卖半仓锚定保底+半仓等反抽/异动上限/14:00兜底）。")

    # 二、回避名单
    L.append("")
    L.append("## 二、今日回避名单（他说过「不搞/放弃」）")
    if veto:
        for c, a in veto.items():
            L.append(f"- {a}({c}) — 坚决不碰（实测次日显著跑输）")
    else:
        L.append("- 无")

    # 三、今日卖出信号
    L.append("")
    L.append("## 三、他已经给出卖出信号的票（含执行时点建议）")
    if sells:
        import intraday_follow as IF
        for r in sells[:8]:
            pol, why = IF.sell_policy(r["hm"])
            L.append(f"- {r['hm'][:5]} {r['alias']}({r['code']}) [{r.get('intent','sell')}] → **{pol}**｜{why}")
            L.append(f"  「{r['text'][:50]}」")
    else:
        L.append("- 无")

    # 三之二、我 vs 大哥（双轨累计）
    L.append("")
    L.append("## 三之二、我 vs 大哥（全样本双轨对标）")
    try:
        import vs_brother as VB
        a, ta, tb = VB.collect_tracks()
        if a:
            d = [x["diff"] for x in a]
            L.append(f"- 出场对比 `{len(a)}` 个事件：我比他 `{sum(d)/len(d):+.3f}%`，持平或更优 `{100*sum(1 for x in d if x>=-0.02)/len(d):.0f}%`")
        if ta:
            ha = [x["he"] for x in ta]
            ma = [x["me"] for x in ta]
            L.append(f"- Track A 同买比卖 `{len(ta)}` 回合：他 `{sum(ha)/len(ha):+.2f}%` vs 我 `{sum(ma)/len(ma):+.2f}%`（纯卖出超额 `{(sum(ma)-sum(ha))/len(ta):+.2f}pp`）")
        if tb:
            hb = [x["he"] for x in tb]
            mb = [x["me"] for x in tb]
            dfb = [y - x for x, y in zip(hb, mb)]
            sd = _st.stdev(dfb) if len(dfb) > 1 else 0
            tv = (sum(dfb) / len(dfb)) / (sd / len(dfb) ** 0.5) if sd else 0
            eh = 1.0
            em = 1.0
            for x in hb:
                eh *= 1 + 0.10 * x / 100
            for x in mb:
                em *= 1 + 0.10 * x / 100
            L.append(
                f"- **Track B 全样本端到端 `{len(tb)}` 回合**：他均值 `{sum(hb)/len(hb):+.2f}%`/复利 `{100*(eh-1):+.2f}%` vs **我均值 `{sum(mb)/len(mb):+.2f}%`/复利 `{100*(em-1):+.2f}%`**（超额 `{(sum(mb)-sum(hb))/len(tb):+.2f}pp`，`t={tv:+.2f}`）"
            )
    except Exception as e:
        L.append(f"- 对比计算失败：{e}")

    # 三之三、模仿学习器盘前高匹配候选池（学习他的选股逻辑）
    L.append("")
    L.append("## 三之三、盘前异动雷达与观察池 Top-8（仅供盯盘与止盈风控，严禁脱离信号盲买）")
    try:
        model_p = os.path.join(paths.CACHE, "imitation_model.json")
        if os.path.exists(model_p):
            import imitation_learner as IL, sentiment_node as SN
            minfo = json.load(open(model_p, encoding="utf-8"))
            names_file = os.path.join(BASE, "names.json")
            if os.path.exists(names_file):
                minfo["names_map"] = {v: k for k, v in json.load(open(names_file, encoding="utf-8")).items()}
            sn_e = SN.SentimentNodeEngine()
            top8 = IL.rank_candidates_for_day(day, minfo, sn_e, dev_eng, top_k=8)
            L.append(
                f"- 观察池复刻表现（Walk-Forward）：AUC `{minfo.get('mean_auc',0):.3f}`｜Hit@5 `{minfo.get('hit5_rate',0):.1f}%`（单特征笨基线 `{minfo.get('base_lim_h5_rate',0):.1f}%`，纯新票 `{minfo.get('fresh_lr_h5_rate',0):.1f}%`）"
            )
            L.append(
                f"- ⚠️ **硬护栏**：独立开盘盲买 Top-5 次日开盘卖实测均值 `{minfo.get('top5_oo_mean',0):+.2f}%`（`t={minfo.get('top5_oo_daily_t',0):+.2f}`），绝不独立开仓！"
            )
            for idx, item in enumerate(top8, 1):
                sp = f"，上限价{item['max_safe_px']:.2f}" if item.get("max_safe_px") else ""
                L.append(
                    f"  {idx}. **{item['name']}({item['code']})** 匹配度 `{item['prob']:.3f}`｜异动空间 `{item['headroom_pct']:+.1f}%`{sp}｜{item['reasons']}"
                )
        else:
            L.append("- 尚未生成模仿模型缓存，运行 `python3 engine/imitation_learner.py` 生成。")
    except Exception as e:
        L.append(f"- 模仿候选生成跳过：{e}")

    # 三之四、收盘前 10 分钟走留表
    L.append("")
    L.append("## 三之四、收盘前 10 分钟：走还是留（查表，不预测）")
    L.append("```")
    L.append("python3 engine/exit_check.py <你的持仓代码...>")
    L.append("```")
    L.append("| 收盘状态 | 动作 | 隔夜收益 |")
    L.append("|---|---|---|")
    L.append("| 一字板 | **绝不卖** | **+5.01%（824 样本，胜率 76%）** |")
    L.append("| 盘中封板(封单充足) | 持有过夜 | +1.71%~+3.59% |")
    L.append("| 涨≥7% 未封 / 逼近异动红线 | **必须卖** | -0.93%~-1.54% |")
    L.append("| 涨5-7% | 随便 | 0.00% |")
    L.append("| 收阴/尾盘弱 | **必须卖** | -0.18%~-0.23% |")
    L.append("")

    try:
        import paper_report as PR
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            PR.report()
        line = buf.getvalue().strip().splitlines()[0]
        L.append("## 三之五、纸面跟单业绩")
        L.append(f"- {line}")
        L.append("")
    except Exception:
        pass

    L.append("## 四、十条执行铁律")
    L.append("1. **严格遵守 T+1 与无故不留隔夜** —— 非封板普通票隔夜缺口 -0.075%/夜（24 万样本 t=-23.22）")
    L.append("2. **他 13:00 后喊卖 → 100% 立即同步卖** —— 置换检验 p<0.001，对照随机午后超额 +1.46pp")
    L.append("3. **他 13:00 前喊卖 → 50% 立即锚定保底 + 50% 挂保护等午后强势/异动上限/14:00 兜底**")
    L.append("4. **他说「不搞/放弃」→ 坚决不碰** —— 次日显著负超额")
    L.append("5. **自动拦截两类污染买单** —— ① 无20cm权限才给选的10cm阉割平替；② 无底仓时的纯日内做T加仓")
    L.append("6. **不在竞价低开或龙虎榜次日盲目接力，不在 13:00 后追高开新仓**")
    L.append("7. **打板确认单（「涨停的话打板」）未触及涨停附近绝不提前抢跑**")
    cfg_p = os.path.join(BASE, "data", "config.json")
    cfg = json.load(open(cfg_p, encoding="utf-8")) if os.path.exists(cfg_p) else {}
    cap_w = cfg.get("total_capital", 50000) / 10000.0
    bgt_w = cfg.get("per_trade_budget", 12000)
    mx_pos = cfg.get("max_positions", 4)
    mx_lots = cfg.get("max_lots_per_stock", 2)
    L.append(
        f"8. **总仓 {cap_w:.1f}w、单笔 ≤{bgt_w:,} 元、最多同时持 {mx_pos} 只、单票最多叠 {mx_lots} 份；正常跟单紧锚他卖点，沉默 ≥3 日按走留表或 -8% 保护**"
    )
    L.append("9. **涨停封单跌破 1 亿或逼近 100%/200% 异动安全上限价时主动防范炸板兑现**")
    L.append("10. **无信号模式空仓观望；模仿学习模型未独立过四关前仅做认知校准，不擅自自动开仓**")

    txt = "\n".join(L)
    out = os.path.join(BASE, f"行动清单-{day}.md")
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(txt)
    os.replace(tmp, out)
    print(txt)
    return out


if __name__ == "__main__":
    import sys
    main(sys.argv[1] if len(sys.argv) > 1 else None)
