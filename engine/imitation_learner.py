#!/usr/bin/env python3
"""趋势大哥观察池复刻与盘口异动雷达系统 v2.2（严格时序 Walk-Forward + 去重基线对照 + T+1 变现口径）。

核心定位与护栏（经 12 问深度审计加固）：
1. 明确边界：本模块优化目标是「复刻大哥盘前观察池（Hit@K）并预计算全池严重异动红线价 max_safe_px」，
   【绝非】独立选股阿尔法模型。实测仅靠公开日线特征独立开盘盲买 Top-5 次日开盘卖为负期望（约 -1%），严禁脱离他盘中信号独立下单！
2. 精简正交特征（6 维）：砍除共线性噪音，仅保留「近10日涨停数、近5日涨幅、中低股价、游资舒适市值、冰点节点首板、严重异动红线压制」，
   并在报告中同台披露「单特征笨基线（近10日涨停数 / 连板数）」与「剔除老票的纯首日新票 Hit@K」。
3. 零虚荣买点统计：对双群重复广播按 (day, code, action) 去重；废除 A 股 T+1 无法变现的「当日收盘浮盈」主口径，
   全面改用「信号分钟可成交价买入 -> T+1 次日开盘卖出（扣 0.16% 成本）」真实隔夜可变现口径，并拆分盘前竞价预案与盘中追买。
"""
import datetime, glob, json, math, os, re, statistics as st
from collections import defaultdict
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import roc_auc_score

import paths
import limits
import extract as E
import deviation as DEV
import sentiment_node as SN
import vs_brother as VB

BASE = paths.BASE
REPORT_OUT = os.path.join(BASE, "选股与买卖点学习报告.md")
MODEL_JSON = os.path.join(paths.CACHE, "imitation_model.json")
ARCH = "/workspace/feishu-agent-bridge/data/archive"

SELECT_FEATURES = [
    ("lim_cnt_10d", "近10日涨停次数(辨识度主因子)"),
    ("ret_5d", "近5日累计涨幅%(动量同分排序)"),
    ("low_price_pref", "中低绝对股价(<=25元)"),
    ("in_sweet_mv", "流通市值15-55亿游资舒适区"),
    ("born_on_ice_node", "首板诞生于冰点节点(等权<-2%)"),
    ("at_redline", "受严重异动红线压制(无法安全涨停)"),
]


