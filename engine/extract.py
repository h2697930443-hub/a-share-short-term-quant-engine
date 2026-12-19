#!/usr/bin/env python3
"""语义级交易指令提取器 v2（向后兼容 extract.collect 接口）。

核心改进：
1. 保留原始换行符 `\n` 作为硬子句边界（修复 09:27 多票早盘帖换行被替换为空格导致的串句）。
2. 引用分离与联合消歧：解析 `<正文> > 回复：<群友>：<问题>`，绝不把群友提问里的动词（如"还用加仓嘛"）当成指令；
   仅当正文为明确清仓/撤退/否决指令且正文无股票、引用恰含唯一股票时，才安全绑定引用标的。
3. 子句级切分与跨票隔离：按 `\n`、`。；！？` 及带转折/切换词（切到/换到/另外/至于）的逗号切分子句，
   彻底消除"华胜先出，看情况切到真视通"把真视通误判为 sell 的问题。
4. 过滤未来计划与第三方描述（如"周一计划低吸…"、"有部分资金抄底天洋…"、"水泥板块…"）。
5. 细粒度意图分级（新增向后兼容字段）：
   - intent: open_buy | t_add | proxy_buy | board_buy | sell_close | sell_t | hold | veto
   - is_proxy_10cm: 是否为"无创业板20cm权限才给选的主板平替票"（如药明康德平替莱美药业）
   - forbid_no_base: 是否明确声明无底仓不可买或纯做T接回
   - confidence: hedge（试错/小仓位/撞运气/可做可不做）| normal
   - eligible_follow: 空仓 T+1 跟随者是否应执行该买单
"""
import json, re, os, glob

_LOCAL_ARCH = "/workspace/feishu-agent-bridge/data/archive"
_PORTABLE_ARCH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "feishu_archive")
ARCH = os.environ.get("SHORT_ARCH_DIR") or (_PORTABLE_ARCH if os.path.isdir(_PORTABLE_ARCH) else _LOCAL_ARCH)
CHATS = ["oc_REDACTED_CHAT_ID", "oc_REDACTED_CHAT_ID"]
ALIAS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "alias.json")
ALIAS = json.load(open(ALIAS_PATH))

# 板块/概念后缀防护：若简称后紧跟板块词，不视为个股指令
SECTOR_SUFFIX = re.compile(r"^(板块|概念|方向|题材|行情|指数|产业链)")

# 未来计划前缀（盘中聊明天/下周/明年计划，不作为当日即时指令）
FUTURE_PLAN = re.compile(
    r"(明天|明日|后天|周一|下周|下个月|明年).{0,14}(计划|打算|考虑|关注|再看|看看|找机会|低吸|打板|加仓|做T|决定|撤)"
    r"|等跌到.{0,8}(才|再|可以|抄底)"
)

# 第三方资金描述或事后反问总结（复盘解盘而非当下指令）
THIRD_PARTY = re.compile(
    r"(有部分资金|部分资金|有资金|主力资金|游资|量化|散户|别人|今天抄底的|昨天买的|去打板.{0,6}反思"
    r"|不是刚建仓吗|剩今天低吸的|今天低吸的兄弟|你们在哪出|都出了吗|都T了嘛|你们卖了吗)"
)

# 引用切分
QUOTE_SPLIT = re.compile(r"(?:>\s*)?回复[:：]")

# 否定回复（针对群友问能不能买/加仓）
PURE_REFUSAL = re.compile(r"^\s*(不用|不要|别|不加|没必要|算了|不买|不追|不搞|没喊|肯定不)\b|^\s*(不用|不要|不加|没必要|算了|没喊)")

