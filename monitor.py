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
        "transfers_in_event": int(el.get("transfers_in_event") or 0),
        "transfers_out_event": int(el.get("transfers_out_event") or 0),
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


def can_buy_candidate(candidate, sell_candidate, sell_price, squad, bank_millions, max_per_team=3):
    if not sell_candidate or candidate["id"] == sell_candidate["id"]:
        return False

    team_id = candidate["team_id"]
    remaining_same_team = sum(
        1 for p in squad
        if p["team_id"] == team_id and p["id"] != sell_candidate["id"]
    )
    if remaining_same_team >= max_per_team:
        return False

    budget = round(float(sell_price) + float(bank_millions), 2)
    return float(candidate["price"]) <= budget


def build_full_rebuild_alternatives(elements, teams_by_id, fixtures_map, squad, per_pos=5, max_per_team=3):
    all_players = [serialize_player(el, teams_by_id, fixtures_map) for el in elements]
    all_players = [p for p in all_players if p["chance"] >= 50 or p["status"] == "a"]

    owned_ids = {p["id"] for p in squad}
    team_counts = {}
    for p in squad:
        tid = p["team_id"]
        team_counts[tid] = team_counts.get(tid, 0) + 1

    result = {}
    for pos, label in POS_LABELS.items():
        pool = sorted(
            [p for p in all_players if p["pos"] == pos],
            key=lambda x: (x["score"], x["ep_next"]),
            reverse=True,
        )
        chosen = []
        for p in pool:
            is_owned = p["id"] in owned_ids
            if not is_owned and team_counts.get(p["team_id"], 0) >= max_per_team:
                continue
            chosen.append({
                "id": p["id"],
                "name": p["name"],
                "team_short": p["team_short"],
                "price": p["price"],
                "score": p["score"],
                "ep_next": p["ep_next"],
                "next_opp": p["next_opp"],
                "fdr": p["fdr"],
                "owned": is_owned,
            })
            if len(chosen) == per_pos:
                break
        result[label] = chosen
    return result


def analyze_squad_risks(squad):
    by_team = {}
    by_opp = {}
    for p in squad:
        by_team.setdefault(p["team_id"], []).append(p)
        opp_key = (p["team_id"], p.get("next_opp", ""))
        by_opp.setdefault(opp_key, []).append(p)

    warnings = []
    for tid, players in by_team.items():
        defenders = [p for p in players if p["pos"] in (1, 2)]
        if len(defenders) >= 2:
            names = "، ".join(p["name"] for p in defenders)
            warnings.append(
                f"تكدّس دفاعي من نفس النادي ({players[0]['team_short']}): {names} — خسارة الكلين شيت تضاعف الخسارة."
            )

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

    club_violations = [
        {"club": club, "count": count}
        for club, count in club_counts.items()
        if count > max_per_team
    ]

    budget_ok = float(bank_millions) >= 0.0
    xi_ids = {p["id"] for p in user_xi}
    xi_risks = [p["name"] for p in user_xi if p["status"] != "a" or p["chance"] < 75]
    bench_risks = [p["name"] for p in user_bench if p["id"] not in xi_ids and (p["status"] != "a" or p["chance"] < 75)]

    reasons = []
    if len(squad) != 15:
        reasons.append(f"عدد اللاعبين {len(squad)}/15.")
    if club_violations:
        v_txt = "، ".join(f"{v['club']} ({v['count']})" for v in club_violations)
        reasons.append(f"تجاوز حد الأندية: {v_txt}.")
    if not budget_ok:
        reasons.append(f"رصيد سالب ({bank_millions}).")

    data_quality = {
        "squad_source": source_mode,
        "bank_status": "مؤكد" if source_mode == "entry_api" else "متغيّر/تقديري",
        "sell_prices_status": "مؤكد" if sell_prices_cfg else "غير ظاهر (يُستخدم السعر الحالي)",
        "free_transfers_status": "مؤكد" if source_mode == "entry_api" else "متغيّر",
    }

    return {
        "status": "FAIL" if reasons else "PASS",
        "reasons": reasons,
        "club_counts": club_counts,
        "club_violations": club_violations,
        "budget_ok": budget_ok,
        "free_transfers": free_transfers,
        "xi_risks": xi_risks,
        "bench_risks": bench_risks,
        "data_quality": data_quality,
    }


TEMP_CHAR_MAP = {
    "é": "e",
    "è": "e",
    "ê": "e",
    "ë": "e",
    "ć": "c",
    "č": "c",
    "ø": "o",
}