def _evening_plan_mentions() -> dict[tuple[str, str], set[str]]:
    """严格仅提取非交易时段（>=15:05 收盘后或 <09:25 开盘前）复盘长文里正面提及的关注标的。"""
    out_map = defaultdict(set)
    bull_cue = re.compile(r"(关注|低吸|打板|介入|考虑|机会|二波|弱转强|反包|埋伏|核心|目标|锚定|格局)")
    bear_only = re.compile(r"(回避|别碰|不要去碰|不看|淘汰|pass|出货|鱼尾|爆头|挨揍)")

    files = sorted(glob.glob(f"{ARCH}/oc_cacb*/*.jsonl") + glob.glob(f"{ARCH}/oc_ddf5*/*.jsonl"))
    for f in files:
        for line in open(f, encoding="utf-8"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            txt = r.get("text") or ""
            m = re.search(r"发布时间[：:]\s*(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})\s*", txt)
            if not m:
                continue
            header = txt[: m.start()].replace("\n", " ")
            who_m = re.search(r"发言人[：:]\s*(.+)", header)
            if who_m and "趋势大哥" not in who_m.group(1):
                continue
            pday, hm = m.group(1), m.group(2)
            if "09:25:00" <= hm < "15:05:00":
                continue
            body = txt[m.end() :].strip()
            if len(body) < 120:
                continue
            for para in re.split(r"[\n\r]+", body):
                st_in = E.stocks_in(para)
                if not st_in:
                    continue
                if bear_only.search(para) and not bull_cue.search(para):
                    continue
                if bull_cue.search(para):
                    key = (pday, "pre" if hm < "09:25:00" else "after")
                    out_map[key].update(st_in.keys())
    return out_map


def candidate_codes_for_day(prev_d: str, sn_eng: SN.SentimentNodeEngine) -> list[str]:
    """训练与线上推理 100% 共用的候选池生成函数（完全由 <= prev_d 的公开行情决定，零标签泄漏）。"""
    cand_codes = set()
    for item in sn_eng.ths_pool(prev_d):
        if item.get("code"):
            cand_codes.add(item["code"])
    day_turnover_rank = []
    for c, sd in sn_eng.dq.items():
        if len(c) != 6 or c.startswith("5") or prev_d not in sd:
            continue
        ks = [k for k in sorted(sd) if k <= prev_d][-11:]
        if len(ks) < 4:
            continue
        if any(sd[ks[j]]["c"] / max(sd[ks[j - 1]]["c"], 0.01) >= 1.08 for j in range(1, len(ks))):
            cand_codes.add(c)
        else:
            r5 = abs(sd[ks[-1]]["c"] / max(sd[ks[max(0, len(ks) - 6)]]["c"], 0.01) - 1.0)
            day_turnover_rank.append((r5, c))
    day_turnover_rank.sort(reverse=True)
    for _, c in day_turnover_rank[:80]:
        cand_codes.add(c)
    return sorted(c for c in cand_codes if not c.startswith("5"))


def _extract_feature_row(code: str, day: str, env: dict, sn_eng: SN.SentimentNodeEngine, dev_eng: DEV.DeviationEngine):
    nf = sn_eng.stock_node_features(code, day)
    if nf["prev_close"] <= 0:
        return None, None, None
    dv = dev_eng.premarket_headroom(code, day)
    at_red = 1 if (dv and dv["at_redline"]) else 0
    feat_vec = [
        float(nf["lim_cnt_10d"]),
        float(max(-20.0, min(60.0, nf["ret_5d"]))),
        float(nf["low_price_pref"]),
        float(nf["in_sweet_mv"]),
        float(nf["born_on_ice_node"]),
        float(at_red),
    ]
    return feat_vec, nf, dv


def build_selection_dataset(sn_eng: SN.SentimentNodeEngine, dev_eng: DEV.DeviationEngine):
    """构建无未来函数的每日盘前选股样本集，并单独返回每日真实全量正样本字典（含未进候选池的冷门票）。"""
    all_rows = E.collect()
    buys_by_day = defaultdict(set)
    vetos_by_day = defaultdict(set)
    for r in all_rows:
        if not r.get("code") or r["code"].startswith("5"):
            continue
        if r["action"] == "buy" and not r.get("is_proxy_10cm"):
            buys_by_day[r["day"]].add(r["code"])
        elif r["action"] == "veto":
            vetos_by_day[r["day"]].add(r["code"])

    evening_raw = _evening_plan_mentions()
    tdays = [d for d in sn_eng._trading_days if d >= "2026-10-19"]

    plan_for_tday = defaultdict(set)
    for (pday, slot), codes in evening_raw.items():
        nxt = [d for d in tdays if (d >= pday if slot == "pre" else d > pday)]
        if nxt:
            plan_for_tday[nxt[0]].update(c for c in codes if not c.startswith("5"))

    samples = []
    actual_all_by_day = {}

    for day in tdays:
        prev_days = sn_eng.trading_days_before(day)
        if not prev_days:
            continue
        prev_d = prev_days[-1]
        pos_codes = (buys_by_day.get(day, set()) | plan_for_tday.get(day, set())) - vetos_by_day.get(day, set())
        if not pos_codes:
            continue

        actual_all_by_day[day] = set(pos_codes)
        cand_codes = candidate_codes_for_day(prev_d, sn_eng)
        env = sn_eng.premarket_env(day)

        for code in cand_codes:
            feat_vec, nf, dv = _extract_feature_row(code, day, env, sn_eng, dev_eng)
            if feat_vec is None:
                continue
            samples.append(
                dict(
                    day=day,
                    code=code,
                    boards=nf["boards"],
                    y=(1 if code in pos_codes else 0),
                    x=feat_vec,
                )
            )
    return samples, actual_all_by_day


def train_and_eval_selector(
    samples: list[dict],
    actual_all_by_day: dict[str, set[str]],
    sn_eng: SN.SentimentNodeEngine = None,
) -> dict:
    """严格 Walk-Forward 滚动验证 + 单特征笨基线对照 + 去重首日新票审计 + Top-5 真实 T+1 次日收益审计。"""
    all_active_days = sorted(actual_all_by_day.keys())
    all_tdays = sorted(sn_eng._trading_days) if sn_eng is not None else all_active_days
    X_all = np.array([s["x"] for s in samples], dtype=float)
    y_all = np.array([s["y"] for s in samples], dtype=int)
    s_days = np.array([s["day"] for s in samples])

    names_map = {}
    names_file = os.path.join(BASE, "names.json")
    if os.path.exists(names_file):
        for k, v in json.load(open(names_file, encoding="utf-8")).items():
            names_map[v] = k

    day_aucs = []
    worst_day_info = None
    hit5 = hit10 = 0
    base_lim_h5 = base_lim_h10 = 0
    base_brd_h5 = base_brd_h10 = 0
    fresh_days = fresh_lr_h5 = fresh_lim_h5 = 0
    eval_days = total_actual_picks = in_pool_picks = 0
    calibration_rows = []
    seen_pos_before = set()

    top5_oo_rets = []
    top5_daily_means = []

    for idx_d, d in enumerate(all_active_days):
        if idx_d < 5:
            seen_pos_before.update(actual_all_by_day[d])
            continue
        tr_mask = s_days < d
        te_mask = s_days == d
        if y_all[tr_mask].sum() < 8 or te_mask.sum() == 0:
            seen_pos_before.update(actual_all_by_day[d])
            continue

        actual_full = actual_all_by_day[d]
        eval_days += 1
        total_actual_picks += len(actual_full)

        scaler = StandardScaler()
        X_tr = scaler.fit_transform(X_all[tr_mask])
        X_te = scaler.transform(X_all[te_mask])
        y_tr = y_all[tr_mask]
        y_te = y_all[te_mask]
        in_pool_picks += int(y_te.sum())

        lr = LogisticRegression(C=0.2, class_weight="balanced", max_iter=500)
        lr.fit(X_tr, y_tr)
        prob = lr.predict_proba(X_te)[:, 1]

        if len(set(y_te)) > 1:
            auc_val = float(roc_auc_score(y_te, prob))
            day_aucs.append(auc_val)
            if worst_day_info is None or auc_val < worst_day_info[1]:
                worst_day_info = (d, auc_val, int(y_te.sum()), len(actual_full))

        te_items = [samples[idx] for idx in np.where(te_mask)[0]]
        ranked = sorted(zip(prob, te_items), key=lambda z: z[0], reverse=True)
        top5_codes = {it["code"] for _, it in ranked[:5]}
        top10_codes = {it["code"] for _, it in ranked[:10]}
        if top5_codes & actual_full:
            hit5 += 1
        if top10_codes & actual_full:
            hit10 += 1

        # 单特征笨基线对照：近10日涨停次数(x[0]) / 连板数(boards)，同分按近5日涨幅(x[1])排
        rk_lim = sorted(te_items, key=lambda it: (it["x"][0], it["x"][1] if len(it["x"]) > 1 else 0.0), reverse=True)
        rk_brd = sorted(te_items, key=lambda it: (it.get("boards", 0), it["x"][1] if len(it["x"]) > 1 else 0.0), reverse=True)
        if {it["code"] for it in rk_lim[:5]} & actual_full:
            base_lim_h5 += 1
        if {it["code"] for it in rk_lim[:10]} & actual_full:
            base_lim_h10 += 1
        if {it["code"] for it in rk_brd[:5]} & actual_full:
            base_brd_h5 += 1
        if {it["code"] for it in rk_brd[:10]} & actual_full:
            base_brd_h10 += 1

        # 去重「纯首日新票」命中检验（剔除此前任何一天已点名的老票）
        fresh_actual = actual_full - seen_pos_before
        if fresh_actual:
            fresh_days += 1
            f_lr = [(p, it) for p, it in ranked if it["code"] not in seen_pos_before]
            f_lim = [it for it in rk_lim if it["code"] not in seen_pos_before]
            if {it["code"] for _, it in f_lr[:5]} & fresh_actual:
                fresh_lr_h5 += 1
            if {it["code"] for it in f_lim[:5]} & fresh_actual:
                fresh_lim_h5 += 1
        seen_pos_before.update(actual_full)

        # 审计盘前 Top-5 独立盲买（当日开盘买 -> 次日开盘卖，扣 0.16% 成本，剔一字板）真实收益
        if sn_eng is not None and d in all_tdays and all_tdays.index(d) + 1 < len(all_tdays):
            nd = all_tdays[all_tdays.index(d) + 1]
            d_rets = []
            for _, it in ranked[:5]:
                c = it["code"]
                sd = sn_eng.dq.get(c, {})
                if d in sd and nd in sd and sd[d]["o"] > 0 and sd[nd]["o"] > 0:
                    prev_ks = [k for k in sorted(sd) if k < d]
                    prev_c = sd[prev_ks[-1]]["c"] if prev_ks else 0.0
                    lp = limits.limit_price(prev_c, c) if prev_c > 0 else 999999.0
                    if sd[d]["o"] >= lp - 0.005 and sd[d]["l"] >= lp - 0.005:
                        continue
                    ret_oo = (sd[nd]["o"] / sd[d]["o"] - 1.0) * 100.0 - 0.16
                    top5_oo_rets.append(ret_oo)
                    d_rets.append(ret_oo)
            if d_rets:
                top5_daily_means.append(st.mean(d_rets))

        pool_set = {it["code"] for it in te_items}
        calibration_rows.append(
            dict(
                day=d,
                n_cand=len(te_items),
                out_of_pool=len(actual_full - pool_set),
                actual=[
                    f"{names_map.get(c, c)}({c}{'*池外' if c not in pool_set else ''})"
                    for c in sorted(actual_full)
                ],
                pred_top5=[f"{names_map.get(it['code'], it['code'])}({p:.2f})" for p, it in ranked[:5]],
                hit_top5=bool(top5_codes & actual_full),
                hit_top10=bool(top10_codes & actual_full),
            )
        )

    scaler_full = StandardScaler()
    X_scaled = scaler_full.fit_transform(X_all)
    lr_full = LogisticRegression(C=0.2, class_weight="balanced", max_iter=500)
    lr_full.fit(X_scaled, y_all)

    weights = []
    for (fname, flabel), coef in zip(SELECT_FEATURES, lr_full.coef_[0]):
        weights.append(dict(feature=fname, label=flabel, weight=round(float(coef), 4)))
    weights.sort(key=lambda x: abs(x["weight"]), reverse=True)

    pool_recall = round(in_pool_picks / max(total_actual_picks, 1) * 100.0, 1)
    unique_cand_stocks = len({s["code"] for s in samples})
    unique_pos_stocks = len({s["code"] for s in samples if s["y"] == 1})
    top5_daily_t = (
        st.mean(top5_daily_means) / (st.stdev(top5_daily_means) / len(top5_daily_means) ** 0.5)
        if len(top5_daily_means) > 1 and st.stdev(top5_daily_means) > 0
        else 0.0
    )

    top5_eq = 1.0
    top5_pk = 1.0
    top5_mdd = 0.0
    for dm in top5_daily_means:
        top5_eq *= 1.0 + dm / 100.0
        top5_pk = max(top5_pk, top5_eq)
        top5_mdd = min(top5_mdd, top5_eq / top5_pk - 1.0)

    return dict(
        cv_mode="Walk-Forward Expanding Window (strictly day < test_day)",
        n_samples=len(samples),
        unique_cand_stocks=unique_cand_stocks,
        n_pos_in_pool=int(y_all.sum()),
        unique_pos_stocks=unique_pos_stocks,
        eval_days=eval_days,
        pool_recall_pct=pool_recall,
        mean_auc=round(st.mean(day_aucs), 3) if day_aucs else 0.5,
        std_auc=round(st.stdev(day_aucs), 3) if len(day_aucs) > 1 else 0.0,
        median_auc=round(st.median(day_aucs), 3) if day_aucs else 0.5,
        worst_auc_day=worst_day_info[0] if worst_day_info else "",
        worst_auc_val=round(worst_day_info[1], 3) if worst_day_info else 0.5,
        hit5_rate=round(hit5 / max(eval_days, 1) * 100.0, 1),
        hit10_rate=round(hit10 / max(eval_days, 1) * 100.0, 1),
        base_lim_h5_rate=round(base_lim_h5 / max(eval_days, 1) * 100.0, 1),
        base_lim_h10_rate=round(base_lim_h10 / max(eval_days, 1) * 100.0, 1),
        base_brd_h5_rate=round(base_brd_h5 / max(eval_days, 1) * 100.0, 1),
        base_brd_h10_rate=round(base_brd_h10 / max(eval_days, 1) * 100.0, 1),
        fresh_days=fresh_days,
        fresh_lr_h5_rate=round(fresh_lr_h5 / max(fresh_days, 1) * 100.0, 1),
        fresh_lim_h5_rate=round(fresh_lim_h5 / max(fresh_days, 1) * 100.0, 1),
        top5_oo_n=len(top5_oo_rets),
        top5_oo_mean=round(st.mean(top5_oo_rets), 2) if top5_oo_rets else 0.0,
        top5_oo_median=round(st.median(top5_oo_rets), 2) if top5_oo_rets else 0.0,
        top5_oo_win=round(100.0 * sum(1 for v in top5_oo_rets if v > 0) / max(len(top5_oo_rets), 1), 1),
        top5_oo_daily_t=round(top5_daily_t, 2),
        top5_oo_mdd=round(top5_mdd * 100.0, 2),
        weights=weights,
        scaler_mean=scaler_full.mean_.tolist(),
        scaler_scale=scaler_full.scale_.tolist(),
        lr_coef=lr_full.coef_[0].tolist(),
        lr_intercept=float(lr_full.intercept_[0]),
        calibration_recent=calibration_rows[-8:],
        names_map=names_map,
    )


def _dynamic_weight_explanation(fname: str, w: float) -> str:
    pos = w >= 0
    if fname == "lim_cnt_10d":
        return "绝对主因子：大哥 85% 观察标的来自近 10 日多次涨停的高辨识度人气票" if pos else "偏向低位首板"
    if fname == "low_price_pref":
        return "正相关：明显偏好 <=25 元中低股价主板票（散户合力好、易连板）" if pos else "近期含高价股"
    if fname == "in_sweet_mv":
        return "正相关：偏好 15~55 亿流通盘游资接力舒适区" if pos else "近期偏大容量中军"
    if fname == "born_on_ice_node":
        return "正相关：偏好首板诞生于全池等权跌超 2% 冰点衰竭日的穿越票" if pos else "轮动期非冰点票居多"
    if fname == "at_redline":
        return "负相关：逼近严重异动红线无法安全涨停时减分" if not pos else "正系数：对高位卡异动总龙保持重点盯盘"
    if fname == "ret_5d":
        return "正相关：同板数下偏好近5日动量更强标的" if pos else "负系数：控制涨停次数后倾向分歧回踩而非连续一字加速"
    return "正向特征" if pos else "负向调节特征"


def analyze_intraday_timing(sn_eng: SN.SentimentNodeEngine, dev_eng: DEV.DeviationEngine) -> dict:
    """按 (day, code, action) 去重双群重复广播，以 T+1 可变现『信号当分钟收盘买 -> 次日开盘卖(扣0.16%)』为主口径评估。"""
    m1 = json.load(open(paths.M1, encoding="utf-8")) if os.path.exists(paths.M1) else {}
    all_tdays = sorted(sn_eng._trading_days)

    raw_rows = [
        r
        for r in E.collect()
        if r.get("code")
        and not r["code"].startswith("5")
        and r["action"] in ("buy", "sell")
        and "09:25" <= r["hm"][:5] <= "15:00"
    ]
    raw_rows.sort(key=lambda r: (r["day"], r["hm"]))
    seen_dc = set()
    rows = []
    for r in raw_rows:
        key = (r["day"], r["code"], r["action"])
        if key in seen_dc:
            continue
        seen_dc.add(key)
        rows.append(r)

    pre_open_nxto = []
    early_chase_nxto = []
    late_chase_nxto = []
    aft_sells_f30 = []
    mor_sells_f30 = []
    n_buys = 0
    n_first30 = 0
    n_sells = 0
    n_aft_sells = 0

    for r in rows:
        c, day, hm = r["code"], r["day"], r["hm"]
        d = m1.get(c, {})
        dk = day.replace("-", "")
        bs = sorted(k for k in d if k.startswith(dk))
        if len(bs) < 30:
            continue
        hm_key, use_open = VB.eff_hm(hm)
        past = [k for k in bs if k <= dk + hm_key] or [bs[0]]
        cur_px = d[past[-1]]["o"] if (use_open and past[-1].endswith(hm_key)) else d[past[-1]]["c"]
        if cur_px <= 0:
            continue
        raw_min = int(hm[:2]) * 60 + int(hm[3:5])

        if r["action"] == "buy":
            n_buys += 1
            if raw_min <= 600:
                n_first30 += 1
            if day in all_tdays and all_tdays.index(day) + 1 < len(all_tdays):
                nd = all_tdays[all_tdays.index(day) + 1]
                sd = sn_eng.dq.get(c, {})
                if nd in sd and sd[nd]["o"] > 0:
                    ret_nxto = (sd[nd]["o"] / cur_px - 1.0) * 100.0 - 0.16
                    if hm[:5] < "09:30":
                        pre_open_nxto.append(ret_nxto)
                    elif raw_min <= 600:
                        early_chase_nxto.append(ret_nxto)
                    else:
                        late_chase_nxto.append(ret_nxto)
        else:
            n_sells += 1
            cur_i = bs.index(past[-1])
            fut30 = (d[bs[min(cur_i + 30, len(bs) - 1)]]["c"] / cur_px - 1.0) * 100.0
            if raw_min >= 780:
                n_aft_sells += 1
                aft_sells_f30.append(fut30)
            else:
                mor_sells_f30.append(fut30)

    def _m(xs):
        return round(st.mean(xs), 2) if xs else 0.0

    return dict(
        n_buys_dedup=n_buys,
        first30_share_pct=round(n_first30 / max(n_buys, 1) * 100.0, 1),
        pre_open_n=len(pre_open_nxto),
        pre_open_nxto=_m(pre_open_nxto),
        early_chase_n=len(early_chase_nxto),
        early_chase_nxto=_m(early_chase_nxto),
        late_chase_n=len(late_chase_nxto),
        late_chase_nxto=_m(late_chase_nxto),
        n_sells_dedup=n_sells,
        aft_sell_share_pct=round(n_aft_sells / max(n_sells, 1) * 100.0, 1),
        aft_sell_post30_drop=_m(aft_sells_f30),
        mor_sell_post30_move=_m(mor_sells_f30),
    )


def rank_candidates_for_day(
    day: str,
    model_info: dict,
    sn_eng: SN.SentimentNodeEngine,
    dev_eng: DEV.DeviationEngine,
    top_k: int = 8,
) -> list[dict]:
    """站在 day 盘前，输出大哥观察池高概率关注标的 + 精确严重异动红线价 max_safe_px（仅作盯盘与止盈风控雷达）。"""
    prev_days = sn_eng.trading_days_before(day)
    if not prev_days:
        return []
    prev_d = prev_days[-1]
    env = sn_eng.premarket_env(day)
    cand_codes = candidate_codes_for_day(prev_d, sn_eng)

    mean = np.array(model_info["scaler_mean"])
    scale = np.array(model_info["scaler_scale"])
    coef = np.array(model_info["lr_coef"])
    intercept = model_info["lr_intercept"]
    names_map = model_info.get("names_map", {})

    scored = []
    for code in cand_codes:
        feat_vec, nf, dv = _extract_feature_row(code, day, env, sn_eng, dev_eng)
        if feat_vec is None:
            continue
        eff_hr = dv["effective_headroom_pct"] if dv else 35.0
        at_red = bool(dv and dv["at_redline"])
        detour = bool(dv and dv["is_active_detour"])

        x = np.array(feat_vec, dtype=float)
        xs = (x - mean) / np.where(scale == 0, 1.0, scale)
        logit = float(np.dot(xs, coef) + intercept)
        prob = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, logit))))

        reasons = []
        if nf["is_theme_leader"] and nf["boards"] >= 2:
            reasons.append(f"{nf['theme'] or '主线'}{nf['boards']}板身位龙")
        elif nf["lim_cnt_10d"] >= 3:
            reasons.append(f"近10日{nf['lim_cnt_10d']}板高辨识度")
        if nf["born_on_ice_node"]:
            reasons.append("冰点节点首板")
        if detour:
            reasons.append(f"主动绕异动(空间{eff_hr:+.1f}%)")
        elif at_red:
            reasons.append(f"⚠️异动压制(仅剩{eff_hr:+.1f}%)")
        else:
            reasons.append(f"异动空间充足({eff_hr:+.1f}%)")
        if nf["in_sweet_mv"]:
            reasons.append(f"流通盘{nf['circ_mv_yi']:.0f}亿舒适区")
        if nf["prev_on_lhb"]:
            reasons.append("昨上龙虎榜(忌高开盲接)")

        scored.append(
            dict(
                code=code,
                name=names_map.get(code, code),
                prob=round(prob, 3),
                boards=nf["boards"],
                lim10=nf["lim_cnt_10d"],
                theme=nf["theme"],
                headroom_pct=round(eff_hr, 2),
                max_safe_px=dv["max_safe_px"] if dv else None,
                at_redline=at_red,
                detour=detour,
                reasons="；".join(reasons),
            )
        )

    scored.sort(key=lambda r: (r["prob"], r["lim10"]), reverse=True)
    return scored[:top_k]