# 动作词库（按优先级与语义细分）
VETO_RX = re.compile(
    r"(不要买|别买|不搞|放弃|不参与|只卖不买|别碰|不要去|不能去|去不了|别去|不进|不追|不要加|别加|先不要加|宣告淘汰|直接pass|pass掉)",
    re.I,
)
SELL_T_RX = re.compile(r"(T出去|T出|赶紧T|可以T|T掉|把.{0,6}加的.{0,4}出|出.{0,4}一半|先落袋一半|落袋一半|减半|出掉一半|先出一半|降一下仓位|降仓位|减点仓)")
SELL_CLOSE_RX = re.compile(
    r"(一把出光|一把出了|一把出|出光|全部落袋|全部撤退|清仓|清一半|出清|直接撤|撤退|落袋|卖点|跑路|跑呀|跑啊|都走|要走|先出|卖掉|出吧|出去吧|出掉|止损离场|止损撤退|走人|砸出去|直接走了|减仓|减一点|减掉|空仓|把先手.{0,4}出)"
)
BUY_BOARD_RX = re.compile(r"(打板|回封板.{0,4}打|板上加仓|秒板.{0,6}打板)")
BUY_T_RX = re.compile(r"(接回来|接回|加仓做T|做T.{0,4}加|加一笔|加一点|加仓)")
BUY_OPEN_RX = re.compile(
    r"(进一点|低吸一笔|低吸一点|低吸|介入一点|介入|买入|建仓|上车|抄一笔|抄一下|抄底|拿个先手|建个仓|可以考虑进|吸一笔|捞一笔|捞一把)"
)
HOLD_RX = re.compile(
    r"(锁仓|格局|不动|先观察|观察一下|观察承接|拿着|先不要动|别动|继续拿|暂时不动|等通知|等我通知|先观望|观望|不用看|不用管)"
)

KEEP_POS = re.compile(r"(就留|留着|不卖|别卖|先不卖|先不要做T|不要做T|继续拿|拿着别动|暂时不动|没加仓的不动|没加的话拿着不动)")
NO_BASE_FORBID = re.compile(r"(没有先手.{0,8}(不要|别)|没先手.{0,8}(不要|别)|无先手.{0,6}(不要|别))")
ALLOW_NEW_ENTRY = re.compile(r"(没先手.{0,8}(也可以|可以)|没有先手.{0,8}(也可以|可以)|昨天没进.{0,8}(也可以|可以))")
PROXY_10CM_CUE = re.compile(r"(没有权限|没权限|无权限|没有创业板权限|没开创业板)")
HEDGE_CUE = re.compile(
    r"(试错|试水|撞撞运气|撞运气|可做可不做|确定性不高|确定性不是很高|盈亏比不高|小仓位|迷你仓|轻仓)"
)
COND_LOOK_ONLY = re.compile(r"(看情况切到|看看有没有|观察有没有|明天再看|尾盘再看)")


def reload_aliases():
    global ALIAS
    ALIAS = json.load(open(ALIAS_PATH))
    return ALIAS


def msgs(day):
    out = []
    for chat in CHATS:
        p = f"{ARCH}/{chat}/{day}.jsonl"
        if not os.path.exists(p):
            continue
        for l in open(p):
            try:
                r = json.loads(l)
            except Exception:
                continue
            raw_t = r.get("text") or ""
            # 头部用单行解析发言人与时间，正文保留换行符！
            m = re.search(r"发布时间[：:]\s*(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})\s*", raw_t)
            if not m:
                continue
            header = raw_t[: m.start()].replace("\n", " ")
            who_m = re.search(r"发言人[：:]\s*(.+)", header)
            who = who_m.group(1).strip() if who_m else ""
            if who and "趋势大哥" not in who:
                continue
            body = raw_t[m.end() :].strip()
            if not body:
                continue
            out.append(dict(day=m.group(1), hm=m.group(2), body=body, chat=chat[-6:]))
    return out


def split_own_and_quote(body: str):
    m = QUOTE_SPLIT.search(body)
    if not m:
        return body.strip(), ""
    own = body[: m.start()].rstrip(" >\n\r\t")
    quote = body[m.end() :].strip()
    return own, quote


