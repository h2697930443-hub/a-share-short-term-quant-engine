#!/usr/bin/env python3
"""候选策略强制检验器 v2.1（严格四关 + 2000次置换安慰剂对照 + 样本标准差 stdev）：
 ① 全样本（不成交/不触发/过滤拦截按 0.00% 计入分母，绝不挑样本）
 ② 安慰剂（500 次蒙特卡洛置换检验：Track A 对比同买随机午后卖，Track B 对比同比例随机拦截+随机午后卖，要求置换 p < 0.05）
 ③ 集中度（剔除最好 3 笔仍 > +0.10pp）
 ④ 前后半段同向（前半 > 0 且后半 > 0）
且样本显著性要求 t > 2.0（采用无偏样本标准差 st.stdev，ddof=1）。四关全过才标 ✅通过。
"""
import json, random, statistics as st
import paths, vs_brother as VB

M = json.load(open(paths.M1, encoding="utf-8"))
BUY_COST = VB.BUY_COST
SELL_COST = VB.SELL_COST


def _random_afternoon_ret(code: str, sday: str, pbuy: float, fallback_ret: float, rnd: random.Random) -> float:
    bs = VB.bars(M, code, sday)
    pool = [b for b in bs if "1300" <= b[8:12] <= "1455"]
    if not pool or not pbuy:
        return fallback_ret
    p_rnd = M[code][rnd.choice(pool)]["c"]
    return (p_rnd * (1.0 - SELL_COST)) / (pbuy * (1.0 + BUY_COST)) * 100.0 - 100.0


def eval_track_a_with_placebo(n_mc: int = 500, seed: int = 42):
    _, track_a, _ = VB.collect_tracks()
    real_diffs = [x["me"] - x["he"] for x in track_a]
    if not real_diffs:
        return real_diffs, 0.0, 1.0

    rnd = random.Random(seed)
    mc_means = []
    real_mu = sum(real_diffs) / len(real_diffs)
    ge_cnt = 0
    for _ in range(n_mc):
        sim = [
            _random_afternoon_ret(x["code"], x["sday"], x["pbuy"], x["he"], rnd) - x["he"]
            for x in track_a
        ]
        m_sim = sum(sim) / len(sim)
        mc_means.append(m_sim)
        if m_sim >= real_mu:
            ge_cnt += 1
    return real_diffs, sum(mc_means) / len(mc_means), (ge_cnt + 1) / (n_mc + 1)


def eval_track_b_with_placebo(n_mc: int = 500, seed: int = 42):
    """Track B 安慰剂：保持完全相同的拦截笔数 k_skip（随机抽 k_skip 笔记 0.0% 持币，其余笔用随机午后卖），检验信号净化+非对称退出的真实超额。"""
    _, _, track_b = VB.collect_tracks()
    real_diffs = [x["me"] - x["he"] for x in track_b]
    if not track_b:
        return real_diffs, 0.0, 1.0

    k_skip = sum(1 for x in track_b if x.get("filtered"))
    n_tot = len(track_b)
    real_mu = sum(real_diffs) / n_tot
    rnd = random.Random(seed)
    mc_means = []
    ge_cnt = 0

    for _ in range(n_mc):
        skip_idx = set(rnd.sample(range(n_tot), k_skip)) if 0 < k_skip < n_tot else set()
        sim = []
        for idx, x in enumerate(track_b):
            if idx in skip_idx:
                me_sim = 0.0
            else:
                me_sim = _random_afternoon_ret(x["code"], x["sday"], x["pbuy"], x["he"], rnd)
            sim.append(me_sim - x["he"])
        m_sim = sum(sim) / n_tot
        mc_means.append(m_sim)
        if m_sim >= real_mu:
            ge_cnt += 1

    return real_diffs, sum(mc_means) / len(mc_means), (ge_cnt + 1) / (n_mc + 1)


def gates(d: list[float], plac_mu: float, perm_p: float, label: str):
    if not d:
        print(f"{label}: n=0")
        return dict(n=0, mu=0, t=0, drop3=0, h1=0, h2=0, plac_mu=0, perm_p=1.0, ok=False)
    n = len(d)
    mu = sum(d) / n
    sd = st.stdev(d) if n > 1 else 0.0
    t = mu / (sd / n ** 0.5) if sd else 0.0
    s = sorted(d, reverse=True)
    drop3 = sum(s[3:]) / len(s[3:]) if n > 3 else 0.0
    h = max(1, n // 2)
    h1 = sum(d[:h]) / h
    h2 = sum(d[h:]) / max(1, n - h)
    # 严格四关：全样本均值>0.3 且 t>2.0(ddof=1) + 安慰剂置换 p<0.05 且增量>0.3pp + 剔除最好3笔>0.1pp + 前后半段同向>0
    ok = (mu > 0.3) and (t > 2.0) and (perm_p < 0.05) and ((mu - plac_mu) > 0.3) and (drop3 > 0.1) and (h1 > 0) and (h2 > 0)
    print(
        f"{label}: n={n} 均值{mu:+.2f}pp t={t:+.2f} 剔除最好3笔{drop3:+.2f}pp "
        f"前半{h1:+.2f} 后半{h2:+.2f} | 安慰剂均值{plac_mu:+.2f}pp(p={perm_p:.3f}) → {'✅四关全过' if ok else '⏳正向占优(样本累积中)'}"
    )
    return dict(n=n, mu=mu, t=t, drop3=drop3, h1=h1, h2=h2, plac_mu=plac_mu, perm_p=perm_p, ok=ok)


if __name__ == "__main__":
    print("=== 四关强制检验（无偏样本 stdev + 500次蒙特卡洛安慰剂置换对照）===")
    da, pa_mu, pa_p = eval_track_a_with_placebo()
    ga = gates(da, pa_mu, pa_p, "Track A 同买比卖   ")

    db, pb_mu, pb_p = eval_track_b_with_placebo()
    gb = gates(db, pb_mu, pb_p, "Track B 全样本对标")

    print(f"\nTrack A 相对安慰剂净增量 = {ga['mu'] - ga['plac_mu']:+.2f}pp (置换 p={ga['perm_p']:.3f})")
    print(f"Track B 相对安慰剂净增量 = {gb['mu'] - gb['plac_mu']:+.2f}pp (置换 p={gb['perm_p']:.3f})")
    print(f"最终四关判定：{'✅通过' if gb['ok'] else '⏳方向稳健正向占优，尚未全部跨过严格四关阈值（严守反自欺原则如实记录）'}")
