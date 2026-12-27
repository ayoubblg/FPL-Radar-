import json
import os
from datetime import datetime, timezone
import requests

BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FIXTURES_URL = "https://fantasy.premierleague.com/api/fixtures/"

POS_LABELS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
STATUS_LABELS = {
    "a": "جاهز",
    "d": "مشكوك فيه",
    "i": "مصاب",
    "s": "موقوف",
    "u": "غير متاح",
    "n": "خارج القائمة",
}


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def fetch_bootstrap():
    r = requests.get(BOOTSTRAP_URL, timeout=25)
    r.raise_for_status()
    return r.json()


def fetch_next_fixtures_map(next_event_id, teams_by_id):
    if not next_event_id:
        return {}
    r = requests.get(f"{FIXTURES_URL}?event={next_event_id}", timeout=25)
    r.raise_for_status()
    fixtures = r.json()

    fmap = {}
    for fx in fixtures:
        th = fx.get("team_h")
        ta = fx.get("team_a")
        dh = int(fx.get("team_h_difficulty") or 3)
        da = int(fx.get("team_a_difficulty") or 3)

        if th in teams_by_id:
            opp_a = teams_by_id.get(ta, {}).get("short_name", "—")
            entry_h = {"opp": opp_a, "home": True, "fdr": dh, "label": f"{opp_a} (H)"}
            if th not in fmap:
                fmap[th] = entry_h
            else:
                fmap[th]["label"] += f" + {opp_a} (H)"
                fmap[th]["fdr"] = round((fmap[th]["fdr"] + dh) / 2, 1)

        if ta in teams_by_id:
            opp_h = teams_by_id.get(th, {}).get("short_name", "—")
            entry_a = {"opp": opp_h, "home": False, "fdr": da, "label": f"{opp_h} (A)"}
            if ta not in fmap:
                fmap[ta] = entry_a
            else:
                fmap[ta]["label"] += f" + {opp_h} (A)"
                fmap[ta]["fdr"] = round((fmap[ta]["fdr"] + da) / 2, 1)
    return fmap


def fetch_entry_picks(entry_id, event_id):
    if not entry_id or not event_id:
        return [], 0.0
    url = f"https://fantasy.premierleague.com/api/entry/{entry_id}/event/{event_id}/picks/"
    r = requests.get(url, timeout=20)
    if r.status_code != 200:
        return [], 0.0
    data = r.json()
    bank = round(float(data.get("entry_history", {}).get("bank", 0)) / 10.0, 1)
    return data.get("picks", []), bank


def get_next_event(events):
    now = datetime.now(timezone.utc)
    upcoming = []
    for ev in events:
        dl = ev.get("deadline_time")
        if not dl:
            continue
        dt = datetime.fromisoformat(dl.replace("Z", "+00:00"))
        if dt > now:
            upcoming.append((dt, ev))
    if upcoming:
        upcoming.sort(key=lambda x: x[0])
        dt, ev = upcoming[0]
        hours_left = round((dt - now).total_seconds() / 3600, 1)
        return ev, hours_left
    return (events[-1] if events else None), None


def compute_score(el, fx):
    ep = float(el.get("ep_next") or 0.0)
    form = float(el.get("form") or 0.0)
    chance = el.get("chance_of_playing_next_round")
    chance = 100.0 if chance is None else float(chance)
    fdr = float(fx.get("fdr") or 3.0)
    fixture_adj = (3.0 - fdr) * 0.35
    raw = (ep * 0.55) + (form * 0.35) + fixture_adj
    return round(raw * (chance / 100.0), 2)