def stocks_in(text: str) -> dict[str, str]:
    """长名优先匹配，自动屏蔽重叠短名与板块词后缀。"""
    found = {}
    occupied = []
    for al in sorted(ALIAS, key=len, reverse=True):
        start = 0
        while True:
            idx = text.find(al, start)
            if idx < 0:
                break
            end = idx + len(al)
            start = idx + 1
            # 检查是否与已匹配的更长股票名位置重叠
            if any(not (end <= a or idx >= b) for a, b in occupied):
                continue
            # 检查板块词后缀（如 "水泥板块"）
            after = text[end : end + 4]
            if len(al) <= 2 and SECTOR_SUFFIX.match(after):
                continue
            code = ALIAS[al]
            occupied.append((idx, end))
            if code not in found:
                found[code] = al
            break
    return found


def split_clauses(own: str) -> list[str]:
    """将正文拆分为独立语义子句，保留顿号/和/与并列结构在同一子句，切开换行、句号及无标点粘连句。"""
    # 修复飞书富文本卡片拼接导致的无标点粘连（如 "东方海洋，开盘先落袋一半青岛与广百先观望"、"广百撤退芒果落袋"）
    # 仅当收尾词之前的片段已经包含另一只股票时，才在新股票前切分（绝不把 "介入一点莱美药业" 的动宾结构切碎！）
    alias_pat = "|".join(re.escape(k) for k in sorted(ALIAS, key=len, reverse=True) if len(k) >= 2)
    glue_rx = re.compile(
        rf"(一半先|一半|撤退|落袋|不动|观望|打板|跑路|走人|做T|加不加仓)(?:哈|哦|咯|吧)?\s*((?:你们的|手里有|有)?(?:{alias_pat}))"
    )
    pos = 0
    rebuilt = []
    for m in glue_rx.finditer(own):
        prefix = own[pos : m.end(1)]
        if stocks_in(prefix):
            rebuilt.append(own[pos : m.start(2)] + "\n")
            pos = m.start(2)
    rebuilt.append(own[pos:])
    own = "".join(rebuilt)

    # 先按换行和句末标点硬切
    primary = re.split(r"[\n\r。；！？!?]+", own)
    clauses = []
    # 当逗号后出现新的股票或明确转折/切换词时，进一步切分逗号
    trans_rx = re.compile(r"，\s*(?=(?:另外|至于|还有|相反|但是|不过|没有权限|没权限|有创业板权限|看情况切到|切到|换到))")
    for seg in primary:
        seg = seg.strip()
        if not seg:
            continue
        sub = trans_rx.split(seg)
        for s in sub:
            s = s.strip()
            if not s:
                continue
            # 若同一逗号句内包含 >=2 只不同股票且逗号两侧各有动作词，按逗号细分
            st = stocks_in(s)
            if len(st) >= 2 and ("，" in s or "," in s):
                parts = [p.strip() for p in re.split(r"[，,]+", s) if p.strip()]
                # 合并纯前置主语片段（如 "青岛食品，" + "开盘下杀加一笔"）
                merged = []
                i = 0
                while i < len(parts):
                    cur = parts[i]
                    has_verb = bool(
                        VETO_RX.search(cur)
                        or SELL_T_RX.search(cur)
                        or SELL_CLOSE_RX.search(cur)
                        or BUY_BOARD_RX.search(cur)
                        or BUY_T_RX.search(cur)
                        or BUY_OPEN_RX.search(cur)
                        or HOLD_RX.search(cur)
                    )
                    if not has_verb and i + 1 < len(parts):
                        parts[i + 1] = cur + "，" + parts[i + 1]
                    else:
                        merged.append(cur)
                    i += 1
                clauses.extend(merged if merged else [s])
            else:
                clauses.append(s)
    return clauses


