import json
import os
import urllib.request

FPL_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
STATE_FILE = "state.json"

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

def send_telegram(text):
    token = os.environ.get("TG_BOT_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if not token or not chat_id:
        print("Missing Telegram env vars.")
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20):
        pass

def main():
    team = load_json("team.json", {"players": [], "bank_millions": 0})
    watched = {name.lower() for name in team.get("players", [])}
    prev_state = load_json(STATE_FILE, {})

    data = fetch_fpl_data()
    elements = data.get("elements", [])

    current_state = {}
    alerts = []

    for p in elements:
        name = p.get("web_name", "")
        key = str(p.get("id"))
        status = p.get("status")          # a, d, i, s, u
        news = (p.get("news") or "").strip()
        price = p.get("now_cost", 0) / 10.0
        net_transfers = p.get("transfers_in_event", 0) - p.get("transfers_out_event", 0)

        current_state[key] = {
            "name": name,
            "status": status,
            "news": news,
            "price": price,
            "net_transfers": net_transfers
        }

        is_mine = name.lower() in watched
        old = prev_state.get(key)

        if old:
            if is_mine and (old["status"] != status or old["news"] != news):
                alerts.append(f"⚠️ حالة لاعبك {name}: ({status}) - {news or 'تحديث'}")
            if is_mine and old["price"] != price:
                alerts.append(f"💷 تغير سعر {name}: {old['price']}m -> {price}m")
            if abs(net_transfers) >= 150000 and abs(old["net_transfers"] - net_transfers) >= 75000:
                direction = "شراء مكثف" if net_transfers > 0 else "بيع مكثف"
                alerts.append(f"📊 {direction} على {name}: صافي {net_transfers:+d}")

    save_json(STATE_FILE, current_state)

    if alerts:
        msg = "⚡ رادار الفانتازي (تغييرات جديدة):\n\n" + "\n".join(alerts[:15])
        send_telegram(msg)
        print("Sent alerts:", len(alerts))
    else:
        print("No significant changes.")

if __name__ == "__main__":
    main()