def serialize_player(el, teams_by_id, fixtures_map):
    team_id = el["team"]
    team = teams_by_id.get(team_id, {})
    fx = fixtures_map.get(team_id, {})
    status = el.get("status", "a")
    chance = el.get("chance_of_playing_next_round")
    chance_val = 100 if chance is None else int(chance)
    code = el.get("code")
    team_code = team.get("code")
    photo_url = (
        f"https://resources.premierleague.com/premierleague/photos/players/110x140/p{code}.png"
        if code
        else ""
    )
    team_badge_url = (
        f"https://resources.premierleague.com/premierleague/badges/70/t{team_code}.png"
        if team_code
        else ""
    )
    return {
        "id": el["id"],
        "name": el.get("web_name", ""),
        "pos": el.get("element_type"),
        "pos_label": POS_LABELS.get(el.get("element_type"), ""),
        "team_id": team_id,
        "team_short": team.get("short_name", ""),
        "price": round(float(el.get("now_cost", 0)) / 10.0, 1),
        "ep_next": float(el.get("ep_next") or 0.0),
        "form": float(el.get("form") or 0.0),
        "selected_by_percent": float(el.get("selected_by_percent") or 0.0),
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "chance": chance_val,
        "news": el.get("news") or "",
        "score": compute_score(el, fx),
        "photo_url": photo_url,
        "team_badge_url": team_badge_url,
        "next_opp": fx.get("label", "—"),
        "fdr": fx.get("fdr", 3),
        "xg": float(el.get("expected_goals") or 0.0),
        "xa": float(el.get("expected_assists") or 0.0),
        "ict": float(el.get("ict_index") or 0.0),
        "minutes": int(el.get("minutes") or 0),
    }


def build_analyst_squad(elements, teams_by_id, fixtures_map, budget_millions=100.0):
    players = [serialize_player(el, teams_by_id, fixtures_map) for el in elements]
    players = [p for p in players if p["chance"] >= 50 or p["status"] == "a"]
    quotas = {1: 2, 2: 5, 3: 5, 4: 3}
    selected = []
    spent = 0.0

    by_pos = {
        pos: sorted(
            [p for p in players if p["pos"] == pos],
            key=lambda x: (x["score"], -x["price"]),
            reverse=True,
        )
        for pos in (1, 2, 3, 4)
    }

    for pos, need in quotas.items():
        pool = by_pos[pos]
        chosen = []
        for p in pool:
            remaining_slots = (15 - len(selected) - len(chosen)) - (need - len(chosen))
            min_reserve = max(0, remaining_slots) * 4.0
            if spent + p["price"] + min_reserve <= budget_millions:
                chosen.append(p)
                spent += p["price"]
                if len(chosen) == need:
                    break
        if len(chosen) < need:
            for p in pool:
                if p not in chosen:
                    chosen.append(p)
                    if len(chosen) == need:
                        break
        selected.extend(chosen)

    return selected[:15]


def split_xi_and_bench(squad):
    if not squad:
        return [], [], "0-0-0"

    by_pos = {
        1: sorted([p for p in squad if p["pos"] == 1], key=lambda x: x["score"], reverse=True),
        2: sorted([p for p in squad if p["pos"] == 2], key=lambda x: x["score"], reverse=True),
        3: sorted([p for p in squad if p["pos"] == 3], key=lambda x: x["score"], reverse=True),
        4: sorted([p for p in squad if p["pos"] == 4], key=lambda x: x["score"], reverse=True),
    }

    counts = {
        1: min(1, len(by_pos[1])),
        2: min(3, len(by_pos[2])),
        3: min(3, len(by_pos[3])),
        4: min(1, len(by_pos[4])),
    }
    caps = {1: 1, 2: 5, 3: 5, 4: 3}
    total = sum(counts.values())

    while total < 11:
        candidates = [
            pos for pos in (2, 3, 4)
            if counts[pos] < caps[pos] and len(by_pos[pos]) > counts[pos]
        ]
        if not candidates:
            break
        best_pos = max(candidates, key=lambda pos: by_pos[pos][counts[pos]]["score"])
        counts[best_pos] += 1
        total += 1

    xi_ids = set()
    xi = []
    for pos in (1, 2, 3, 4):
        for p in by_pos[pos][:counts[pos]]:
            xi.append(p)
            xi_ids.add(p["id"])

    bench_gk = [p for p in by_pos[1] if p["id"] not in xi_ids]
    bench_out = sorted(
        [p for p in squad if p["id"] not in xi_ids and p["pos"] != 1],
        key=lambda x: x["score"],
        reverse=True,
    )
    bench = (bench_gk + bench_out)[:4]

    formation = f"{counts[2]}-{counts[3]}-{counts[4]}"
    return xi, bench, formation


