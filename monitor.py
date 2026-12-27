import json
import os
import urllib.request
from datetime import datetime, timezone

BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
TEAM_FILE = "team.json"
STATE_FILE = "state.json"
REPORT_FILE = "latest_report.json"

POS_LABELS = {
    1: "GK",
    2: "DEF",
    3: "MID",
    4: "FWD",
}

STATUS_LABELS = {
    "a": "جاهز",
    "d": "مشكوك فيه",
    "i": "مصاب",
    "u": "غير متاح",
    "s": "موقوف",
    "n": "خارج القائمة",
}


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (FPL-Radar-Bot)",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_json_file(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json_file(path: str, data) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def build_player_record(p: dict, teams_map: dict) -> dict:
    team_id = p.get("team")
    team = teams_map.get(team_id, {})
    code = p.get("code")
    status = p.get("status", "a")

    try:
        price = round(float(p.get("now_cost", 0)) / 10.0, 1)
    except Exception:
        price = 0.0

    try:
        ep_next = float(p.get("ep_next") or p.get("form") or 0.0)
    except Exception:
        ep_next = 0.0

    try:
        form = float(p.get("form") or 0.0)
    except Exception:
        form = 0.0

    chance_raw = p.get("chance_of_playing_next_round")
    if chance_raw is None:
        chance = 0 if status in ("i", "u", "s") else 100
    else:
        chance = int(chance_raw)

    return {
        "id": p.get("id"),
        "code": code,
        "name": p.get("web_name") or p.get("second_name") or "",
        "pos": p.get("element_type"),
        "pos_label": POS_LABELS.get(p.get("element_type"), ""),
        "team_id": team_id,
        "team_short": team.get("short_name", ""),
        "price": price,
        "ep_next": ep_next,
        "form": form,
        "chance": chance,
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "news": p.get("news") or "",
        "photo_url": (
            f"https://resources.premierleague.com/premierleague/photos/players/110x140/p{code}.png"
            if code
            else ""
        ),
    }


def build_decision_engine(squad: list, market_top: list, bank_millions: float) -> dict:
    squad_ids = {p.get("id") for p in squad}
    candidates = [p for p in market_top if p.get("id") not in squad_ids]

    sell_target = (
        min(squad, key=lambda p: (float(p.get("ep_next", 0)), -float(p.get("price", 0))))
        if squad
        else None
    )

    buy_suggestions = []
    if sell_target:
        max_budget = round(float(bank_millions) + float(sell_target.get("price", 0)), 2)
        same_pos = [
            p
            for p in candidates
            if p.get("pos") == sell_target.get("pos")
            and float(p.get("price", 999)) <= max_budget
        ]
        same_pos.sort(key=lambda p: float(p.get("ep_next", 0)), reverse=True)
        for p in same_pos[:3]:
            buy_suggestions.append(
                {
                    "id": p.get("id"),
                    "name": p.get("name"),
                    "team_short": p.get("team_short"),
                    "price": p.get("price"),
                    "ep_next": p.get("ep_next"),
                    "reason": f"نفس المركز ({p.get('pos_label')}) وضمن الميزانية المتاحة (£{max_budget}m)",
                }
            )

    ranked = sorted(squad, key=lambda p: float(p.get("ep_next", 0)), reverse=True)
    captain = ranked[0] if len(ranked) > 0 else None
    vice = ranked[1] if len(ranked) > 1 else None

    return {
        "sell": (
            {
                "id": sell_target.get("id"),
                "name": sell_target.get("name"),
                "team_short": sell_target.get("team_short"),
                "price": sell_target.get("price"),
                "ep_next": sell_target.get("ep_next"),
                "reason": "الأقل تقييماً (ep_next) ضمن التشكيلة الحالية",
            }
            if sell_target
            else None
        ),
        "buy_alternatives": buy_suggestions,
        "captain": captain.get("name") if captain else None,
        "vice_captain": vice.get("name") if vice else None,
    }


def send_telegram_if_configured(message: str) -> None:
    token = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat_id or not message:
        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({"chat_id": chat_id, "text": message}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15):
            pass
    except Exception:
        pass


def main() -> None:
    bootstrap = fetch_json(BOOTSTRAP_URL)
    elements = bootstrap.get("elements", [])
    teams = bootstrap.get("teams", [])
    teams_map = {t.get("id"): t for t in teams}

    team_cfg = load_json_file(TEAM_FILE, {"bank_millions": 0.0, "player_ids": []})
    bank_millions = float(team_cfg.get("bank_millions", 0.0))
    player_ids = team_cfg.get("player_ids", [])

    elements_map = {e.get("id"): e for e in elements}

    squad = []
    for pid in player_ids:
        raw = elements_map.get(pid)
        if raw:
            squad.append(build_player_record(raw, teams_map))

    all_records = [build_player_record(e, teams_map) for e in elements]
    market_top = sorted(
        all_records,
        key=lambda p: (float(p.get("ep_next", 0)), float(p.get("form", 0))),
        reverse=True,
    )[:35]

    prev_state = load_json_file(STATE_FILE, {})
    prev_statuses = prev_state.get("statuses", {})
    current_statuses = {}
    alerts = []

    for p in squad:
        pid_str = str(p.get("id"))
        st = p.get("status")
        current_statuses[pid_str] = st
        if prev_statuses.get(pid_str) and prev_statuses.get(pid_str) != st and st != "a":
            alerts.append(f"{p.get('name')} ({p.get('team_short')}): {p.get('status_label')} - {p.get('news')}")

    ranked = sorted(squad, key=lambda p: float(p.get("ep_next", 0)), reverse=True)
    cap_name = ranked[0]["name"] if len(ranked) > 0 else "—"
    vice_name = ranked[1]["name"] if len(ranked) > 1 else "—"
    captain_tip = f"الكابتن المقترح: {cap_name} | النائب: {vice_name}"

    decision_engine = build_decision_engine(squad, market_top, bank_millions)

    now_iso = datetime.now(timezone.utc).isoformat()
    report = {
        "updated_at": now_iso,
        "bank_millions": bank_millions,
        "alerts": alerts,
        "captain_tip": captain_tip,
        "squad": squad,
        "market_top": market_top,
        "decision_engine": decision_engine,
    }

    save_json_file(REPORT_FILE, report)
    save_json_file(
        STATE_FILE,
        {
            "updated_at": now_iso,
            "statuses": current_statuses,
        },
    )

    if alerts:
        send_telegram_if_configured("FPL Radar Alerts:\n" + "\n".join(alerts))


if __name__ == "__main__":
    main()