def _classify_clause_verb(clause: str):
    """对单个子句判定 (action, intent)。"""
    if not clause or FUTURE_PLAN.search(clause) or THIRD_PARTY.search(clause):
        return None, None
    if COND_LOOK_ONLY.search(clause) and not (SELL_CLOSE_RX.search(clause) or SELL_T_RX.search(clause)):
        return "hold", "hold"

    # 检查是否是 "加一笔，没有先手的不要买" 结构
    forbid_nb = bool(NO_BASE_FORBID.search(clause))
    allow_new = bool(ALLOW_NEW_ENTRY.search(clause))

    # 若并非针对"没先手"的局部提醒，且出现明确 veto 词
    clause_for_veto = NO_BASE_FORBID.sub("", clause) if forbid_nb else clause
    if VETO_RX.search(clause_for_veto):
        return "veto", "veto"

    if KEEP_POS.search(clause) and not (SELL_CLOSE_RX.search(clause) or SELL_T_RX.search(clause)):
        return "hold", "hold"

    # 预处理修饰语与买后止盈止损附带说明：
    # 1) "把早上T出去的接回来" 中 "T出去的" 是定语修饰 "接回来"(buy)，不是当下的卖出指令
    # 3) 风险提示 / 分人群建议 ≠ 卖出指令（2026-11-30 真视通被误判为 sell）
    #    "根据自身的风险承受能力来" / "保守的兄弟可以减仓，或者走" 都是把决定权交给读者
    if re.search(r"(根据自身的风险承受能力|风险承受能力来|风险与收益并存|风险收益并存)", clause) \
       or re.search(r"(保守的|激进的|稳健的)兄弟(可以|就|自己)", clause):
        if not re.search(r"(全部卖出|全部出掉|清仓|马上卖|立刻卖|现在就卖)", clause):
            return "hold", "hold"
    clean_for_sell = re.sub(r"T出去的|卖掉的|出掉的", "", clause)
    # 2) "现价去抄…亏0.5%就撤退 / 等冲高拉升跑路" 或 "先不要做T…4个点再考虑T出去"
    if re.search(r"(先不要做T|不要做T|先别做T)", clause):
        return "hold", "hold"
    clean_for_sell = re.sub(r"(亏|跌破)[^，。；]{0,10}(就撤退|撤退|止损|离场)", "", clean_for_sell)
    clean_for_sell = re.sub(
        r"(?:如果|要是|若)?(?:指数)?(?:反弹不了|不反弹|走弱|不行|不板|破位)[^，。；]{0,8}(?:就|直接)?(?:撤退|跑路|止损|离场|出掉|走人)",
        "",
        clean_for_sell,
    )
    clean_for_sell = re.sub(r"(?:等)?冲高[^，。；]{0,8}(跑路|落袋|撤退|T出去|T出|出)", "", clean_for_sell)

    # 买卖共存时的先后与条件关系（如 "开盘如果冲高不板就撤退" vs "买一点，破位就止损"）
    st_m = SELL_T_RX.search(clean_for_sell)
    sc_m = SELL_CLOSE_RX.search(clean_for_sell)
    bb_m = BUY_BOARD_RX.search(clause)
    bt_m = BUY_T_RX.search(clause)
    bo_m = BUY_OPEN_RX.search(clause)

    b_m = bo_m or bt_m or bb_m
    s_m = st_m or sc_m

    if b_m and s_m:
        # 例如 "今天-4%加的T出去" -> "加的" 是定语修饰 "T出去"，核心动作在后面是 sell_t！
        if re.search(r"(加的|买的|进的|抄的).{0,6}(T出去|T出|出掉|出了|落袋)", clause):
            return "sell", ("sell_t" if st_m else "sell_close")
        if b_m.start() < s_m.start():
            # 若卖在条件从句里（如"低吸一笔，跌破xxx止损" / "抄一下，反弹不了撤退"），主动作是 buy
            if re.search(r"(如果|要是|跌破|不破|万一|反弹不了|不反弹|假设)", clause[b_m.end() : s_m.start() + 4]):
                pass  # fall through to buy
            else:
                return "sell", ("sell_t" if st_m else "sell_close")
        else:
            # 卖在前，买在后（如 "先出A，再进B" 已在 split_clauses 拆开；同票如 "撤退了别抄底" 是 sell）
            return "sell", ("sell_t" if st_m else "sell_close")

    if s_m:
        return "sell", ("sell_t" if st_m else "sell_close")

    if b_m:
        if PROXY_10CM_CUE.search(clause):
            return "buy", "proxy_buy"
        if bb_m and not bo_m:
            return "buy", "board_buy"
        if (bt_m and not bo_m and not allow_new) or (forbid_nb and not allow_new):
            return "buy", "t_add"
        if allow_new:
            return "buy", "open_buy"
        return "buy", ("open_buy" if bo_m else "t_add")

    if HOLD_RX.search(clause):
        return "hold", "hold"
    return None, None


