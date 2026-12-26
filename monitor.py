import json
import os
import urllib.request
from datetime import datetime, timezone

FPL_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
STATE_FILE = "state.json"
REPORT_FILE = "latest_report.json"

POS_LABELS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
STATUS_LABELS = {
    "a": "جاهز",
    "d": "مشكوك فيه",
    "i": "مصاب",
    "s": "موقوف",
    "u": "غير متاح",
}


def fetch_fpl_data():
    req = urllib.request.Request(FPL_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def pick_best_replacements(elements, owned_names, target_pos, max_price):
    candidates = []
    for p in elements:
        name = p.get("web_name", "")
        if name.lower() in owned_names:
            continue
        if p.get("element_type") != target_pos:
            continue
        if p.get("status") != "a":
            continue
        price = p.get("now_cost", 0) / 10.0
        if price > max_price:
            continue
        form = float(p.get("form") or 0.0)
        ep_next = float(p.get("ep_next") or 0.0)
        score = ep_next * 1.5 + form
        candidates.append((score, name, price, form, ep_next))
    candidates.sort(reverse=True)
    return candidates[:3]


def send_telegram(text):
    token = os.environ.get("TG_BOT_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if not token or not chat_id:
        print("Missing Telegram env vars.")
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            print("TG response:", resp.read().decode("utf-8"))
    except Exception as e:
        print("TG error:", e)


def main():
    team = load_json("team.json", {"players": [], "bank_millions": 0})
    bank = float(team.get("bank_millions", 0))
    watched = {name.lower() for name in team.get("players", [])}
    prev_state = load_json(STATE_FILE, {})

    data = fetch_fpl_data()
    elements = data.get("elements", [])

    current_state = {}
    alerts = []
    my_players_info = []
    flagged_players = []
    squad_cards = []

    for p in elements:
        name = p.get("web_name", "")
        key = str(p.get("id"))
        code = p.get("code")
        status = p.get("status")
        news = (p.get("news") or "").strip()
        price = p.get("now_cost", 0) / 10.0
        pos = p.get("element_type")
        form = float(p.get("form") or 0.0)
        ep_next = float(p.get("ep_next") or 0.0)
        net_transfers = p.get("transfers_in_event", 0) - p.get("transfers_out_event", 0)

        current_state[key] = {
            "name": name,
            "status": status,
            "news": news,
            "price": price,
            "net_transfers": net_transfers,
        }

        is_mine = name.lower() in watched
        if is_mine:
            my_players_info.append((ep_next + form * 0.5, name, status))
                        if status in ("i", "s", "u") or (status == "d" and news):
                flagged_players.append((name, status, news, price, pos))
                            
                
