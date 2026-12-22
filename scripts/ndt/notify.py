"""Phone alerts for new tickets, halts and the end-of-day summary.

Two channels, both free:
- ntfy (https://ntfy.sh): no account. Install the ntfy app, subscribe to your topic, done.
  Anyone who knows a topic name can read it, so `alerts --setup` makes a long random one.
  Alerts carry only ticket details (stock, side, prices), never account data.
- Telegram: create a bot with @BotFather, then put its token and your chat id in config.json.
  The token stays in your config file; never paste it into a chat.

Alerts are a convenience: if one fails, nothing else stops.
"""
from __future__ import annotations

import json
import secrets
import urllib.parse
import urllib.request


def configured(cfg: dict) -> list[str]:
    a = cfg.get("alerts", {})
    out = []
    if a.get("ntfy_topic"):
        out.append("ntfy")
    if a.get("telegram_bot_token") and a.get("telegram_chat_id"):
        out.append("telegram")
    return out


def new_topic() -> str:
    return "ndt-" + secrets.token_urlsafe(18).replace("_", "x").replace("-", "y")


def _post(url: str, body: bytes, headers: dict, opener=None, timeout: float = 10.0) -> None:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with (opener or urllib.request.urlopen)(req, timeout=timeout) as resp:
        resp.read()


def send(cfg: dict, title: str, message: str, priority: str = "default", tags: str = "",
         opener=None) -> list[tuple[str, bool, str]]:
    """Send to every configured channel. Returns [(channel, ok, error)]."""
    a = cfg.get("alerts", {})
    results = []
    if a.get("ntfy_topic"):
        server = str(a.get("ntfy_server") or "https://ntfy.sh").rstrip("/")
        headers = {"Title": title.encode("ascii", "replace").decode(), "Priority": priority,
                   "User-Agent": "nse-day-trader"}
        if tags:
            headers["Tags"] = tags
        try:
            _post(f"{server}/{urllib.parse.quote(a['ntfy_topic'])}", message.encode("utf-8"), headers, opener)
            results.append(("ntfy", True, ""))
        except Exception as exc:  # network errors vary
            results.append(("ntfy", False, str(exc)))
    if a.get("telegram_bot_token") and a.get("telegram_chat_id"):
        url = f"https://api.telegram.org/bot{a['telegram_bot_token']}/sendMessage"
        body = json.dumps({"chat_id": a["telegram_chat_id"], "text": f"{title}\n{message}"}).encode("utf-8")
        try:
            _post(url, body, {"Content-Type": "application/json"}, opener)
            results.append(("telegram", True, ""))
        except Exception as exc:
            results.append(("telegram", False, str(exc).replace(str(a["telegram_bot_token"]), "<token>")))
    return results


def ticket_alert(cand: dict, passed: bool) -> tuple[str, str]:
    side = "BUY" if cand["side"] == "long" else "SELL short"
    if cand.get("entry_mode") == "stop":
        how = f"STOP order {side} {cand['qty']} @ {cand['trigger']:.2f}"
    else:
        how = f"{side} {cand['qty']} at market (~{cand['est_entry']:.2f})"
    title = f"{'PASS' if passed else 'BLOCK'} #{cand['id']} {cand['symbol']} {cand['side']}"
    body = (f"{how}, stop {cand['stop']:.2f}" + (f", target {cand['target']:.2f}" if cand.get("target") else "") +
            f". Risk Rs {cand['risk_rs']:.0f}, costs Rs {cand['est_cost']:.0f}. {cand['label']} [{cand['verdict']}]. "
            f"Expires {str(cand.get('expires_at', ''))[11:16]} IST. Check the ticket before acting.")
    return title, body
