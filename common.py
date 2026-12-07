"""Shared config + helpers (Anubis RPC, Telegram, state)."""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request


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
USDT = env("USDT_ADDRESS", "0xdfb6a28bc6dc51fed17c27c880f2c66cdd040a3e").lower()
PAIR = env("PAIR_ADDRESS", "0xb49e0c3685d9c0a4e4fdf1f56cf567de77b73a0f").lower()
MSR = env("MSR_ADDRESS", "0x65cef30eae50ca5f6e26e8bfb85d0dc3f0deeb46").lower()
# Contract funded by MSR that actually buys/sells on the pair (price defense).
DEFENDER = env("DEFENDER_ADDRESS", "0x3cecf2d4543b0c5f7543d951218a10dc79eaeb45").lower()
SYMBOL = env("TOKEN_SYMBOL", "ADAO2")
DECIMALS = int(env("TOKEN_DECIMALS", "9"))
USDT_DECIMALS = int(env("USDT_DECIMALS", "6"))
MIN_SELL = float(env("MIN_SELL", "16"))
STATE_FILE = env("STATE_FILE", "state.json")
TG_TOKEN = env("TELEGRAM_BOT_TOKEN")
TG_CHAT = env("TELEGRAM_CHAT_ID")
DRY_RUN = env("DRY_RUN", "0") == "1" or not (TG_TOKEN and TG_CHAT)

# Token internals (implementation contract is unverified; found by probing and
# checked against real sells): sellFee = 0x41744dd4() / 0xaaf5eb68() (=100000)
SEL_SELL_FEE = env("SELL_FEE_SELECTOR", "0x41744dd4")
SEL_FEE_DENOM = env("FEE_DENOM_SELECTOR", "0xaaf5eb68")

# Addresses that move tokens as part of the token's tax mechanism (not real sellers).
EXCLUDE = {
    a.strip().lower()
    for a in env(
        "EXCLUDE_ADDRESSES",
        "0xea6791324dab986c21e1b70cc7e6db5bde0ba827,"  # token's internal LP/tax helper
        "0x3cbabf0271c2a0799b0a9b7f3db246033d43f036,"  # fee wallet
        "0x0000000000000000000000000000000000000000",
    ).split(",")
    if a.strip()
} | {PAIR, TOKEN}

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
SWAP_V2 = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"
MAX_LOG_RANGE = 5000  # RPC limit


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


_rpc_id = 0


def rpc(method, params, retries=5):
    global _rpc_id
    _rpc_id += 1
    body = json.dumps({"jsonrpc": "2.0", "id": _rpc_id, "method": method, "params": params}).encode()
    for i in range(retries):
        try:
            req = urllib.request.Request(RPC_URL, body, {"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.load(r)
            if "error" in d:
                raise RuntimeError(d["error"])
            return d["result"]
        except Exception as e:  # noqa: BLE001
            if i == retries - 1:
                raise
            log("rpc retry", method, e)
            time.sleep(2 * (i + 1))


def topic_addr(topic):
    return "0x" + topic[-40:].lower()


def pad(a):
    return "0x" + "0" * 24 + a.lower()[2:]


def block_number():
    return int(rpc("eth_blockNumber", []), 16)


def block_time(b):
    return int(rpc("eth_getBlockByNumber", [hex(b), False])["timestamp"], 16)


def block_at(ts):
    """First block with timestamp >= ts."""
    lo, hi = 1, block_number()
    while lo < hi:
        mid = (lo + hi) // 2
        if block_time(mid) < ts:
            lo = mid + 1
        else:
            hi = mid
    return lo


def get_fee(block="latest"):
    num = int(rpc("eth_call", [{"to": TOKEN, "data": SEL_SELL_FEE}, block]), 16)
    den = int(rpc("eth_call", [{"to": TOKEN, "data": SEL_FEE_DENOM}, block]), 16) or 100000
    return num, den


def reserves(block="latest"):
    """(ADAO2, USDT) reserves of the pair as floats (token0 = ADAO2)."""
    r = rpc("eth_call", [{"to": PAIR, "data": "0x0902f1ac"}, block])
    return int(r[2:66], 16) / 10**DECIMALS, int(r[66:130], 16) / 10**USDT_DECIMALS


def balance_of(token, holder, block="latest"):
    return int(rpc("eth_call", [{"to": token, "data": "0x70a08231" + pad(holder)[2:]}, block]), 16)


def pct(num, den):
    return f"{num * 100 / den:.3f}".rstrip("0").rstrip(".") + "%"


def fmt_amount(raw):
    v = raw / 10**DECIMALS
    return f"{v:,.4f}".rstrip("0").rstrip(".")


def is_contract(a):
    return rpc("eth_getCode", [a, "latest"]) not in ("0x", "0x0", None)


def short(a):
    return a[:6] + "…" + a[-4:]


def telegram(text):
    """Send a message. Returns True on success (or DRY_RUN)."""
    if DRY_RUN:
        log("[DRY_RUN telegram]\n" + text)
        return True
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    data = urllib.parse.urlencode(
        {"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"}
    ).encode()
    for i in range(4):
        try:
            with urllib.request.urlopen(url, data, timeout=20) as r:
                r.read()
            return True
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
                return False
        except Exception as e:  # noqa: BLE001
            log("telegram error", e)
        time.sleep(2 * (i + 1))
    return False


def require_telegram():
    """In CI, fail loudly (Korean message) if secrets are missing or wrong."""
    if env("REQUIRE_TELEGRAM", "0") != "1":
        return
    if not (TG_TOKEN and TG_CHAT):
        raise SystemExit(
            "❌ TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 가 등록되지 않았습니다. "
            "GitHub 저장소 Settings → Secrets and variables → Actions 에서 등록하세요."
        )
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{TG_TOKEN}/getMe", timeout=20) as r:
            r.read()
    except urllib.error.HTTPError as e:
        raise SystemExit(f"❌ 텔레그램 봇 토큰이 올바르지 않습니다 (HTTP {e.code}). TELEGRAM_BOT_TOKEN 을 확인하세요.")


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
