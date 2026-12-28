import json
import os
import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
import requests

BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FIXTURES_URL = "https://fantasy.premierleague.com/api/fixtures/"
DEFAULT_RSS_URL = "https://www.premierleague.com/news"

POS_LABELS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
STATUS_LABELS = {
    "a": "جاهز",
    "d": "مشكوك فيه",
    "i": "مصاب",
    "s": "موقوف",
    "u": "غير متاح",
    "n": "خارج القائمة",
}

ALIAS_MAP = {
    "msangare": ["sangare", "mamadousangare"],
    "odango": ["dango", "ouattara", "dangouattara"],
    "odegaard": ["odegaard", "martin"],
    "bfernandes": ["fernandes", "bruno"],
    "muharemovic": ["muharemovic", "tarik"],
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


def fetch_news_feed(rss_url="", squad_names=None, limit=6):
    if not rss_url:
        return []
    squad_names = [n.lower() for n in (squad_names or []) if n]
    try:
        r = requests.get(rss_url, timeout=15)
        r.raise_for_status()
        root = ET.fromstring(r.text)
        items = []
        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if not title:
                continue
            matched = next((n for n in squad_names if n in title.lower()), None)
            items.append({
                "player": matched.upper() if matched else "EPL",
                "team_short": "NEWS",
                "title": title,
                "link": link or DEFAULT_RSS_URL,
                "relevant_to_squad": bool(matched),
            })
            if len(items) >= limit:
                break
        return items
    except Exception:
        return []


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

    pos = el.get("element_type")
    def_adj = 0.0
    if pos in (1, 2):
        if fdr <= 2:
            def_adj = 0.35
        elif fdr >= 4:
            def_adj = -0.35

    raw = (ep * 0.55) + (form * 0.35) + fixture_adj + def_adj
    return round(max(0.0, raw) * (chance / 100.0), 2)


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
        if code else ""
    )
    team_badge_url = (
        f"https://resources.premierleague.com/premierleague/badges/70/t{team_code}.png"
        if team_code else ""
    )
    jersey_url = (
        f"https://fantasy.premierleague.com/dist/img/shirts/standard/shirt_{team_code}-110.png"
        if team_code else ""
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
        "transfers_in_event": int(el.get("transfers_in_event") or 0),
        "transfers_out_event": int(el.get("transfers_out_event") or 0),
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "chance": chance_val,
        "news": el.get("news") or "",
        "score": compute_score(el, fx),
        "photo_url": photo_url,
        "team_badge_url": team_badge_url,
        "jersey_url": jersey_url,
        "next_opp": fx.get("label", "—"),
        "fdr": fx.get("fdr", 3),
        "xg": float(el.get("expected_goals") or 0.0),
        "xa": float(el.get("expected_assists") or 0.0),
        "ict": float(el.get("ict_index") or 0.0),
        "minutes": int(el.get("minutes") or 0),
    }


def strip_diacritics(s):
    norm = unicodedata.normalize("NFKD", s or "")
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def normalize_name(s):
    s = strip_diacritics(s).lower()
    replacements = {
        "é": "e", "è": "e", "ê": "e", "ë": "e",
        "ć": "c", "č": "c", "ø": "o", "đ": "d",
    }
    for src, dst in replacements.items():
        s = s.replace(src, dst)
    s = re.sub(r"\b(o'|o)\s*", "", s)
    return "".join(ch for ch in s if ch.isalnum())


def resolve_players_map(elements, names):
    exact_index = {}
    full_entries = []
    for el in elements:
        web_key = normalize_name(el.get("web_name"))
        first_key = normalize_name(el.get("first_name"))
        second_key = normalize_name(el.get("second_name"))
        combined_key = f"{first_key}{second_key}"
        if web_key:
            exact_index.setdefault(web_key, []).append(el)
        full_entries.append((el, web_key, first_key, second_key, combined_key))

    resolved = {}
    unmatched = []
    used_ids = set()

    for raw_name in names or []:
        key = normalize_name(raw_name)
        if not key:
            continue
        candidate_keys = [key] + [normalize_name(a) for a in ALIAS_MAP.get(key, [])]

        chosen = None
        for ck in candidate_keys:
            matches = [m for m in exact_index.get(ck, []) if m["id"] not in used_ids]
            if matches:
                chosen = matches[0]
                break

        if not chosen:
            for ck in candidate_keys:
                for el, web_key, first_key, second_key, combined_key in full_entries:
                    if el["id"] in used_ids:
                        continue
                    if ck in (second_key, combined_key) or (len(ck) >= 4 and (ck in web_key or web_key.startswith(ck))):
                        chosen = el
                        break
                if chosen:
                    break

        if chosen:
            used_ids.add(chosen["id"])
            resolved[raw_name] = chosen
        else:
            unmatched.append(raw_name)

    return resolved, unmatched


