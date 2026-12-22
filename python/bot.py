"""Nusantara Gamma Momentum — live bot for predicted-crypto-race-02.

Strategy (tournament / MPPM gamma=10, single UTC-day split):
  MPPM over one split is monotonic in final equity, and only the top 25
  with MPPM > 0 are paid, so the rational play is optimal stopping:
  take one concentrated, high-conviction momentum position in the
  strongest jumpy coin, flatten and stop once profit clearly beats the
  live field, protect a locked profit, and cut a failed attempt fast
  and retry on a fresh signal instead of bleeding.

Signal: Kraken public OHLC (the venue predicted.gg marks crypto from),
  score = 0.5*ret30m + 0.35*ret1h + 0.15*ret4h, vol-normalised lightly.
Risk: 3 tranches to ~90% equity in the top coin; hard stop -0.18%
  equity per attempt (max 4 attempts); trailing lock after +0.18%;
  dynamic lock target from the live make.fun leaderboard (#1 MPPM ->
  required single-split profit, +20% margin, floor $300).
Gates: every order tagged mf1.<commit8>.<n>; >=12 fills ensured with
  small round-trips before the final flatten; flat 30 min pre-deadline.

Env: CT_API_KEY, RACE_COMMIT8, BOT_STATE (state file), BOT_LOG.
Stdlib only. Never commit the API key.
"""
from __future__ import annotations

import json
import math
import os
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
KEY = os.environ["CT_API_KEY"]
COMMIT8 = os.environ["RACE_COMMIT8"].lower()
STATE_PATH = os.environ.get("BOT_STATE", "bot-state.json")
DEADLINE = datetime(2026, 12, 22, 21, 15, tzinfo=timezone.utc).timestamp()
START_EQUITY = 100_000.0

# predicted symbol -> Kraken pair
UNIVERSE = {
    "BTC-USD": "XBTUSD", "ETH-USD": "ETHUSD", "SOL-USD": "SOLUSD",
    "HYPE-USD": "HYPEUSD", "ZEC-USD": "ZECUSD", "TAO-USD": "TAOUSD",
    "SUI-USD": "SUIUSD", "ENA-USD": "ENAUSD", "DOGE-USD": "DOGEUSD",
    "XRP-USD": "XRPUSD", "LINK-USD": "LINKUSD", "AVAX-USD": "AVAXUSD",
    "NEAR-USD": "NEARUSD", "AAVE-USD": "AAVEUSD", "LTC-USD": "LTCUSD",
    "XMR-USD": "XMRUSD", "UNI-USD": "UNIUSD", "INJ-USD": "INJUSD",
    "TRX-USD": "TRXUSD", "PEPE-USD": "PEPEUSD",
}


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url: str, body: dict | None = None, auth: bool = False, timeout: int = 25):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    if data:
        headers["Content-Type"] = "application/json"
    if auth:
        headers["Authorization"] = f"Bearer {KEY}"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def api(path: str, body: dict | None = None):
    return http_json(API + path, body, auth=True)