def strip_diacritics(s):
    s = (s or "").lower()
    for src, dst in TEMP_CHAR_MAP.items():
        s = s.replace(src, dst)
    norm = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def normalize_name(s):
    s = strip_diacritics(s)
    s = re.sub(r"\b(o'|o)\s*", "", s)
    return "".join(ch for ch in s if ch.isalnum())


def resolve_picks_from_preview(elements, players_preview):
    if not players_preview:
        return [], []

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

    picks = []
    unmatched = []
    used_ids = set()

    for raw_name in players_preview:
        key = normalize_name(raw_name)
        if not key:
            continue

        chosen = None
        matches = [m for m in exact_index.get(key, []) if m["id"] not in used_ids]
        if matches:
            if key == "sangare":
                mamadou = [m for m in matches if "mamadou" in normalize_name(m.get("first_name"))]
                chosen = mamadou[0] if mamadou else matches[0]
            else:
                chosen = matches[0]

        if not chosen:
            candidates = []
            for el, web_key, first_key, second_key, combined_key in full_entries:
                if el["id"] in used_ids:
                    continue
                if key in (second_key, combined_key):
                    candidates.append(el)
            if candidates:
                if key == "sangare":
                    mamadou = [c for c in candidates if "mamadou" in normalize_name(c.get("first_name"))]
                    chosen = mamadou[0] if mamadou else candidates[0]
                else:
                    chosen = candidates[0]

        if not chosen and len(key) >= 4:
            candidates = []
            for el, web_key, first_key, second_key, combined_key in full_entries:
                if el["id"] in used_ids:
                    continue
                if (
                    key in web_key
                    or web_key.startswith(key)
                    or key in combined_key
                    or (len(second_key) >= 4 and (key in second_key or second_key in key))
                ):
                    candidates.append(el)
            if candidates:
                if key == "sangare":
                    mamadou = [c for c in candidates if "mamadou" in normalize_name(c.get("first_name"))]
                    chosen = mamadou[0] if mamadou else candidates[0]
                else:
                    chosen = candidates[0]

        if chosen:
            used_ids.add(chosen["id"])
            picks.append({"element": chosen["id"], "position": len(picks) + 1})
            if len(picks) == 15:
                break
        else:
            unmatched.append(raw_name)

    return picks, unmatched


def generate_ai_verdict(report_payload):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("GEMINI_ERR: missing GEMINI_API_KEY")
        return ""
    prompt = (
        "أنت محلل FPL منضبط. لا تفترض أرقاماً غير موجودة في JSON. "
        "اكتب تحليلاً موجزاً بالعربية من 4 بنود: "
        "1) حالة الامتثال (PASS/FAIL + السبب) "
        "2) أهم إيجابية وأخطر ثغرة "
        "3) قرار التبديل (mandatory/upgrade/roll: خروج <- دخول + الأثر على الرصيد والعدّاد) "
        "4) التوزيع النهائي وC/V + بنود عدم اليقين. "
        f"{json.dumps(report_payload, ensure_ascii=False)[:6500]}"
    )
    r = None
    try:
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"gemini-3.5-flash-lite:generateContent?key={api_key}"
        )
        r = requests.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=25,
        )
        r.raise_for_status()
        data = r.json()
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        text = "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()
        if not text:
            print("GEMINI_ERR: empty response text", str(data)[:300])
        return text
    except Exception as e:
        print("GEMINI_ERR:", type(e).__name__, str(e)[:300])
        if r is not None:
            print("GEMINI_RESP:", r.status_code, (r.text or "")[:400])
        return ""


def send_telegram_if_configured(message):
    token = (os.environ.get("TG_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.environ.get("TG_CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message},
            timeout=15,
        )
    except Exception:
        pass