def build_analyst_squad(elements, teams_by_id, fixtures_map, budget_millions=100.0, max_per_team=3):
    players = [serialize_player(el, teams_by_id, fixtures_map) for el in elements]
    players = [p for p in players if p["chance"] >= 50 or p["status"] == "a"]
    quotas = {1: 2, 2: 5, 3: 5, 4: 3}
    selected = []
    spent = 0.0
    team_counts = {}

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
            tid = p["team_id"]
            if team_counts.get(tid, 0) >= max_per_team:
                continue
            remaining_slots = (15 - len(selected) - len(chosen)) - (need - len(chosen))
            min_reserve = max(0, remaining_slots) * 4.0
            if spent + p["price"] + min_reserve <= budget_millions:
                chosen.append(p)
                spent += p["price"]
                team_counts[tid] = team_counts.get(tid, 0) + 1
                if len(chosen) == need:
                    break
        if len(chosen) < need:
            for p in pool:
                tid = p["team_id"]
                if p not in chosen and team_counts.get(tid, 0) < max_per_team:
                    chosen.append(p)
                    team_counts[tid] = team_counts.get(tid, 0) + 1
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


def analyze_squad_risks(squad):
    by_team = {}
    by_opp = {}
    for p in squad:
        by_team.setdefault(p["team_id"], []).append(p)
        by_opp.setdefault((p["team_id"], p.get("next_opp", "")), []).append(p)

    warnings = []
    for tid, players in by_team.items():
        defenders = [p for p in players if p["pos"] in (1, 2)]
        if len(defenders) >= 2:
            names = "، ".join(p["name"] for p in defenders)
            warnings.append(f"تكدّس دفاعي من نفس النادي ({players[0]['team_short']}): {names}.")
    for (tid, opp), players in by_opp.items():
        if len(players) >= 2 and opp and opp != "—":
            fdr = max(float(p.get("fdr") or 3) for p in players)
            if fdr >= 4:
                names = "، ".join(p["name"] for p in players)
                warnings.append(f"مواجهة صعبة مشتركة ({opp}, FDR {fdr}): {names}.")
    return warnings


def run_compliance_gate(squad, user_xi, user_bench, bank_millions, free_transfers, sell_prices_cfg, source_mode, max_per_team=3):
    club_counts = {}
    for p in squad:
        short = p.get("team_short") or str(p.get("team_id"))
        club_counts[short] = club_counts.get(short, 0) + 1

    club_violations = [{"club": c, "count": n} for c, n in club_counts.items() if n > max_per_team]
    reasons = []
    if len(squad) != 15:
        reasons.append(f"عدد اللاعبين {len(squad)}/15.")
    if club_violations:
        reasons.append("تجاوز حد الأندية: " + "، ".join(f"{v['club']} ({v['count']})" for v in club_violations))
    if float(bank_millions) < 0.0:
        reasons.append(f"رصيد سالب ({bank_millions}).")

    return {
        "status": "FAIL" if reasons else "PASS",
        "reasons": reasons,
        "club_counts": club_counts,
        "club_violations": club_violations,
        "budget_ok": float(bank_millions) >= 0.0,
        "free_transfers": free_transfers,
        "xi_risks": [p["name"] for p in user_xi if p["status"] != "a" or p["chance"] < 75],
        "bench_risks": [p["name"] for p in user_bench if p["status"] != "a" or p["chance"] < 75],
        "data_quality": {
            "squad_source": source_mode,
            "bank_status": "مؤكد" if source_mode == "entry_api" else "متغيّر/تقديري",
            "sell_prices_status": "مؤكد" if sell_prices_cfg else "غير ظاهر",
            "free_transfers_status": "مؤكد" if source_mode == "entry_api" else "متغيّر",
        },
    }


