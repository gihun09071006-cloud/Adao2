#!/usr/bin/env python3
"""ADAO2 (Anubis Chain) monitor -> Telegram.

1) Large-sell alert: someone sells >= MIN_SELL ADAO2 on the DEX pair
   (amount sold, TXID, seller wallet).
2) Sell-fee alert: the token's dynamic sell fee changes.
3) Daily report at 00:00 KST covering the previous day 00:00~23:59 (see report.py).

Reads the chain directly over JSON-RPC; Python stdlib only.
"""
import datetime
import sys
import time
from collections import defaultdict

import common as c
import report

POLL_SECONDS = float(c.env("POLL_SECONDS", "4"))
RUN_SECONDS = float(c.env("RUN_SECONDS", "0"))  # 0 = run forever
MAX_CATCHUP_BLOCKS = int(c.env("MAX_CATCHUP_BLOCKS", "3600"))  # ~1 hour (1s blocks)
CHUNK = int(c.env("LOG_CHUNK", "500"))
DAILY_REPORT = c.env("DAILY_REPORT", "1") == "1"


def find_sells(from_block, to_block):
    """Return list of (tx_hash, seller_wallet, gross_raw_amount, block)."""
    logs = c.rpc(
        "eth_getLogs",
        [{"address": [c.TOKEN, c.PAIR], "topics": [[c.TRANSFER, c.SWAP_V2]],
          "fromBlock": hex(from_block), "toBlock": hex(to_block)}],
    )
    txs = defaultdict(lambda: {"transfers": [], "sell": False, "block": 0})
    for lg in logs:
        t = txs[lg["transactionHash"]]
        t["block"] = int(lg["blockNumber"], 16)
        src = lg["address"].lower()
        if src == c.PAIR and lg["topics"][0] == c.SWAP_V2:
            if int(lg["data"][2:66], 16) > 0:  # amount0In (token0 == ADAO2)
                t["sell"] = True
        elif src == c.TOKEN and lg["topics"][0] == c.TRANSFER and len(lg["topics"]) == 3:
            t["transfers"].append((c.topic_addr(lg["topics"][1]), c.topic_addr(lg["topics"][2]),
                                   int(lg["data"], 16)))

    out = []
    for h, t in txs.items():
        if not t["sell"]:
            continue
        to_pair = defaultdict(int)
        outgoing = defaultdict(int)
        for f, to, v in t["transfers"]:
            outgoing[f] += v
            if to == c.PAIR and f not in c.EXCLUDE:
                to_pair[f] += v
        signer = None
        for src in to_pair:
            gross = outgoing[src]  # amount sent incl. tax = what the seller actually sold
            if gross < c.MIN_SELL * 10**c.DECIMALS:
                continue
            if signer is None:
                tx = c.rpc("eth_getTransactionByHash", [h])
                signer = (tx or {}).get("from", src).lower()
            out.append((h, signer, gross, t["block"]))
    return out


def sell_message(h, wallet, gross, fee_txt):
    return (
        f"🚨 <b>{c.SYMBOL} 대량 매도 감지</b>\n\n"
        f"판매수량: <b>{c.fmt_amount(gross)} {c.SYMBOL}</b>\n"
        f"TXID: <a href=\"{c.EXPLORER}/tx/{h}\">{h}</a>\n"
        f"매도 지갑주소: <a href=\"{c.EXPLORER}/address/{wallet}\">{wallet}</a>\n\n"
        f"현재 판매수수료: {fee_txt}"
    )


def fee_message(old_num, old_den, num, den, note=""):
    old = old_num * 100 / old_den
    new = num * 100 / den
    arrow = "🔺" if new > old else "🔻"
    return (f"{arrow} <b>{c.SYMBOL} 판매수수료 변동</b>\n\n"
            f"{c.pct(old_num, old_den)} → <b>{c.pct(num, den)}</b> ({new - old:+.3g}%p)" + note)


