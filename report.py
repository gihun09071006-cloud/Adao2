#!/usr/bin/env python3
"""ADAO2 daily report (KST 00:00 -> 23:59 of the previous day), sent to Telegram.

Usage:
  python3 report.py            # report for the most recent completed window, send
  python3 report.py --print    # print only (no Telegram)
"""
import bisect
import datetime
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import common as c

KST = datetime.timezone(datetime.timedelta(hours=9))
REPORT_HOUR = int(c.env("REPORT_HOUR_KST", "0"))
WEEKDAY = "월화수목금토일"
SPARK = "▁▂▃▄▅▆▇█"


def latest_window(now=None):
    """(start_ts, end_ts) of the most recent completed REPORT_HOUR->REPORT_HOUR KST window."""
    now = now or datetime.datetime.now(KST)
    end = now.replace(hour=REPORT_HOUR, minute=0, second=0, microsecond=0)
    if now < end:
        end -= datetime.timedelta(days=1)
    start = end - datetime.timedelta(days=1)
    return int(start.timestamp()), int(end.timestamp())


def _logs(b0, b1, flt):
    ranges = [(b, min(b1, b + c.MAX_LOG_RANGE - 1)) for b in range(b0, b1 + 1, c.MAX_LOG_RANGE)]

    def job(r):
        return c.rpc("eth_getLogs", [dict(flt, fromBlock=hex(r[0]), toBlock=hex(r[1]))])

    with ThreadPoolExecutor(6) as ex:
        return [lg for part in ex.map(job, ranges) for lg in part]


def n(v, d=0):
    return f"{v:,.{d}f}"


def signed(v, d=0):
    return ("+" if v >= 0 else "−") + n(abs(v), d)


def build(start_ts, end_ts):
    # exact block boundaries for every clock hour (bounds[h] = first block of hour h)
    with ThreadPoolExecutor(6) as ex:
        bounds = list(ex.map(c.block_at, [start_ts + h * 3600 for h in range(25)]))
    b0, b1 = bounds[0], bounds[24] - 1
    hour_of = lambda bn: max(0, min(23, bisect.bisect_right(bounds, bn) - 1))  # noqa: E731

    # --- hourly samples: price + fee (at the start of each hour, plus the close) ---
    hb = bounds[:24] + [b1]
    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(c.reserves, [hex(b) for b in hb]))
        fees = list(ex.map(c.get_fee, [hex(b) for b in hb]))
    prices = [u / a for a, u in res]
    fee_pct = [num * 100 / den for num, den in fees]

    # --- all swaps on the pair ---
    swaps = _logs(b0, b1, {"address": c.PAIR, "topics": [c.SWAP_V2]})
    mk = defaultdict(float)  # market (everyone except defender)
    df = defaultdict(float)  # defender
    hour_sell = defaultdict(float)
    hour_buy = defaultdict(float)
    sell_tx = defaultdict(float)  # tx -> gross ADAO2
    seller_gross = defaultdict(float)
    for lg in swaps:
        x = lg["data"][2:]
        a0i, a1i, a0o, a1o = (int(x[i * 64:(i + 1) * 64], 16) for i in range(4))
        sender, to = c.topic_addr(lg["topics"][1]), c.topic_addr(lg["topics"][2])
        bn = int(lg["blockNumber"], 16)
        h = hour_of(bn)
        is_def = c.DEFENDER in (sender, to)
        bucket = df if is_def else mk
        if a0i > 0:  # sell ADAO2 -> USDT
            usdt = a1o / 10**c.USDT_DECIMALS
            bucket["sell_usdt"] += usdt
            bucket["sell_n"] += 1
            if not is_def:
                hour_sell[h] += usdt
            if not is_def and to not in c.EXCLUDE:
                fee = fee_pct[h] / 100
                gross = a0i / 10**c.DECIMALS / (1 - fee if fee < 1 else 1)
                sell_tx[lg["transactionHash"]] += gross
                seller_gross[to] += gross
        else:  # buy
            usdt = a1i / 10**c.USDT_DECIMALS
            bucket["buy_usdt"] += usdt
            bucket["buy_n"] += 1
            if not is_def:
                hour_buy[h] += usdt
    big_sells = sum(1 for v in sell_tx.values() if v >= c.MIN_SELL * 0.9999)
    top = sorted(((v, a) for a, v in seller_gross.items() if a not in (c.DEFENDER, c.MSR)), reverse=True)[:3]
    top = [(v, a, c.is_contract(a)) for v, a in top]

    # --- MSR USDT flows ---
    msr_in = _logs(b0, b1, {"address": c.USDT, "topics": [c.TRANSFER, None, c.pad(c.MSR)]})
    msr_out = _logs(b0, b1, {"address": c.USDT, "topics": [c.TRANSFER, c.pad(c.MSR)]})
    u = 10**c.USDT_DECIMALS
    msr_in_sum = sum(int(lg["data"], 16) for lg in msr_in) / u
    msr_in_wallets = len({lg["topics"][1] for lg in msr_in})
    msr_out_sum = sum(int(lg["data"], 16) for lg in msr_out) / u
    msr_to_def = sum(int(lg["data"], 16) for lg in msr_out if c.topic_addr(lg["topics"][2]) == c.DEFENDER) / u
    msr_usdt = c.balance_of(c.USDT, c.MSR, hex(b1)) / u
    msr_adao = c.balance_of(c.TOKEN, c.MSR, hex(b1)) / 10**c.DECIMALS
    msr_usdt0 = c.balance_of(c.USDT, c.MSR, hex(b0 - 1)) / u
    def_usdt = c.balance_of(c.USDT, c.DEFENDER, hex(b1)) / u

    return dict(
        start=start_ts, end=end_ts, b0=b0, b1=b1, prices=prices, fee_pct=fee_pct, res_end=res[-1],
        mk=mk, df=df, hour_sell=hour_sell, hour_buy=hour_buy, big_sells=big_sells, top=top,
        msr_in_sum=msr_in_sum, msr_in_n=len(msr_in), msr_in_wallets=msr_in_wallets,
        msr_out_sum=msr_out_sum, msr_to_def=msr_to_def, msr_usdt=msr_usdt, msr_usdt0=msr_usdt0,
        msr_adao=msr_adao, def_usdt=def_usdt,
    )