def _stock_subclause(clause: str, alias: str) -> str:
    """当同一子句含多只票（无标点粘连）时，截取属于 alias 的局部子句窗口。"""
    st = stocks_in(clause)
    if len(st) <= 1:
        return clause
    if re.search(rf"{re.escape(alias)}\s*[、和与及]", clause) or re.search(rf"[、和与及]\s*{re.escape(alias)}", clause):
        return clause
    i = clause.find(alias)
    if i < 0:
        return clause
    left_b = 0
    right_b = len(clause)
    for c_other, al_other in st.items():
        if al_other == alias:
            continue
        j = clause.find(al_other)
        if j < 0:
            continue
        if j + len(al_other) <= i:
            left_b = max(left_b, j + len(al_other))
        elif j >= i + len(alias):
            right_b = min(right_b, j)
    return clause[left_b:right_b]


def _per_stock_in_clause(clause: str, alias: str, full_own: str):
    """当同一子句仍含多只票且未用逗号隔开时（如无标点粘连），按最近动词定位。"""
    return _classify_clause_verb(_stock_subclause(clause, alias))


_CN_NUM = {"一": 1.0, "两": 2.0, "二": 2.0, "一两": 2.0, "三": 3.0, "四": 4.0, "五": 5.0, "六": 6.0, "七": 7.0, "八": 8.0}


def parse_buy_condition(sub: str, intent: str) -> dict | None:
    """从单票局部子句提取限价/条件单结构（无明确价位表述返回 None）。"""
    if intent == "board_buy":
        return None
    soft = bool(re.search(r"(左右|附近|这里|上下|一带)", sub))
    optional = bool(re.search(r"(杀不到就算了|没杀到[^，。]*就不|不到[^，。]*不|有.{0,12}机会)", sub))

    # 1) 明确绝对价格（如 "7.26低吸" / "21.2附近" / "16.4左右"，排除仓位层数与百分比）
    for m in re.finditer(r"(?<![.\d-])(\d{1,3}\.\d{1,2})(?!\d)", sub):
        tail = sub[m.end() : m.end() + 8]
        if re.match(r"^\s*(?:[—\-~到至]+\s*[\d.]+\s*)?(?:%|个点|点|层|成|板|秒|分|cm)", tail):
            continue
        px = float(m.group(1))
        if px >= 1.0:
            return dict(type="abs", value=round(px, 2), soft=soft, optional=optional)

    # 2) 百分比区间（如 "-5或者-6%左右" 取较易触及上限 -5%）
    rm = re.search(r"([+-]?\d+(?:\.\d+)?)\s*(?:或者|或|~|至|到)\s*([+-]?\d+(?:\.\d+)?)\s*(%|个点)", sub)
    if rm:
        v1, v2 = float(rm.group(1)), float(rm.group(2))
        if v1 < 0 and v2 > 0:
            v2 = -v2
        val = max(v1, v2) / 100.0
        return dict(type="pct", value=round(val, 4), ref="prev_close", soft=soft, optional=optional)

    # 3) 单个数字百分比/个点（如 "-8%", "-4%左右", "3%左右", "1个点以内"），排除"止损0.5%/亏0.5%"
    for pm in re.finditer(r"([+-]?\d+(?:\.\d+)?)\s*(%|个点)", sub):
        prefix = sub[max(0, pm.start() - 8) : pm.start()]
        if re.search(r"(止损|亏|跌破|仓位|层)[为是：:]?\s*$", prefix):
            continue
        val = float(pm.group(1)) / 100.0
        return dict(type="pct", value=round(val, 4), ref="prev_close", soft=soft, optional=optional)

    # 4) 中文数字"个点"（如 "一个点这里" / "一两个点"）
    cm = re.search(r"(负|跌)?(一两|[一二两三四五六七八])\s*个点", sub)
    if cm:
        val = _CN_NUM[cm.group(2)] / 100.0
        if cm.group(1):
            val = -val
        return dict(type="pct", value=round(val, 4), ref="prev_close", soft=(soft or cm.group(2) == "一两"), optional=optional)

    # 5) 0轴 / 零轴 / 平盘
    if re.search(r"(0轴|零轴|平盘)", sub):
        return dict(type="pct", value=0.0, ref="prev_close", soft=soft, optional=optional)

    # 6) 地板（跌停）
    if "地板" in sub:
        return dict(type="pct", value=-0.10, ref="prev_close", soft=soft, optional=optional)

    return None


