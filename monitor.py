import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
TEAM_FILE = Path("team.json")
STATE_FILE = Path("state.json")
REPORT_FILE = Path("latest_report.json")

POS_LABELS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
STATUS_LABELS = {
    "a": "جاهز",
    "d": "مشكوك فيه",
    "i": "مصاب",
    "s": "موقوف",
    "u": "غير متاح",
}


def fetch_json(url: str) -> dict:
    req = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (FPL-Radar-Monitor/1.0)",
            "Accept": "application/json",
        },
    )
    with urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_json_safe(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def safe_float(val, default=0.0) -> float:
    try:
        if val is None or val == "":
            return default
        return float(val)
    except Exception:
        return default


def photo_url_for(code) -> str:
    if not code:
        return ""
    return f"https://resources.premierleague.com/premierleague/photos/players/110x140/p{code}.png"


def normalize_player(el: dict, teams_map: dict) -> dict:
    pos = int(el.get("element_type") or 3)
    status = str(el.get("status") or "a").lower()
    team_id = el.get("team")
    team_info = teams_map.get(team_id, {})
    ep_next = safe_float(el.get("ep_next"), 0.0)
    form = safe_float(el.get("form"), 0.0)
    price = round(safe_float(el.get("now_cost"), 0.0) / 10.0, 1)
    chance = el.get("chance_of_playing_next_round")
    chance_val = int(chance) if chance is not None else (100 if status == "a" else 0)

    return {
        "id": int(el.get("id") or 0),
        "code": el.get("code"),
        "name": str(el.get("web_name") or "").strip(),
        "pos": pos,
        "pos_label": POS_LABELS.get(pos, "MID"),
        "team_id": team_id,
        "team_short": str(team_info.get("short_name") or ""),
        "price": price,
        "ep_next": ep_next,
        "form": form,
        "chance": chance_val,
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "news": str(el.get("news") or "").strip(),
        "photo_url": photo_url_for(el.get("code")),
    }


def match_squad(elements: list[dict], teams_map: dict, requested_players: list) -> list[dict]:
    if not requested_players:
        return []

    by_id = {int(e["id"]): e for e in elements if e.get("id") is not None}
    by_name = {str(e.get("web_name") or "").strip().lower(): e for e in elements}

    squad = []
    seen_ids = set()
    for item in requested_players:
        matched = None
        if isinstance(item, dict):
            pid = item.get("id")
            pname = str(item.get("name") or "").strip().lower()
            if pid is not None and int(pid) in by_id:
                matched = by_id[int(pid)]
            elif pname in by_name:
                matched = by_name[pname]
        else:
            raw = str(item).strip()
            if raw.isdigit() and int(raw) in by_id:
                matched = by_id[int(raw)]
            else:
                matched = by_name.get(raw.lower())

        if matched:
            pid = int(matched["id"])
            if pid not in seen_ids:
                squad.append(normalize_player(matched, teams_map))
                seen_ids.add(pid)
        else:
            name_str = item.get("name") if isinstance(item, dict) else str(item)
            squad.append(
                {
                    "id": 0,
                    "code": None,
                    "name": name_str,
                    "pos": 3,
                    "pos_label": "MID",
                    "team_id": None,
                    "team_short": "",
                    "price": 0.0,
                    "ep_next": 0.0,
                    "form": 0.0,
                    "chance": 0,
                    "status": "u",
                    "status_label": "غير موجود",
                    "news": "لم يُطابق في بيانات FPL",
                    "photo_url": "",
                }
            )
    return squad


def build_ideal_xi(market_players: list[dict]) -> list[dict]:
    eligible = [
        p
        for p in market_players
        if p["status"] not in ("i", "s", "u") and p["chance"] >= 50
    ]
    eligible.sort(key=lambda x: (x["ep_next"], x["form"], -x["price"]), reverse=True)

    counts = {1: 0, 2: 0, 3: 0, 4: 0}
    caps = {1: 1, 2: 4, 3: 4, 4: 2}
    xi = []

    for p in eligible:
        pos = p["pos"]
        if counts.get(pos, 0) < caps.get(pos, 3) and len(xi) < 11:
            xi.append(p)
            counts[pos] = counts.get(pos, 0) + 1
    return xi


def build_decisions(squad: list[dict], market_top: list[dict], bank: float) -> tuple[list[dict], dict, dict]:
    owned_names = {p["name"].lower() for p in squad}
    candidates = [
        m
        for m in market_top
        if m["name"].lower() not in owned_names and m["status"] == "a"
    ]

    pool_for_cap = squad if squad else build_ideal_xi(market_top)
    avail_for_cap = sorted(
        [p for p in pool_for_cap if p["status"] == "a"],
        key=lambda x: (x["ep_next"], x["form"]),
        reverse=True,
    )
    fallback_cap = sorted(pool_for_cap, key=lambda x: x["ep_next"], reverse=True)
    cap = avail_for_cap[0] if avail_for_cap else (fallback_cap[0] if fallback_cap else {})
    vc = (
        avail_for_cap[1]
        if len(avail_for_cap) > 1
        else (fallback_cap[1] if len(fallback_cap) > 1 else cap)
    )

    decisions = []
    if squad:
        weak = sorted(
            [p for p in squad if p["status"] != "a" or p["ep_next"] < 3.5],
            key=lambda x: (x["status"] == "a", x["ep_next"]),
        )
        for p in weak[:4]:
            max_budget = round(p["price"] + bank, 1)
            alt = next(
                (c for c in candidates if c["pos"] == p["pos"] and c["price"] <= max_budget),
                None,
            ) or next((c for c in candidates if c["pos"] == p["pos"]), None)

            if alt:
                if p["status"] != "a":
                    reason = f"{p['status_label']}؛ {alt['name']} جاهز بـ xPts {alt['ep_next']:.1f}."
                else:
                    reason = f"xPts منخفض ({p['ep_next']:.1f}) مقابل {alt['ep_next']:.1f} لـ {alt['name']}."
                decisions.append(
                    {
                        "sell": p["name"],
                        "buy": alt["name"],
                        "reason": reason,
                        "budget_cap": max_budget,
                    }
                )
            else:
                decisions.append(
                    {
                        "sell": p["name"],
                        "buy": "احتفاظ",
                        "reason": f"لا يوجد بديل متاح ضمن £{max_budget:.1f}m حالياً.",
                        "budget_cap": max_budget,
                    }
                )

    if not decisions:
        for i, m in enumerate(market_top[:3], start=1):
            decisions.append(
                {
                    "sell": f"خيار السوق #{i}",
                    "buy": m["name"],
                    "reason": f"قيمة قوية حالياً (xPts {m['ep_next']:.1f} · £{m['price']:.1f}m · {m['team_short']}).",
                    "budget_cap": m["price"],
                }
            )

    return decisions, cap, vc


def send_telegram(text: str) -> None:
    token = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat_id:
        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")

    req = Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=20) as resp:
            resp.read()
    except Exception as exc:
        print(f"Telegram send error: {exc}")