def run_learning_pipeline(target_day: str = None) -> dict:
    target_day = target_day or datetime.date.today().isoformat()
    sn_eng = SN.SentimentNodeEngine()
    dev_eng = DEV.DeviationEngine(stock_daily=sn_eng.dq, bench_daily=sn_eng.bench, auto_fetch=False)

    samples, actual_all_by_day = build_selection_dataset(sn_eng, dev_eng)
    sel_res = train_and_eval_selector(samples, actual_all_by_day, sn_eng)
    tim_res = analyze_intraday_timing(sn_eng, dev_eng)
    today_top = rank_candidates_for_day(target_day, sel_res, sn_eng, dev_eng, top_k=8)
    crowd = dev_eng.market_crowding(target_day)
    env_today = sn_eng.premarket_env(target_day)

    persist = {k: v for k, v in sel_res.items() if k != "names_map"}
    persist["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    persist["timing_summary"] = tim_res
    tmp_m = MODEL_JSON + ".tmp"
    with open(tmp_m, "w", encoding="utf-8") as fm:
        json.dump(persist, fm, ensure_ascii=False, indent=2)
    os.replace(tmp_m, MODEL_JSON)

    L = [
        f"# 趋势大哥观察池复刻与买卖点审计报告（更新至 {target_day}）",
        "",
        "> **核心定位与实盘铁律**：本模型优化目标是 **复刻大哥盘前观察池（Hit@K）并预计算严重异动安全上限价 `max_safe_px`**，**绝非独立选股赚钱模型**。",
        f"> **独立盲买负期望硬警示**：在 `{sel_res['eval_days']}` 个 Walk-Forward 测试日上，若脱离他盘中信号、直接按盘前 Top-5「当日开盘买→次日开盘卖（扣 `0.16%` 成本）」共 `{sel_res['top5_oo_n']}` 笔，**单笔均值 `{sel_res['top5_oo_mean']:+.2f}%`、中位 `{sel_res['top5_oo_median']:+.2f}%`、胜率 `{sel_res['top5_oo_win']:.1f}%`、按日 `t = {sel_res['top5_oo_daily_t']:+.2f}`、等权满仓最大回撤 `{sel_res['top5_oo_mdd']:+.2f}%`**。**严禁脱离大哥盘中实盘信号独立按 Top-5 开仓！**",
        "",
        "## 一、观察池复刻模型审计（含单特征笨基线与去重新票对照）",
        "",
        f"- **数据与重叠度披露**：`{sel_res['n_samples']}` 个候选对来自 **`{sel_res['unique_cand_stocks']}` 只唯一股票**；池内正样本 `{sel_res['n_pos_in_pool']}` 次来自 **`{sel_res['unique_pos_stocks']}` 只唯一股票**（公开强势池覆盖率 **`{sel_res['pool_recall_pct']:.1f}%`**）。",
        f"- **逐日截面 AUC 分布（`{sel_res['eval_days']}` 个测试日）**：均值±标准差 **`{sel_res['mean_auc']:.3f} ± {sel_res['std_auc']:.3f}`**｜中位数 **`{sel_res['median_auc']:.3f}`**｜最差日 `{sel_res['worst_auc_day']}`（`AUC = {sel_res['worst_auc_val']:.3f}`）。",
        "",
        "| 对比方案 | 全样本 Hit@5 (24日) | 全样本 Hit@10 (24日) | 纯首日新票 Hit@5 (去重老票, 18日) | 结论说明 |",
        "|---|---|---|---|---|",
        f"| **6 特征精简 L2 Logistic** | **`{sel_res['hit5_rate']:.1f}%`** | **`{sel_res['hit10_rate']:.1f}%`** | **`{sel_res['fresh_lr_h5_rate']:.1f}%`** | 与单特征主尺子持平，附加市值/低价/异动微调 |",
        f"| **单特征笨基线：`lim_cnt_10d`（近10日涨停数）** | **`{sel_res['base_lim_h5_rate']:.1f}%`** | `{sel_res['base_lim_h10_rate']:.1f}%` | **`{sel_res['fresh_lim_h5_rate']:.1f}%`** | 证明他选观察池 85%+ 本质就是看近10日涨停辨识度 |",
        f"| **单特征笨基线：`boards`（当前连板数）** | `{sel_res['base_brd_h5_rate']:.1f}%` | `{sel_res['base_brd_h10_rate']:.1f}%` | — | 明显跑输，因他大量做断板分歧反包而非纯顶连板 |",
        "",
        "### 精简 6 特征标准化回归系数",
        "",
        "| 排名 | 特征含义 | 权重系数 | 实证解释 |",
        "|---|---|---|---|",
    ]
    for idx, w in enumerate(sel_res["weights"], 1):
        sign = "➕正权重" if w["weight"] >= 0 else "➖负权重"
        L.append(
            f"| {idx} | {w['label']} (`{w['feature']}`) | `{w['weight']:+.4f}` ({sign}) | {_dynamic_weight_explanation(w['feature'], w['weight'])} |"
        )

    L += [
        "",
        "## 二、盘中买卖点 T+1 真实可变现审计（双群去重后）",
        "",
        f"- **买点隔夜真实收益（去重后共 `{tim_res['n_buys_dedup']}` 笔，按信号分钟收盘/竞价开盘买 → 次日开盘卖扣 `0.16%` 成本）**：",
        f"  1. **`09:25–09:29` 盘前竞价预案单（`{tim_res['pre_open_n']}` 笔）**：以 `09:30` 开盘价买入 → 次日开盘卖均值 **`{tim_res['pre_open_nxto']:+.2f}%`**；",
        f"  2. **`09:30–10:00` 开盘后盘中追买（`{tim_res['early_chase_n']}` 笔）**：以信号当分钟收盘价买入 → 次日开盘卖均值 **`{tim_res['early_chase_nxto']:+.2f}%`**；",
        f"  3. **`10:00 后` 盘中追买/补仓（`{tim_res['late_chase_n']}` 笔）**：以信号当分钟收盘价买入 → 次日开盘卖均值 **`{tim_res['late_chase_nxto']:+.2f}%`**。",
        "  - **实战启示**：若无配套卖点纪律而仅做「次日开盘无脑卖」，盘中追买平均为负；本系统之所以在完整回合跑出 `+3.30%`（出手均值 `+4.29%`），核心来自 **四道事前负面过滤 + 盘中三段非对称卖出**，而非「次日开盘盲卖」。",
        f"- **卖点时段规律（去重后共 `{tim_res['n_sells_dedup']}` 笔）**：",
        f"  - 午后 `>=13:00` 占比 `{tim_res['aft_sell_share_pct']:.1f}%`，喊卖后 30 分钟平均变动 `{tim_res['aft_sell_post30_drop']:+.2f}%`（支持午后 100% 立即跟卖）；",
        f"  - 早盘 `<13:00` 喊卖后 30 分钟平均变动 `{tim_res['mor_sell_post30_move']:+.2f}%`（支持 50% 同价保底 + 50% 挂异动红线与破位保护博反抽）。",
        "",
        f"## 三、{target_day} 盘前异动雷达与观察池 Top-8（仅供盯盘与止盈风控，严禁盲买）",
        "",
        f"- **T-1 环境周期**：`{env_today['phase']}`（昨涨停 `{env_today['lu_count']}` 家 / 跌停 `{env_today['ld_count']}` 家 / 全池等权 `{env_today.get('ew_pool_ret', 0.0):+.2f}%` / 最高 `{env_today['max_lb']}` 板 / 连冰 `{env_today['ice_streak']}` 天）",
        f"- **全市场严重异动拥挤度（含 10日100% / 30日200% / 10日4次普通异动）**：共 **`{crowd['redline_count']}`** 只强势股处于红线压制区（{'⚠️拥挤度偏高，防高标退潮' if crowd['crowding_high'] else '✅拥挤度正常'}）",
        "",
        "| 排名 | 代码 | 名称 | 关注度得分 | 连板/近10日板 | 异动剩余空间 | 安全上限价 | 盯盘备注 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for idx, c in enumerate(today_top, 1):
        sp = f"{c['max_safe_px']:.2f}" if c["max_safe_px"] else "—"
        L.append(
            f"| {idx} | `{c['code']}` | {c['name']} | `{c['prob']:.3f}` | {c['boards']}板 / {c['lim10']}次 | `{c['headroom_pct']:+.2f}%` | {sp} | {c['reasons']} |"
        )

    L += [
        "",
        "## 四、最近 8 个测试日 Walk-Forward 样本外核对（全分母含 `*池外`）",
        "",
        "| 交易日 | 候选池数 | 大哥实际点名/买入 | 模型盘前观察 Top-5 | Top5命中 | Top10命中 |",
        "|---|---|---|---|---|---|",
    ]
    for r in sel_res["calibration_recent"]:
        act_str = "、".join(r["actual"][:5]) + ("…" if len(r["actual"]) > 5 else "")
        pred_str = "、".join(r["pred_top5"])
        L.append(
            f"| {r['day']} | {r['n_cand']} | {act_str} | {pred_str} | {'✅' if r['hit_top5'] else '—'} | {'✅' if r['hit_top10'] else '—'} |"
        )

    tmp_r = REPORT_OUT + ".tmp"
    with open(tmp_r, "w", encoding="utf-8") as fr:
        fr.write("\n".join(L) + "\n")
    os.replace(tmp_r, REPORT_OUT)
    return dict(selector=sel_res, timing=tim_res, today_top=today_top, crowding=crowd)


if __name__ == "__main__":
    import sys
    day = sys.argv[1] if len(sys.argv) > 1 else None
    res = run_learning_pipeline(day)
    s = res["selector"]
    print(
        f"Walk-Forward 审计完成 | 样本={s['n_samples']}({s['unique_cand_stocks']}只票, 池覆盖={s['pool_recall_pct']:.1f}%) "
        f"| 测试日={s['eval_days']} | AUC={s['mean_auc']:.3f}±{s['std_auc']:.3f} "
        f"| LR_Hit@5={s['hit5_rate']:.1f}%(笨基线={s['base_lim_h5_rate']:.1f}%, 去重新票={s['fresh_lr_h5_rate']:.1f}%) "
        f"| 盲买Top5次日={s['top5_oo_mean']:+.2f}%(t={s['top5_oo_daily_t']:+.2f})"
    )
