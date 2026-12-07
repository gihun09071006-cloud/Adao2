#!/usr/bin/env python3
"""ADAO2 (Anubis Chain) monitor -> Telegram.

1) Large-sell alert: someone sells >= MIN_SELL ADAO2 on the DEX pair.
   Message: amount sold, TXID, seller wallet.
2) Sell-fee alert: the token's dynamic sell fee changes.

Reads the chain directly over JSON-RPC (no third-party API), Python stdlib only.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict


def _load_dotenv(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")):
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


_load_dotenv()


def env(name, default=None):
    v = os.environ.get(name)
    return v if v not in (None, "") else default


RPC_URL = env("RPC_URL", "https://rpc.anubispace.org")
EXPLORER = env("EXPLORER_URL", "https://browser.anubispace.org").rstrip("/")
TOKEN = env("TOKEN_ADDRESS", "0x7a242e5815c9b406dab597388f33c83bb0caa79e").lower()
PAIR = env("PAIR_ADDRESS", "0xb49e0c3685d9c0a4e4fdf1f56cf567de77b73a0f").lower()
SYMBOL = env("TOKEN_SYMBOL", "ADAO2")
DECIMALS = int(env("TOKEN_DECIMALS", "9"))
MIN_SELL = float(env("MIN_SELL", "15"))
POLL_SECONDS = float(env("POLL_SECONDS", "4"))
RUN_SECONDS = float(env("RUN_SECONDS", "0"))  # 0 = run forever
MAX_CATCHUP_BLOCKS = int(env("MAX_CATCHUP_BLOCKS", "3600"))  # ~1 hour (1s blocks)
CHUNK = int(env("LOG_CHUNK", "500"))
STATE_FILE = env("STATE_FILE", "state.json")
TG_TOKEN = env("TELEGRAM_BOT_TOKEN")
TG_CHAT = env("TELEGRAM_CHAT_ID")
DRY_RUN = env("DRY_RUN", "0") == "1" or not (TG_TOKEN and TG_CHAT)

# Token contract internals (implementation is unverified; found by probing):
#   0x41744dd4() -> sell fee numerator, 0xaaf5eb68() -> fee denominator (100000)
#   Verified against real sells: fee 25000/100000 = 25% matches on-chain tax.
SEL_SELL_FEE = env("SELL_FEE_SELECTOR", "0x41744dd4")
SEL_FEE_DENOM = env("FEE_DENOM_SELECTOR", "0xaaf5eb68")

# Addresses that move tokens into the pair as part of the tax mechanism, not sellers.
EXCLUDE = {
    a.strip().lower()
    for a in env(
        "EXCLUDE_ADDRESSES",
        "0xea6791324dab986c21e1b70cc7e6db5bde0ba827,"  # token's internal LP helper
        "0x3cbabf0271c2a0799b0a9b7f3db246033d43f036,"  # fee wallet
        "0x0000000000000000000000000000000000000000",
    ).split(",")
    if a.strip()
}
EXCLUDE |= {PAIR, TOKEN}

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
SWAP_V2 = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


_rpc_id = 0


def rpc(method, params, retries=4):
    global _rpc_id
    _rpc_id += 1
    body = json.dumps({"jsonrpc": "2.0", "id": _rpc_id, "method": method, "params": params}).encode()
    for i in range(retries):
        try:
            req = urllib.request.Request(RPC_URL, body, {"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.load(r)
            if "error" in d:
                raise RuntimeError(d["error"])
            return d["result"]
        except Exception as e:  # noqa: BLE001
            if i == retries - 1:
                raise
            log("rpc retry", method, e)
            time.sleep(2 * (i + 1))


def addr(topic):
    return "0x" + topic[-40:].lower()


def fmt_amount(raw):
    v = raw / 10**DECIMALS
    return f"{v:,.4f}".rstrip("0").rstrip(".")


def get_fee():
    num = int(rpc("eth_call", [{"to": TOKEN, "data": SEL_SELL_FEE}, "latest"]), 16)
    den = int(rpc("eth_call", [{"to": TOKEN, "data": SEL_FEE_DENOM}, "latest"]), 16) or 100000
    return num, den


def pct(num, den):
    return f"{num * 100 / den:.3f}".rstrip("0").rstrip(".") + "%"


def telegram(text):
    if DRY_RUN:
        log("[DRY_RUN telegram]\n" + text)
        return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    data = urllib.parse.urlencode(
        {"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"}
    ).encode()
    for i in range(4):
        try:
            with urllib.request.urlopen(url, data, timeout=20) as r:
                r.read()
            return
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            log("telegram error", e.code, body)
            if e.code == 429:
                try:
                    time.sleep(json.loads(body)["parameters"]["retry_after"] + 1)
                    continue
                except Exception:  # noqa: BLE001
                    pass
            if 400 <= e.code < 500:
                return
        except Exception as e:  # noqa: BLE001
            log("telegram error", e)
        time.sleep(2 * (i + 1))


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(st):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATE_FILE)


def find_sells(from_block, to_block):
    """Return list of (tx_hash, seller_wallet, gross_raw_amount, block)."""
    logs = rpc(
        "eth_getLogs",
        [{"address": [TOKEN, PAIR], "topics": [[TRANSFER, SWAP_V2]],
          "fromBlock": hex(from_block), "toBlock": hex(to_block)}],
    )
    txs = defaultdict(lambda: {"transfers": [], "sell": False, "block": 0})
    for lg in logs:
        t = txs[lg["transactionHash"]]
        t["block"] = int(lg["blockNumber"], 16)
        src = lg["address"].lower()
        if src == PAIR and lg["topics"][0] == SWAP_V2:
            data = lg["data"][2:]
            amount0_in = int(data[0:64], 16)  # token0 == ADAO2
            if amount0_in > 0:
                t["sell"] = True
        elif src == TOKEN and lg["topics"][0] == TRANSFER and len(lg["topics"]) == 3:
            t["transfers"].append((addr(lg["topics"][1]), addr(lg["topics"][2]), int(lg["data"], 16)))

    out = []
    for h, t in txs.items():
        if not t["sell"]:
            continue
        to_pair = defaultdict(int)
        outgoing = defaultdict(int)
        for f, to, v in t["transfers"]:
            outgoing[f] += v
            if to == PAIR and f not in EXCLUDE:
                to_pair[f] += v
        if not to_pair:
            continue
        signer = None
        for src in to_pair:
            gross = outgoing[src]  # amount sent incl. tax (what the seller actually sold)
            if gross < MIN_SELL * 10**DECIMALS:
                continue
            if signer is None:
                tx = rpc("eth_getTransactionByHash", [h])
                signer = (tx or {}).get("from", src).lower()
            out.append((h, signer, gross, t["block"]))
    return out


def sell_message(h, wallet, gross, fee_txt):
    return (
        f"🚨 <b>{SYMBOL} 대량 매도 감지</b>\n\n"
        f"판매수량: <b>{fmt_amount(gross)} {SYMBOL}</b>\n"
        f"TXID: <a href=\"{EXPLORER}/tx/{h}\">{h}</a>\n"
        f"매도 지갑주소: <a href=\"{EXPLORER}/address/{wallet}\">{wallet}</a>\n\n"
        f"현재 판매수수료: {fee_txt}"
    )


def main():
    st = load_state()
    latest = int(rpc("eth_blockNumber", []), 16)
    last = st.get("last_block")
    if last is None or latest - last > MAX_CATCHUP_BLOCKS:
        if last is not None:
            log(f"state is {latest - last} blocks old; skipping to recent blocks")
        last = latest - 30

    num, den = get_fee()
    if st.get("fee_num") is None:
        telegram(f"✅ <b>{SYMBOL} 모니터 시작</b>\n현재 판매수수료: <b>{pct(num, den)}</b>\n"
                 f"알림 기준: {MIN_SELL:g} {SYMBOL} 이상 매도")
    elif (st["fee_num"], st.get("fee_den", den)) != (num, den):
        old = st["fee_num"] * 100 / st.get("fee_den", den)
        new = num * 100 / den
        arrow = "🔺" if new > old else "🔻"
        telegram(f"{arrow} <b>{SYMBOL} 판매수수료 변동</b>\n\n"
                 f"{pct(st['fee_num'], st.get('fee_den', den))} → <b>{pct(num, den)}</b> "
                 f"({new - old:+.3g}%p)\n(모니터가 꺼져있던 동안 변경됨)")
    st.update(fee_num=num, fee_den=den, last_block=last)
    save_state(st)
    log(f"start block={last} fee={pct(num, den)} min_sell={MIN_SELL} dry_run={DRY_RUN}")

    started = time.time()
    seen = set(st.get("seen", []))
    while RUN_SECONDS <= 0 or time.time() - started < RUN_SECONDS:
        try:
            # --- fee check ---
            num, den = get_fee()
            if (num, den) != (st["fee_num"], st["fee_den"]):
                old = st["fee_num"] * 100 / st["fee_den"]
                new = num * 100 / den
                arrow = "🔺" if new > old else "🔻"
                telegram(f"{arrow} <b>{SYMBOL} 판매수수료 변동</b>\n\n"
                         f"{pct(st['fee_num'], st['fee_den'])} → <b>{pct(num, den)}</b> ({new - old:+.3g}%p)")
                log("fee change", st["fee_num"], "->", num)
                st.update(fee_num=num, fee_den=den)

            # --- sells ---
            latest = int(rpc("eth_blockNumber", []), 16)
            while st["last_block"] < latest:
                frm = st["last_block"] + 1
                to = min(latest, frm + CHUNK - 1)
                for h, wallet, gross, blk in find_sells(frm, to):
                    if h in seen:
                        continue
                    seen.add(h)
                    log("big sell", h, wallet, fmt_amount(gross))
                    telegram(sell_message(h, wallet, gross, pct(st["fee_num"], st["fee_den"])))
                st["last_block"] = to
            st["seen"] = list(seen)[-200:]
            seen = set(st["seen"])
            save_state(st)
        except Exception as e:  # noqa: BLE001
            log("loop error", repr(e))
            time.sleep(10)
        time.sleep(POLL_SECONDS)
    log("RUN_SECONDS reached, exiting")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        # quick self-test: scan the last N blocks and print what would be sent
        os.environ["DRY_RUN"] = "1"
        DRY_RUN = True
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 3000
        latest = int(rpc("eth_blockNumber", []), 16)
        num, den = get_fee()
        print("current sell fee:", pct(num, den))
        b = latest - n
        while b < latest:
            for h, w, g, blk in find_sells(b + 1, min(latest, b + CHUNK)):
                print(sell_message(h, w, g, pct(num, den)), "\n---")
            b += CHUNK
        sys.exit(0)
    main()