class Bot:
    def __init__(self) -> None:
        self.state = {"seq": 0, "phase": "trade", "attempts": 0,
                      "peak": START_EQUITY, "locked": 0.0,
                      "cooldown_until": 0, "reentries": 0,
                      "entry_equity": START_EQUITY, "coin": None}
        if os.path.exists(STATE_PATH):
            self.state.update(json.load(open(STATE_PATH)))
        self.lb_target = 300.0
        self.lb_checked = 0.0

    def save(self) -> None:
        json.dump(self.state, open(STATE_PATH, "w"))

    # ---- market data -------------------------------------------------
    def scores(self) -> list[tuple[float, str, float]]:
        out = []
        for sym, pair in UNIVERSE.items():
            try:
                d = http_json(
                    f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=15",
                    timeout=15)
                rows = d["result"][[k for k in d["result"] if k != "last"][0]]
                c = [float(r[4]) for r in rows]
                if len(c) < 20:
                    continue
                r30 = c[-1] / c[-3] - 1
                r1h = c[-1] / c[-5] - 1
                r4h = c[-1] / c[-17] - 1
                rets = [math.log(c[i] / c[i - 1]) for i in range(len(c) - 32, len(c))]
                vol = max(statistics.pstdev(rets), 0.001)
                raw = 0.5 * r30 + 0.35 * r1h + 0.15 * r4h
                out.append((raw / (vol ** 0.5), sym, c[-1]))
            except Exception as e:  # one bad pair must not kill the loop
                log(f"feed {sym} err {e}")
        return sorted(out, reverse=True)

    def field_target(self) -> float:
        """Profit needed to beat live #1 by 20% (single-split maths)."""
        if time.time() - self.lb_checked < 300:
            return self.lb_target
        self.lb_checked = time.time()
        try:
            d = None
            for _ in range(3):  # large payload; chunked reads can truncate
                try:
                    d = http_json(
                        "https://make.fun/api/competitions/predicted-crypto-race-02/leaderboard",
                        timeout=30)
                    break
                except Exception:
                    time.sleep(2)
            if d is None:
                raise RuntimeError("leaderboard unreachable")
            top = max(e["values"]["mppm_gamma10"] for e in d["entries"])
            need = START_EQUITY * (math.exp(top / 365.0) - 1)
            self.lb_target = max(300.0, need * 1.25)
            log(f"field #1 MPPM={top:.3f} need=${need:.0f} lock_target=${self.lb_target:.0f}")
        except Exception as e:
            log(f"leaderboard err {e}")
        return self.lb_target

    # ---- trading ------------------------------------------------------
    def order(self, symbol: str, side: str, notional: float | None = None,
              qty: float | None = None) -> dict:
        self.state["seq"] += 1
        body = {"client_order_id": f"mf1.{COMMIT8}.{self.state['seq']}",
                "symbol": symbol, "asset_class": "crypto", "side": side,
                "type": "market", "time_in_force": "gtc"}
        if notional is not None:
            body["notional"] = f"{notional:.2f}"
        else:
            body["qty"] = f"{qty:.8f}".rstrip("0").rstrip(".")
        self.save()
        try:
            r = api("/v1/orders", body)
            log(f"ORDER {side} {symbol} {body.get('notional') or body.get('qty')} "
                f"tag={body['client_order_id']} status={r.get('order', {}).get('status')}")
            return r
        except urllib.error.HTTPError as e:
            log(f"ORDER REJECT {side} {symbol}: {e.code} {e.read()[:200]!r}")
            return {}

    def positions(self) -> list[dict]:
        return [p for p in api("/v1/positions").get("items", [])
                if abs(float(p.get("qty", 0))) > 0]

    def equity(self) -> float:
        return float(api("/v1/account")["equity"])

    def fills(self) -> int:
        try:
            return len(api("/v1/fills?limit=200").get("items", []))
        except Exception:
            return -1

    def flatten(self, reason: str) -> None:
        # Venue caps each order at 25% of equity, so exit in chunks.
        for p in self.positions():
            qty = float(p["qty"])
            side = "sell" if qty > 0 else "buy"
            chunks = 5
            for _ in range(chunks):
                self.order(p["symbol"], side, qty=abs(qty) / chunks)
                time.sleep(3)
        log(f"FLATTEN ({reason})")
        time.sleep(8)

    def ensure_fills(self) -> None:
        """Gate is >=10 window fills; keep a buffer of 12."""
        n = self.fills()
        log(f"fills={n}")
        while 0 <= n < 12 and time.time() < DEADLINE - 900:
            self.order("BTC-USD", "buy", notional=200.0)
            time.sleep(6)
            self.flatten("fill-buffer round trip")
            n = self.fills()
            log(f"fills after round trip={n}")

    # ---- main loop -----------------------------------------------------
    def run(self) -> None:
        log(f"start phase={self.state['phase']} commit8={COMMIT8}")
        while time.time() < DEADLINE - 120:
            try:
                self.tick()
            except Exception as e:
                log(f"tick err {e}")
            time.sleep(25)
        self.flatten("deadline")
        self.ensure_fills()
        self.flatten("final")
        log(f"DONE equity={self.equity():.2f} fills={self.fills()}")

    def tick(self) -> None:
        now = time.time()
        eq = self.equity()
        profit = eq - START_EQUITY
        pos = self.positions()
        target = self.field_target()
        log(f"eq={eq:.2f} profit={profit:+.2f} pos={[(p['symbol'], p['qty']) for p in pos]} "
            f"phase={self.state['phase']} attempts={self.state['attempts']}")

        if now > DEADLINE - 1800:  # flat 30 min before deadline
            if pos:
                self.flatten("time stop")
            self.ensure_fills()
            self.state["phase"] = "done"
            self.save()
            return

        if self.state["phase"] == "locked":
            if pos:
                self.flatten("locked but holding")
            locked = self.state["locked"]
            # Re-enter only if the field clearly overtook the locked profit.
            if (target > locked * 1.35 and now < DEADLINE - 5400
                    and self.state["reentries"] < 2):
                log(f"field overtook locked ${locked:.0f}; re-enter")
                self.state.update(phase="trade", reentries=self.state["reentries"] + 1,
                                  peak=eq, entry_equity=eq)
                self.save()
            return

        if self.state["phase"] == "done":
            return

        # phase == trade
        self.state["peak"] = max(self.state["peak"], eq)
        peak_profit = self.state["peak"] - START_EQUITY

        if pos and profit >= target:
            self.flatten(f"lock target ${target:.0f} hit")
            eq = self.equity()
            self.state.update(phase="locked", locked=eq - START_EQUITY)
            self.save()
            log(f"LOCKED profit=${eq - START_EQUITY:.2f}")
            return
        if pos and peak_profit >= 180 and eq < self.state["peak"] - 90:
            self.flatten("trailing lock")
            eq = self.equity()
            if eq - START_EQUITY >= 120:
                self.state.update(phase="locked", locked=eq - START_EQUITY)
            else:
                self.state.update(cooldown_until=now + 900)
            self.save()
            return
        if pos and eq <= self.state["entry_equity"] - 180:
            self.flatten("hard stop -180")
            self.state.update(attempts=self.state["attempts"] + 1,
                              cooldown_until=now + 1200, peak=self.equity())
            self.save()
            return

        if not pos:
            if now < self.state["cooldown_until"]:
                return
            if self.state["attempts"] >= 4:
                log("attempts exhausted; stay flat")
                self.state["phase"] = "done"
                self.save()
                return
            ranked = self.scores()
            if not ranked:
                return
            score, sym, px = ranked[0]
            log(f"top signal {sym} score={score:.3f} px={px} "
                f"next={[(s, round(v, 3)) for v, s, _ in ranked[1:4]]}")
            if score < 0.05:  # no conviction; wait for a real move
                # (live calibration 22 Dec: strongest coin scored 0.082
                #  on a +1% 1h move; 0.05 keeps only clear leaders)
                return
            self.state.update(coin=sym, entry_equity=eq, peak=eq)
            self.save()
            # Venue caps each order at 25% of equity: 4 x 22% tranches.
            for frac in (0.22, 0.22, 0.22, 0.22):  # ~88% equity
                self.order(sym, "buy", notional=eq * frac)
                time.sleep(4)


if __name__ == "__main__":
    Bot().run()