def main():
    team_cfg = load_json("team.json", {"picks": [], "bank": 0.0, "free_transfers": 1, "sell_prices": {}})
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
    free_transfers = int(team_cfg.get("free_transfers", 1))
    sell_prices_cfg = team_cfg.get("sell_prices") or {}
    source_mode = "picks_cfg" if picks else "manual"
    unmatched_preview = []

    entry_id = team_cfg.get("entry_id")
    if not picks and entry_id:
        current_event_id = next((e["id"] for e in events if e.get("is_current")), None)
        ev_for_picks = current_event_id or (int(next_event_id) - 1 if next_event_id else None)
        picks, fetched_bank = fetch_entry_picks(entry_id, ev_for_picks)
        if picks:
            source_mode = "entry_api"
        if fetched_bank and not bank_millions:
            bank_millions = fetched_bank

    if not picks and team_cfg.get("players_preview"):
        picks, unmatched_preview = resolve_picks_from_preview(elements, team_cfg["players_preview"])
        if picks:
            source_mode = "players_preview"
        if unmatched_preview:
            print("UNMATCHED_PREVIEW:", ", ".join(unmatched_preview))
            for probe in ("sangare", "muharemovic"):
                hits = [
                    f"{e['id']}:{e.get('first_name','')} {e.get('second_name','')}({e.get('web_name','')},t={e.get('team')})"
                    for e in elements
                    if probe in normalize_name(f"{e.get('first_name','')} {e.get('second_name','')} {e.get('web_name','')}")
                ]
                if hits:
                    print(f"CANDIDATES_{probe.upper()}:", " | ".join(hits[:8]))

    squad = []
    for pk in picks:
        eid = pk.get("element") if isinstance(pk, dict) else pk
        if eid in el_by_id:
            squad.append(serialize_player(el_by_id[eid], teams_by_id, fixtures_map))

    print("MATCHED_NAMES:", ", ".join(f"{p['name']}({p['id']})" for p in squad))

    analyst_squad = build_analyst_squad(elements, teams_by_id, fixtures_map, budget_millions=100.0, max_per_team=3)

    user_xi, user_bench, user_formation = split_xi_and_bench(squad)
    analyst_xi, analyst_bench, analyst_formation = split_xi_and_bench(analyst_squad)
    rebuild_alternatives = build_full_rebuild_alternatives(
        elements, teams_by_id, fixtures_map, squad, per_pos=5, max_per_team=3
    )
    risk_warnings = analyze_squad_risks(squad)
    compliance = run_compliance_gate(
        squad, user_xi, user_bench, bank_millions, free_transfers, sell_prices_cfg, source_mode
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

    sell_price = float(sell_prices_cfg.get(str(sell_candidate["id"]), sell_candidate["price"])) if sell_candidate else 0.0
    max_upgrade_budget = round(sell_price + bank_millions, 1)
    owned_ids = {p["id"] for p in squad}
    buy_alternatives = []

    hit_cost = 0.0 if free_transfers >= 1 else 4.0
    if sell_candidate:
        candidates = [
            serialize_player(e, teams_by_id, fixtures_map)
            for e in elements
            if e.get("element_type") == sell_candidate["pos"] and e["id"] not in owned_ids
        ]
        candidates = [
            c for c in candidates
            if can_buy_candidate(c, sell_candidate, sell_price, squad, bank_millions, max_per_team=3)
        ]
        candidates.sort(key=lambda x: x["score"], reverse=True)
        for c in candidates[:3]:
            raw_gain = round(c["score"] - sell_candidate["score"], 2)
            buy_alternatives.append({
                "id": c["id"],
                "name": c["name"],
                "team_short": c["team_short"],
                "price": c["price"],
                "score": c["score"],
                "gain_vs_sell": raw_gain,
                "net_gain_after_hit": round(raw_gain - (hit_cost * 0.25), 2),
            })

    best_gain = buy_alternatives[0]["gain_vs_sell"] if buy_alternatives else 0.0
    best_net_gain = buy_alternatives[0]["net_gain_after_hit"] if buy_alternatives else 0.0

    has_mandatory_issue = bool(compliance["xi_risks"] or compliance["club_violations"] or len(squad) != 15)
    if has_mandatory_issue and sell_candidate and buy_alternatives:
        transfer_reason_type = "mandatory"
        verdict = f"تبديل إلزامي: بيع {sell_candidate['name']} والتوجه نحو {buy_alternatives[0]['name']}."
    elif sell_candidate and buy_alternatives and best_net_gain > 0.35:
        transfer_reason_type = "upgrade"
        verdict = f"ترقية تحسينية: بيع {sell_candidate['name']} والتوجه نحو {buy_alternatives[0]['name']} (FT: {free_transfers})."
    elif free_transfers == 0 and (not has_mandatory_issue):
        transfer_reason_type = "roll_avoid_hit"
        verdict = "تجنب التبديل بخصم (-4) حالياً — الانتظار للجولة القادمة أفضل."
    else:
        transfer_reason_type = "roll"
        verdict = "الاحتفاظ بالتبديل (Roll Transfer) مفضل حالياً مع مراقبة الجاهزية والتكدّس الدفاعي."

    uncertainty_items = []
    if source_mode != "entry_api":
        uncertainty_items.append(f"مصدر التشكيلة {source_mode} وليس entry_api الرسمي.")
    if unmatched_preview:
        uncertainty_items.append(f"أسماء لم تُطابق في bootstrap: {', '.join(unmatched_preview)}.")
    if not sell_prices_cfg:
        uncertainty_items.append("أسعار البيع الفعلية غير مدخلة؛ تم الاعتماد على السعر الحالي.")
    if compliance["club_violations"]:
        uncertainty_items.append("يوجد تجاوز لحد 3 لاعبين من نفس النادي في القائمة الحالية.")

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
    for idx, w in enumerate(risk_warnings):
        alerts_detail.append({
            "id": f"exposure-{next_event_id}-{idx}",
            "title": w,
        })
    if hours_left is not None and hours_left <= 24:
        alerts_detail.append({
            "id": f"deadline-{next_event_id}",
            "title": f"تنبيه الديدلاين: تبقّى {hours_left} ساعة على إغلاق الجولة {next_event_id}.",
        })

    news_feed = fetch_news_feed(
        os.environ.get("NEWS_RSS_URL", "").strip(),
        squad_names=[p["name"] for p in squad],
    )

    ai_payload = {
        "event": next_event_id,
        "compliance": compliance,
        "transfer_reason_type": transfer_reason_type,
        "uncertainty_items": uncertainty_items,
        "bank": bank_millions,
        "free_transfers": free_transfers,
        "formation": user_formation,
        "captain": captain,
        "vice_captain": vice_captain,
        "starters": [f"{p['name']} ({p['team_short']}, {p['next_opp']})" for p in user_xi],
        "bench": [f"#{i+1} {p['name']}" for i, p in enumerate(user_bench)],
        "risk_warnings": risk_warnings,
        "sell": {
            "name": sell_candidate["name"],
            "team": sell_candidate["team_short"],
            "price": sell_price,
            "score": sell_candidate["score"],
            "opp": sell_candidate["next_opp"],
        } if sell_candidate else None,
        "buy_alternatives": buy_alternatives,
        "verdict": verdict,
    }
    ai_verdict = generate_ai_verdict(ai_payload)

    report = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "bank_millions": bank_millions,
        "free_transfers": free_transfers,
        "compliance": compliance,
        "transfer_reason_type": transfer_reason_type,
        "uncertainty_items": uncertainty_items,
        "unmatched_preview": unmatched_preview,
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
        "risk_warnings": risk_warnings,
        "decision_engine": {
            "captain": captain,
            "vice_captain": vice_captain,
            "sell": {
                "id": sell_candidate["id"],
                "name": sell_candidate["name"],
                "team_short": sell_candidate["team_short"],
                "price": sell_price,
                "reason": f"مؤشر منخفض ({sell_candidate['score']}) مقابل {sell_candidate['next_opp']} (FDR {sell_candidate['fdr']}).",
            } if sell_candidate else None,
            "buy_alternatives": buy_alternatives,
            "free_roam_plans": [],
            "analysis_summary": {
                "verdict": verdict,
                "ai_verdict": ai_verdict,
                "squad_count": len(squad),
                "risky_players": len(risky_players),
                "max_upgrade_budget": max_upgrade_budget,
                "best_transfer_gain": best_gain,
                "best_net_gain": best_net_gain,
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
        "news_feed": news_feed,
    }

    save_json("latest_report.json", report)

    top_risk = risk_warnings[0] if risk_warnings else (compliance["reasons"][0] if compliance["reasons"] else "لا توجد تحذيرات حادة.")
    if alerts_detail or ai_verdict:
        msg = (
            f"FPL Radar v2 — GW{next_event_id} [{compliance['status']}]\n"
            f"C: {captain} | VC: {vice_captain} | {user_formation}\n"
            f"القرار ({transfer_reason_type}): {verdict}\n"
            f"أهم تحذير: {top_risk}"
        )
        send_telegram_if_configured(msg)

    print(
        f"Saved latest_report.json | squad={len(squad)} | formation={user_formation} | "
        f"compliance={compliance['status']} | unmatched={len(unmatched_preview)} | "
        f"ai={bool(ai_verdict)} | event={next_event_id}"
    )


if __name__ == "__main__":
    main()