def build_full_rebuild_alternatives(elements, teams_by_id, fixtures_map, owned_ids, per_pos=5):
    all_players = [serialize_player(el, teams_by_id, fixtures_map) for el in elements]
    all_players = [p for p in all_players if p["chance"] >= 50 or p["status"] == "a"]

    result = {}
    for pos, label in POS_LABELS.items():
        pool = sorted(
            [p for p in all_players if p["pos"] == pos],
            key=lambda x: (x["score"], x["ep_next"]),
            reverse=True,
        )
        result[label] = [
            {
                "id": p["id"],
                "name": p["name"],
                "team_short": p["team_short"],
                "price": p["price"],
                "score": p["score"],
                "ep_next": p["ep_next"],
                "next_opp": p["next_opp"],
                "fdr": p["fdr"],
                "owned": p["id"] in owned_ids,
            }
            for p in pool[:per_pos]
        ]
    return result


def normalize_name(s):
    return "".join(ch for ch in (s or "").lower() if ch.isalnum())


def resolve_picks_from_preview(elements, players_preview):
    if not players_preview:
        return []
    index = {}
    for el in elements:
        key = normalize_name(el.get("web_name"))
        if key:
            index.setdefault(key, []).append(el)

    picks = []
    used_ids = set()
    for raw_name in players_preview:
        key = normalize_name(raw_name)
        matches = index.get(key, [])
        if not matches:
            continue
        chosen = next((m for m in matches if m["id"] not in used_ids), matches[0])
        used_ids.add(chosen["id"])
        picks.append({"element": chosen["id"], "position": len(picks) + 1})
        if len(picks) == 15:
            break
    return picks