def sparkline(vals):
    lo, hi = min(vals), max(vals)
    if hi - lo < 1e-12:
        return SPARK[3] * len(vals)
    return "".join(SPARK[int((v - lo) / (hi - lo) * (len(SPARK) - 1))] for v in vals)


def fmt_fee(v):
    return f"{v:.3f}".rstrip("0").rstrip(".") + "%"


def render(r):
    s = datetime.datetime.fromtimestamp(r["start"], KST)
    e = datetime.datetime.fromtimestamp(r["end"], KST) - datetime.timedelta(minutes=1)
    if s.date() == e.date():
        period = f"{s:%Y-%m-%d} ({WEEKDAY[s.weekday()]}) {s:%H:%M} ~ {e:%H:%M} (KST)"
    else:
        period = f"{s:%m/%d %H:%M} ~ {e:%m/%d %H:%M} (KST)"
    p0, p1 = r["prices"][0], r["prices"][-1]
    chg = (p1 / p0 - 1) * 100
    hi, lo = max(r["prices"]), min(r["prices"])
    def when(i):
        if i == len(r["prices"]) - 1:
            return f"{e:%H:%M} 마감"
        return f"{(REPORT_HOUR + i) % 24:02d}:00" + (" 시작" if i == 0 else "")
    hi_h = when(r["prices"].index(hi))
    lo_h = when(len(r["prices"]) - 1 - r["prices"][::-1].index(lo))
    arrow = "🔺" if chg > 0 else ("🔻" if chg < 0 else "➖")

    fees = r["fee_pct"]
    distinct = [fees[0]] + [f for i, f in enumerate(fees[1:], 1) if abs(f - fees[i - 1]) > 1e-9]
    if len(distinct) == 1:
        fee_line = f"{fmt_fee(fees[0])} 유지"
    elif len(distinct) <= 4:
        fee_line = " → ".join(fmt_fee(f) for f in distinct) + f"  ({len(distinct) - 1}회 변동)"
    else:
        fee_line = (f"{fmt_fee(fees[0])} → <b>{fmt_fee(fees[-1])}</b>  ({len(distinct) - 1}회 변동, "
                    f"최저 {fmt_fee(min(fees))} · 최고 {fmt_fee(max(fees))})")

    mk, df = r["mk"], r["df"]
    mk_net = mk["buy_usdt"] - mk["sell_usdt"]
    df_net = df["buy_usdt"] - df["sell_usdt"]
    pool_a, pool_u = r["res_end"]
    impact = 2 * df_net / pool_u * 100 if pool_u else 0
    if mk_net < 0:
        cover = f"{df_net / -mk_net * 100:.1f}%" if df_net > 0 else "0%"
        cover_line = f"방어율  <b>{cover}</b> (시장 순매도 대비)"
    else:
        cover_line = "방어율  시장 순매수 우위 (방어 불필요)"

    peak_h = max(range(24), key=lambda h: r["hour_sell"].get(h, 0))
    peak_v = r["hour_sell"].get(peak_h, 0)
    msr_delta = r["msr_usdt"] - r["msr_usdt0"]

    lines = [
        f"📊 <b>{c.SYMBOL} 일일 리포트</b>",
        f"🗓 {period}",
        "",
        "💵 <b>가격</b>",
        f"{p0:.3f} → <b>{p1:.3f}</b> USDT  {arrow} {chg:+.2f}%",
        f"고 {hi:.3f} ({hi_h}) · 저 {lo:.3f} ({lo_h})",
        f"<code>{sparkline(r['prices'])}</code>",
        f"💸 판매수수료  {fee_line}",
        "",
        "📈 <b>시장 거래</b> (일반)",
        f"매수  {n(mk['buy_usdt'])} USDT · {n(mk['buy_n'])}건",
        f"매도  {n(mk['sell_usdt'])} USDT · {n(mk['sell_n'])}건",
        f"순{'매수' if mk_net >= 0 else '매도'}  <b>{signed(mk_net)}</b> USDT",
        f"{c.MIN_SELL:g}개+ 대량매도  <b>{r['big_sells']}건</b>",
        f"매도 최다 시간  {(REPORT_HOUR + peak_h) % 24:02d}:00~{(REPORT_HOUR + peak_h) % 24:02d}:59 ({n(peak_v)} USDT)",
        "",
        "🛡 <b>가격 방어</b> (방어 컨트랙트)",
        f"매수  {n(df['buy_usdt'])} USDT · {n(df['buy_n'])}건",
        f"매도  {n(df['sell_usdt'])} USDT · {n(df['sell_n'])}건",
        f"순매수  <b>{signed(df_net)}</b> USDT",
        cover_line,
        f"가격 기여  ≈ {impact:+.2f}%",
        "",
        "🏦 <b>MSR 금고</b>",
        f"USDT 입금  +{n(r['msr_in_sum'])} ({r['msr_in_wallets']}지갑 · {r['msr_in_n']}건)",
        f"USDT 출금  {('−' + n(r['msr_out_sum'])) if r['msr_out_sum'] else '0'}" + (f" (방어 컨트랙트로 {n(r['msr_to_def'])})" if r["msr_to_def"] else ""),
        f"잔고  {n(r['msr_usdt'])} USDT ({signed(msr_delta)}) · {n(r['msr_adao'])} {c.SYMBOL}",
        f"방어 컨트랙트 잔고  {n(r['def_usdt'])} USDT",
    ]
    if r["top"]:
        lines += ["", "🐋 <b>최대 매도 지갑 TOP3</b>"]
        for i, (v, a, ct) in enumerate(r["top"], 1):
            tag = " (컨트랙트)" if ct else ""
            lines.append(f"{i}. <a href=\"{c.EXPLORER}/address/{a}\">{c.short(a)}</a>{tag}  {n(v, 2)}개")
    lines += ["", f"💧 풀  {n(pool_a)} {c.SYMBOL} / {n(pool_u)} USDT"]
    return "\n".join(lines)


def make_report(start_ts=None, end_ts=None):
    if start_ts is None:
        start_ts, end_ts = latest_window()
    return render(build(start_ts, end_ts))


if __name__ == "__main__":
    text = make_report()
    if "--print" in sys.argv:
        print(text)
    else:
        c.require_telegram()
        ok = c.telegram(text)
        print(text)
        if not ok:
            raise SystemExit("❌ 텔레그램 전송 실패: TELEGRAM_CHAT_ID 와, 봇에게 먼저 메시지를 보냈는지 확인하세요.")