def resolve_limit_price(cond: dict | None, prev_close: float) -> float | None:
    """将 buy_condition 结构解析为具体委托限价（严格按条件价执行，不再擅自放宽 soft 容差）。"""
    if not cond:
        return None
    ctype = cond.get("type")
    if ctype == "abs":
        base_px = float(cond["value"])
    elif ctype == "pct":
        if not prev_close or prev_close <= 0:
            return None
        base_px = float(prev_close) * (1.0 + float(cond["value"]))
    else:
        return None
    return round(base_px, 2)


def parse_sell_condition(sub: str) -> dict | None:
    """从单票卖出子句提取条件卖单触发结构（无明确价位/涨幅条件返回 None）。"""
    if not sub:
        return None
    if re.search(r"(翻红|红盘)", sub):
        return dict(type="pct", value=0.0, op=">=", ref="prev_close", label="翻红")

    # 如 "莱美0轴附近，-1%以内把昨天的先手出掉哈" -> 允许在 -1% 以上卖出
    m_in = re.search(r"([+-]?\d+(?:\.\d+)?)\s*(%|个点)以内", sub)
    if m_in:
        val = float(m_in.group(1)) / 100.0
        return dict(type="pct", value=round(val, 4), op=">=", ref="prev_close", label="条件卖出")

    if re.search(r"(0轴|零轴|平盘)", sub):
        return dict(type="pct", value=0.0, op=">=", ref="prev_close", label="0轴")

    m_up = re.search(r"(?:回拉|拉|冲高|涨|反弹|到|给到)(?:到|至)?\s*([+-]?\d+(?:\.\d+)?)\s*(%|个点)", sub)
    if m_up:
        val = float(m_up.group(1)) / 100.0
        return dict(type="pct", value=round(val, 4), op=">=", ref="prev_close", label="条件卖出")

    m_pct_sell = re.search(r"([+-]?\d+(?:\.\d+)?)\s*(%|个点)(?:左右|附近)?(?:把|全|全部|都)?(?:出|T|落袋|卖|走)", sub)
    if m_pct_sell:
        val = float(m_pct_sell.group(1)) / 100.0
        return dict(type="pct", value=round(val, 4), op=">=", ref="prev_close", label="条件卖出")

    for m in re.finditer(r"(?<![.\d-])(\d{1,3}\.\d{1,2})(?!\d)", sub):
        tail = sub[m.end() : m.end() + 8]
        if re.match(r"^\s*(?:[—\-~到至]+\s*[\d.]+\s*)?(?:%|个点|点|层|成|板|秒|分|cm)", tail):
            continue
        px = float(m.group(1))
        if px >= 1.0:
            return dict(type="abs", value=round(px, 2), op=">=", label="条件卖出")

    return None