def maybe_daily_report(st):
    """Send the 24h report once per day after REPORT_HOUR KST (catches up if we were offline)."""
    if not DAILY_REPORT:
        return
    start_ts, end_ts = report.latest_window()
    key = datetime.datetime.fromtimestamp(start_ts, report.KST).strftime("%Y-%m-%d")  # the day reported
    if st.get("last_report") == key:
        return
    if time.time() < end_ts + 60:  # give the chain a minute past the boundary
        return
    if time.time() - st.get("report_attempt", 0) < 300:
        return
    st["report_attempt"] = time.time()
    c.log("building daily report", key)
    text = report.make_report(start_ts, end_ts)
    if c.telegram(text):
        st["last_report"] = key
        c.log("daily report sent", key)


def main():
    c.require_telegram()
    st = c.load_state()
    latest = c.block_number()
    last = st.get("last_block")
    if last is None or latest - last > MAX_CATCHUP_BLOCKS:
        if last is not None:
            c.log(f"state is {latest - last} blocks old; skipping to recent blocks")
        last = latest - 30

    num, den = c.get_fee()
    if st.get("fee_num") is None:
        ok = c.telegram(
            f"✅ <b>{c.SYMBOL} 모니터 시작</b>\n\n"
            f"현재 판매수수료: <b>{c.pct(num, den)}</b>\n"
            f"대량매도 알림 기준: {c.MIN_SELL:g} {c.SYMBOL} 이상\n"
            f"일일 리포트: 매일 {report.REPORT_HOUR:02d}:00 (KST, 전날 하루치)"
        )
        if not ok:
            raise SystemExit("❌ 텔레그램 전송 실패: TELEGRAM_CHAT_ID 가 맞는지, 봇에게 먼저 아무 메시지나 보냈는지 확인하세요.")
    elif (st["fee_num"], st.get("fee_den", den)) != (num, den):
        c.telegram(fee_message(st["fee_num"], st.get("fee_den", den), num, den, "\n(모니터 교대 중 변경됨)"))
    st.update(fee_num=num, fee_den=den, last_block=last)
    c.save_state(st)
    c.log(f"start block={last} fee={c.pct(num, den)} min_sell={c.MIN_SELL} dry_run={c.DRY_RUN}")

    started = time.time()
    seen = set(st.get("seen", []))
    while RUN_SECONDS <= 0 or time.time() - started < RUN_SECONDS:
        try:
            num, den = c.get_fee()
            if (num, den) != (st["fee_num"], st["fee_den"]):
                c.telegram(fee_message(st["fee_num"], st["fee_den"], num, den))
                c.log("fee change", st["fee_num"], "->", num)
                st.update(fee_num=num, fee_den=den)

            latest = c.block_number()
            while st["last_block"] < latest:
                frm = st["last_block"] + 1
                to = min(latest, frm + CHUNK - 1)
                for h, wallet, gross, _blk in find_sells(frm, to):
                    if h in seen:
                        continue
                    seen.add(h)
                    c.log("big sell", h, wallet, c.fmt_amount(gross))
                    c.telegram(sell_message(h, wallet, gross, c.pct(st["fee_num"], st["fee_den"])))
                st["last_block"] = to
            st["seen"] = list(seen)[-300:]
            seen = set(st["seen"])
            c.save_state(st)

            maybe_daily_report(st)
            c.save_state(st)
        except Exception as e:  # noqa: BLE001
            c.log("loop error", repr(e))
            time.sleep(10)
        time.sleep(POLL_SECONDS)
    c.log("RUN_SECONDS reached, exiting")


def selftest(n_blocks):
    num, den = c.get_fee()
    print("current sell fee:", c.pct(num, den))
    latest = c.block_number()
    b = latest - n_blocks
    while b < latest:
        for h, w, g, _ in find_sells(b + 1, min(latest, b + CHUNK)):
            print(sell_message(h, w, g, c.pct(num, den)), "\n---")
        b += CHUNK


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        c.DRY_RUN = True
        selftest(int(sys.argv[2]) if len(sys.argv) > 2 else 3000)
    else:
        main()