def main() -> None:
    data = fetch_json(BOOTSTRAP_URL)
    elements = data.get("elements") or []
    teams = data.get("teams") or []
    teams_map = {int(t["id"]): t for t in teams if t.get("id") is not None}

    team_cfg = load_json_safe(TEAM_FILE, {"players": [], "bank_millions": 0.0})
    requested_players = team_cfg.get("players") or []
    bank = safe_float(team_cfg.get("bank_millions"), 0.0)

    squad = match_squad(elements, teams_map, requested_players)

    all_normalized = [normalize_player(el, teams_map) for el in elements]
    market_sorted = sorted(
        all_normalized,
        key=lambda x: (x["ep_next"], x["form"], x["chance"]),
        reverse=True,
    )
    market_top = market_sorted[:80]
    ideal_xi = build_ideal_xi(market_sorted)

    prev_state = load_json_safe(STATE_FILE, {"prices": {}, "statuses": {}})
    prev_prices = prev_state.get("prices") or {}
    prev_statuses = prev_state.get("statuses") or {}

    alerts = []
    watch_list = squad if squad else market_top[:20]

    new_prices = dict(prev_prices)
    new_statuses = dict(prev_statuses)

    for p in all_normalized:
        pid = str(p["id"])
        old_price = prev_prices.get(pid)
        old_status = prev_statuses.get(pid)

        if pid in {str(x["id"]) for x in watch_list if x["id"]}:
            if old_price is not None and safe_float(old_price) != p["price"]:
                alerts.append(f"تغير سعر {p['name']}: {old_price}m -> {p['price']}m")
            if old_status is not None and old_status != p["status"] and p["status"] != "a":
                alerts.append(f"حالة {p['name']}: {p['status_label']}" + (f" ({p['news']})" if p["news"] else ""))

        new_prices[pid] = p["price"]
        new_statuses[pid] = p["status"]

    decisions, cap, vc = build_decisions(squad, market_top, bank)
    now_iso = datetime.now(timezone.utc).isoformat()

    report = {
        "updated_at": now_iso,
        "bank_millions": bank,
        "alerts": alerts,
        "captain_tip": f"الكابتن المقترح: {cap.get('name', '-')} | النائب: {vc.get('name', '-')}",
        "squad": squad,
        "market_top": market_top,
        "decision_engine": {
            "ideal_xi": ideal_xi,
            "swap_calls": decisions,
            "captain_pick": cap,
            "vice_pick": vc,
        },
    }

    REPORT_FILE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    STATE_FILE.write_text(
        json.dumps({"prices": new_prices, "statuses": new_statuses}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    if alerts or not prev_prices:
        lines = ["رادار الفانتازي — تحديث جديد"]
        if alerts:
            lines.extend([f"• {a}" for a in alerts[:6]])
        lines.append(f"الكابتن: {cap.get('name', '-')} | النائب: {vc.get('name', '-')}")
        for d in decisions[:2]:
            lines.append(f"قرار: بيع {d['sell']} -> شراء {d['buy']} ({d['reason']})")
        send_telegram("\n".join(lines))


if __name__ == "__main__":
    main()