def resolve_sell_trigger_price(cond: dict | None, prev_close: float) -> float | None:
    """将 sell_condition 结构解析为具体卖出触发价（>= 该价触发卖出）。"""
    if not cond:
        return None
    ctype = cond.get("type")
    if ctype == "abs":
        return round(float(cond["value"]), 2)
    if ctype == "pct":
        if not prev_close or prev_close <= 0:
            return None
        return round(float(prev_close) * (1.0 + float(cond["value"])), 2)
    return None


def classify(body: str) -> str:
    """兼容旧接口：返回整条消息主动作类别（>260字复盘长文返回空串）。"""
    own, _ = split_own_and_quote(body)
    if len(own) > 260 or not own.strip():
        return ""
    if PURE_REFUSAL.search(own):
        return ""
    for cl in split_clauses(own):
        act, _ = _classify_clause_verb(cl)
        if act in ("buy", "sell", "veto"):
            return act
    for cl in split_clauses(own):
        act, _ = _classify_clause_verb(cl)
        if act:
            return act
    return ""


def extract_message(m: dict) -> list[dict]:
    """从单条消息提取结构化指令列表。"""
    body = m["body"]
    own, quote = split_own_and_quote(body)
    if not own or len(own) > 260:
        return []

    # 群友问"还用加仓嘛/能买吗"，大哥回"不用/不买/算了" -> 绝不触发买单
    if quote and PURE_REFUSAL.search(own):
        return []

    clauses = split_clauses(own)
    keep_map = {}
    for cl in clauses:
        if KEEP_POS.search(cl) and not (SELL_CLOSE_RX.search(cl) or SELL_T_RX.search(cl)):
            keep_map.update(stocks_in(cl))

    results = []
    own_stocks_total = stocks_in(own)

    for cl in clauses:
        st = stocks_in(cl)
        if not st:
            continue
        for code, al in st.items():
            sub_cl = _stock_subclause(cl, al)
            act, intent = _classify_clause_verb(sub_cl)
            if not act:
                continue
            if act == "sell" and code in keep_map:
                continue
            is_proxy = (intent == "proxy_buy") or bool(PROXY_10CM_CUE.search(sub_cl))
            if is_proxy and act == "buy":
                intent = "proxy_buy"
            forbid_nb = bool(NO_BASE_FORBID.search(sub_cl)) and not bool(ALLOW_NEW_ENTRY.search(sub_cl))
            if forbid_nb and act == "buy" and intent == "open_buy":
                intent = "t_add"
            conf = "hedge" if HEDGE_CUE.search(sub_cl) else "normal"
            # 对于纯"接回来/把T的接回"，无底仓者不跟新仓
            if act == "buy" and re.search(r"(接回来|接回)", sub_cl) and not ALLOW_NEW_ENTRY.search(sub_cl):
                intent = "t_add"
                forbid_nb = True
            eligible = (
                (act == "buy")
                and (not is_proxy)
                and (not forbid_nb)
            )
            buy_cond = parse_buy_condition(sub_cl, intent or act) if act == "buy" else None
            sell_cond = parse_sell_condition(sub_cl) if act == "sell" else None

            results.append(
                dict(
                    day=m["day"],
                    hm=m["hm"],
                    code=code,
                    alias=al,
                    action=act,
                    intent=intent or act,
                    is_proxy_10cm=is_proxy,
                    forbid_no_base=forbid_nb,
                    confidence=conf,
                    buy_condition=buy_cond,
                    sell_condition=sell_cond,
                    eligible_follow=eligible if act == "buy" else (act in ("sell", "veto")),
                    from_reply=False,
                    text=body.replace("\n", " ")[:140],
                )
            )

    # 特殊场景：正文无任何股票名，但有明确清仓/撤退/否决指令，且引用问句里恰好只有 1 只股票
    # 例："难哦，直接走了好点 > 回复：用户：周五的水泥还没出…"
    if not own_stocks_total and quote:
        q_stocks = stocks_in(quote)
        if len(q_stocks) == 1:
            act, intent = _classify_clause_verb(own)
            if act in ("sell", "veto"):
                code, al = next(iter(q_stocks.items()))
                sell_cond = parse_sell_condition(own) if act == "sell" else None
                results.append(
                    dict(
                        day=m["day"],
                        hm=m["hm"],
                        code=code,
                        alias=al,
                        action=act,
                        intent=intent or act,
                        is_proxy_10cm=False,
                        forbid_no_base=False,
                        confidence="normal",
                        buy_condition=None,
                        sell_condition=sell_cond,
                        eligible_follow=True,
                        from_reply=True,
                        text=body.replace("\n", " ")[:140],
                    )
                )

    return results