def main():
    team_cfg = load_json("team.json", {"picks": [], "bank": 0.0, "free_transfers": 1})
    prev_report = load_json("latest_report.json", {})
    accuracy_log = prev_report.get("accuracy_log", [])

    bootstrap = fetch_bootstrap()
    elements = bootstrap.get("elements", [])
    teams = bootstrap.get("teams", [])
    events = bootstrap.get("events", [])

    teams_by_id = {t["id"]: t for t in teams}
    el_by_id = {e["id"]: e for e in elements}

    next_event, hours_left = get_next_event(events)
    next_event_id = next_event["id"] if next_event else None
    fixtures_map = fetch_next_fixtures_map(next_event_id, teams_by_id)

    picks = team_cfg.get("picks", [])
    bank_millions = float(team_cfg.get("bank", 0.0))

    entry_id = team_cfg.get("entry_id")
    if not picks and entry_id:
        current_event_id = next((e["id"] for e in events if e.get("is_current")), None)
        ev_for_picks = current_event_id or (int(next_event_id) - 1 if next_event_id else None)
        picks, fetched_bank = fetch_entry_picks(entry_id, ev_for_picks)
        if fetched_bank and not bank_millions:
            bank_millions = fetched_bank

    if not picks and team_cfg.get("players_preview"):
        picks = resolve_picks_from_preview(elements, team_cfg["players_preview"])

    squad = []
    for pk in picks:
        eid = pk.get("element") if isinstance(pk, dict) else pk
        if eid in el_by_id:
            squad.append(serialize_player(el_by_id[eid], teams_by_id, fixtures_map))

    analyst_squad = build_analyst_squad(elements, teams_by_id, fixtures_map, budget_millions=100.0)

    user_xi, user_bench, user_formation = split_xi_and_bench(squad)
    analyst_xi, analyst_bench, analyst_formation = split_xi_and_bench(analyst_squad)
    rebuild_alternatives = build_full_rebuild_alternatives(
        elements, teams_by_id, fixtures_map, {p["id"] for p in squad}, per_pos=5
    )

    ranked_for_cap = sorted(user_xi if user_xi else squad, key=lambda x: (x["score"], x["ep_next"]), reverse=True)
    captain = ranked_for_cap[0]["name"] if len(ranked_for_cap) > 0 else "—"
    vice_captain = ranked_for_cap[1]["name"] if len(ranked_for_cap) > 1 else "—"

    risky_players = [p for p in squad if p["status"] != "a" or p["chance"] < 75]
    sell_candidate = (
        sorted(risky_players, key=lambda x: x["score"])[0]
        if risky_players
        else (sorted(squad, key=lambda x: x["score"])[0] if squad else None)
    )

    max_upgrade_budget = round((sell_candidate["price"] if sell_candidate else 0.0) + bank_millions, 1)
    owned_ids = {p["id"] for p in squad}
    buy_alternatives = []
    if sell_candidate:
        candidates = [
            serialize_player(e, teams_by_id, fixtures_map)
            for e in elements
            if e.get("element_type") == sell_candidate["pos"] and e["id"] not in owned_ids
        ]
        candidates = [c for c in candidates if c["price"] <= max_upgrade_budget]
        candidates.sort(key=lambda x: x["score"], reverse=True)
        for c in candidates[:3]:
            buy_alternatives.append({
                "id": c["id"],
                "name": c["name"],
                "team_short": c["team_short"],
                "price": c["price"],
                "score": c["score"],
                "gain_vs_sell": round(c["score"] - sell_candidate["score"], 2),
            })

    best_gain = buy_alternatives[0]["gain_vs_sell"] if buy_alternatives else 0.0
    verdict = (
        f"ترقية موصى بها: بيع {sell_candidate['name']} والتوجه نحو {buy_alternatives[0]['name']}."
        if sell_candidate and buy_alternatives and best_gain > 0.3
        else "الاحتفاظ بالتبديل (Roll Transfer) مفضل حالياً مع مراقبة الجاهزية."
    )

    user_ep_total = round(sum(p["ep_next"] for p in squad), 1)
    analyst_ep_total = round(sum(p["ep_next"] for p in analyst_squad), 1)
    user_ids = {p["id"] for p in squad}
    analyst_ids = {p["id"] for p in analyst_squad}
    shared_names = [p["name"] for p in squad if p["id"] in analyst_ids]

    alerts_detail = []
    for p in risky_players:
        alerts_detail.append({
            "id": f"risk-{next_event_id}-{p['id']}",
            "title": f"{p['name']} ({p['team_short']}) — {p['status_label']} ({p['chance']}%) | الخصم: {p['next_opp']}",
        })

    report = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "bank_millions": bank_millions,
        "deadline": {
            "event_id": next_event_id,
            "event_name": next_event.get("name") if next_event else "",
            "hours_left": hours_left,
        },
        "captain_tip": f"الكابتن المقترح: {captain} • نائب الكابتن: {vice_captain}",
        "squad": squad,
        "analyst_squad": analyst_squad,
        "lineup_plan": {
            "formation": user_formation,
            "starters_ids": [p["id"] for p in user_xi],
            "starters": [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "pos_label": p["pos_label"],
                    "team_short": p["team_short"],
                    "score": p["score"],
                    "next_opp": p["next_opp"],
                }
                for p in user_xi
            ],
            "bench": [
                {
                    "rank": i + 1,
                    "id": p["id"],
                    "name": p["name"],
                    "pos_label": p["pos_label"],
                    "team_short": p["team_short"],
                    "score": p["score"],
                    "next_opp": p["next_opp"],
                }
                for i, p in enumerate(user_bench)
            ],
            "analyst_formation": analyst_formation,
            "analyst_starters": [p["name"] for p in analyst_xi],
            "analyst_bench": [p["name"] for p in analyst_bench],
        },
        "rebuild_alternatives": rebuild_alternatives,
        "decision_engine": {
            "captain": captain,
            "vice_captain": vice_captain,
            "sell": {
                "id": sell_candidate["id"],
                "name": sell_candidate["name"],
                "team_short": sell_candidate["team_short"],
                "price": sell_candidate["price"],
                "reason": f"مؤشر منخفض ({sell_candidate['score']}) مقابل {sell_candidate['next_opp']} (FDR {sell_candidate['fdr']}).",
            } if sell_candidate else None,
            "buy_alternatives": buy_alternatives,
            "free_roam_plans": [],
            "analysis_summary": {
                "verdict": verdict,
                "squad_count": len(squad),
                "risky_players": len(risky_players),
                "max_upgrade_budget": max_upgrade_budget,
                "best_transfer_gain": best_gain,
            },
        },
        "comparison": {
            "user_ep_total": user_ep_total,
            "analyst_ep_total": analyst_ep_total,
            "ep_diff": round(analyst_ep_total - user_ep_total, 2),
            "shared_count": len(shared_names),
            "shared_players": shared_names,
            "only_user": [p for p in squad if p["id"] not in analyst_ids],
            "only_analyst": [p for p in analyst_squad if p["id"] not in user_ids],
        },
        "accuracy_log": accuracy_log,
        "alerts_detail": alerts_detail,
        "news_feed": [],
    }

    save_json("latest_report.json", report)
    print(f"Saved latest_report.json | squad={len(squad)} | formation={user_formation} | event={next_event_id}")


if __name__ == "__main__":
    main()