def main():
    team_cfg = load_json("team.json", {"picks": [], "bank": 0.0, "free_transfers": 0, "sell_prices": {}})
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

    bank_millions = float(team_cfg.get("bank", 0.0))
    free_transfers = int(team_cfg.get("free_transfers", 0))
    sell_prices_cfg = team_cfg.get("sell_prices") or {}
    source_mode = "manual_preview"
    unmatched_preview = []

    lineup_preview = team_cfg.get("lineup_preview") or {}
    preview_names = team_cfg.get("players_preview") or []
    if not preview_names and lineup_preview:
        preview_names = list(lineup_preview.get("starters", [])) + list(lineup_preview.get("bench", []))

    resolved_map, unmatched_preview = resolve_players_map(elements, preview_names)
    if unmatched_preview:
        print("UNMATCHED_PREVIEW:", ", ".join(unmatched_preview))

    squad = []
    for raw_name in preview_names:
        el = resolved_map.get(raw_name)
        if el and el["id"] in el_by_id:
            squad.append(serialize_player(el_by_id[el["id"]], teams_by_id, fixtures_map))

    print("MATCHED_NAMES:", ", ".join(f"{p['name']}({p['id']})" for p in squad))

    analyst_squad = build_analyst_squad(elements, teams_by_id, fixtures_map)

    if lineup_preview.get("starters"):
        user_xi = [
            serialize_player(el_by_id[resolved_map[n]["id"]], teams_by_id, fixtures_map)
            for n in lineup_preview["starters"]
            if n in resolved_map
        ]
        xi_ids = {p["id"] for p in user_xi}
        user_bench = [
            serialize_player(el_by_id[resolved_map[n]["id"]], teams_by_id, fixtures_map)
            for n in lineup_preview.get("bench", [])
            if n in resolved_map and resolved_map[n]["id"] not in xi_ids
        ]
        c_def = sum(1 for p in user_xi if p["pos"] == 2)
        c_mid = sum(1 for p in user_xi if p["pos"] == 3)
        c_fwd = sum(1 for p in user_xi if p["pos"] == 4)
        user_formation = f"{c_def}-{c_mid}-{c_fwd}"
    else:
        user_xi, user_bench, user_formation = split_xi_and_bench(squad)

    analyst_xi, analyst_bench, analyst_formation = split_xi_and_bench(analyst_squad)
    risk_warnings = analyze_squad_risks(squad)
    compliance = run_compliance_gate(squad, user_xi, user_bench, bank_millions, free_transfers, sell_prices_cfg, source_mode)

    cap_cfg = (team_cfg.get("captain_name") or "").lower()
    vc_cfg = (team_cfg.get("vice_captain_name") or "").lower()
    captain = next((p["name"] for p in squad if cap_cfg and cap_cfg in p["name"].lower()), None)
    vice_captain = next((p["name"] for p in squad if vc_cfg and vc_cfg in p["name"].lower()), None)
    ranked = sorted(user_xi or squad, key=lambda x: x["score"], reverse=True)
    captain = captain or (ranked[0]["name"] if ranked else "—")
    vice_captain = vice_captain or (ranked[1]["name"] if len(ranked) > 1 else "—")

    risky_players = [p for p in squad if p["status"] != "a" or p["chance"] < 75]
    sell_candidate = sorted(risky_players or squad, key=lambda x: x["score"])[0] if (risky_players or squad) else None
    sell_price = float(sell_prices_cfg.get(str(sell_candidate["id"]), sell_candidate["price"])) if sell_candidate else 0.0

    verdict = "الاحتفاظ بالتبديل ومراقبة الجاهزية" if not risky_players else f"مراجعة جاهزية {risky_players[0]['name']} قبل الديدلاين."
    uncertainty_items = []
    if unmatched_preview:
        uncertainty_items.append(f"أسماء لم تُطابق: {', '.join(unmatched_preview)}.")
    if not sell_prices_cfg:
        uncertainty_items.append("أسعار البيع غير مدخلة؛ تم الاعتماد على السعر الحالي.")

    user_ep_total = round(sum(p["ep_next"] for p in squad), 1)
    analyst_ep_total = round(sum(p["ep_next"] for p in analyst_squad), 1)
    shared_names = [p["name"] for p in squad if p["id"] in {x["id"] for x in analyst_squad}]

    report = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "bank_millions": bank_millions,
        "free_transfers": free_transfers,
        "chips": team_cfg.get("chips") or {},
        "compliance": compliance,
        "uncertainty_items": uncertainty_items,
        "unmatched_preview": unmatched_preview,
        "deadline": {
            "event_id": next_event_id or 18,
            "event_name": next_event.get("name") if next_event else "Gameweek 18",
            "hours_left": hours_left,
        },
        "captain_tip": f"الكابتن: {captain} • النائب: {vice_captain}",
        "squad": squad,
        "analyst_squad": analyst_squad,
        "lineup_plan": {
            "formation": user_formation,
            "starters_ids": [p["id"] for p in user_xi],
            "starters": user_xi,
            "bench": user_bench,
            "analyst_formation": analyst_formation,
        },
        "risk_warnings": risk_warnings,
        "decision_engine": {
            "captain": captain,
            "vice_captain": vice_captain,
            "sell": {"name": sell_candidate["name"], "price": sell_price} if sell_candidate else None,
            "analysis_summary": {
                "verdict": verdict,
                "ai_verdict": "",
                "squad_count": len(squad),
                "risky_players": len(risky_players),
            },
        },
        "comparison": {
            "user_ep_total": user_ep_total,
            "analyst_ep_total": analyst_ep_total,
            "ep_diff": round(analyst_ep_total - user_ep_total, 2),
            "shared_count": len(shared_names),
            "shared_players": shared_names,
        },
        "accuracy_log": accuracy_log,
    }

    save_json("latest_report.json", report)
    print(f"Saved latest_report.json | squad={len(squad)} | formation={user_formation} | compliance={compliance['status']} | unmatched={len(unmatched_preview)}")


if __name__ == "__main__":
    main()