def _hm_secs(hm: str) -> int:
    ps = (hm or "00:00:00").split(":")
    h = int(ps[0]) if len(ps) > 0 and ps[0].isdigit() else 0
    m = int(ps[1]) if len(ps) > 1 and ps[1].isdigit() else 0
    s = int(ps[2]) if len(ps) > 2 and ps[2].isdigit() else 0
    return h * 3600 + m * 60 + s


RISK_DISCLOSURE_RX = re.compile(r"(根据自身的风险承受能力|风险承受能力来|风险与收益并存|风险收益并存|保守的兄弟可以|激进的.{0,4}可以)")
IMPERATIVE_SELL_RX = re.compile(r"(全部卖出|全部出掉|清仓|马上卖|立刻卖|现在就卖|大家卖|都卖)")


def _apply_risk_disclosure_override(rows):
    """整条消息级的兜底：含风险提示/分人群建议且无明确祈使卖出 → 该消息产生的所有卖出降级为 hold。
    依据：2026-11-30 真视通"根据自身的风险承受能力来"被误判为 sell。"""
    for r in rows:
        t = r.get("text") or ""
        if r.get("action") == "sell" and RISK_DISCLOSURE_RX.search(t) and not IMPERATIVE_SELL_RX.search(t):
            r["action"] = "hold"
            r["intent"] = "hold"
            r["risk_disclosure_downgraded"] = True
    return rows


def collect(days=None, eligible_only=False):
    if days is None:
        ds = set()
        for chat in CHATS:
            for f in glob.glob(f"{ARCH}/{chat}/*.jsonl"):
                ds.add(os.path.basename(f)[:-6])
        days = sorted(ds)
    rows = []
    for d in days:
        for m in msgs(d):
            rows.extend(extract_message(m))

    # 去重（同一指令在帖子群与聊天群双发，取最早一条；含跨分钟 180 秒内同文本双发去重）
    rows.sort(key=lambda x: (x["day"], x["hm"]))
    seen = set()
    last_by_key = {}
    out = []
    for r in rows:
        k = (r["day"], r["hm"][:5], r["code"], r["action"])
        if k in seen:
            continue
        ck = (r["day"], r["code"], r["action"])
        sec = _hm_secs(r["hm"])
        prev = last_by_key.get(ck)
        if prev and abs(sec - prev[0]) <= 180 and r.get("text", "")[:24] == prev[1]:
            continue
        seen.add(k)
        last_by_key[ck] = (sec, r.get("text", "")[:24])
        if eligible_only and r["action"] == "buy" and not r.get("eligible_follow", True):
            continue
        out.append(r)
    out = _apply_risk_disclosure_override(out)
    return out


if __name__ == "__main__":
    import sys
    days = sys.argv[1:] or None
    rows = collect(days)
    print(f"指令条数 {len(rows)}")
    for r in rows:
        if r["action"] in ("buy", "sell", "veto"):
            flags = []
            if r.get("is_proxy_10cm"):
                flags.append("10cm平替")
            if r.get("forbid_no_base"):
                flags.append("禁无先手")
            if r.get("from_reply"):
                flags.append("回复绑定")
            fstr = f" [{','.join(flags)}]" if flags else ""
            print(f'{r["day"]} {r["hm"][:5]} {r["action"]:4s} ({r["intent"]:10s}) {str(r["alias"]):6s}({r["code"]}){fstr} {r["text"][:65]}')
