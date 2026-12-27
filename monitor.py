import hashlib
import json
import os
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
TEAM_FILE = "team.json"
STATE_FILE = "state.json"
REPORT_FILE = "latest_report.json"

NEWS_FEEDS = [
    "https://feeds.bbci.co.uk/sport/football/rss.xml",
]

POS_LABELS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
POS_LIMITS = {1: 2, 2: 5, 3: 5, 4: 3}
STATUS_LABELS = {
    "a": "جاهز",
    "d": "مشكوك فيه",
    "i": "مصاب",
    "u": "غير متاح",
    "s": "موقوف",
    "n": "خارج القائمة",
}

IMPACT_KEYWORDS = (
    "injury",
    "injured",
    "ruled out",
    "hamstring",
    "ankle",
    "knee",
    "groin",
    "muscle",
    "fitness",
    "doubt",
    "ban",
    "banned",
    "suspended",
    "suspension",
    "transfer",
    "signed",
    "signing",
    "loan",
    "deal",
    "medical",
    "surgery",
    "lineup",
    "team news",
)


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


def parse_iso_dt(value: str):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def get_next_deadline_info(events: list, now_utc: datetime) -> dict:
    upcoming = []
    for ev in events or []:
        if ev.get("finished"):
            continue
        dt = parse_iso_dt(ev.get("deadline_time", ""))
        if dt and dt > now_utc:
            hours_left = (dt - now_utc).total_seconds() / 3600.0
            upcoming.append((dt, hours_left, ev))

    if not upcoming:
        return {
            "event_id": None,
            "name": "—",
            "deadline_utc": None,
            "hours_left": None,
            "window": None,
        }

    upcoming.sort(key=lambda x: x[0])
    dt, hours_left, ev = upcoming[0]

    window = None
    if hours_left <= 2.0:
        window = "2h"
    elif hours_left <= 24.0:
        window = "24h"

    return {
        "event_id": ev.get("id"),
        "name": ev.get("name") or f"GW{ev.get('id')}",
        "deadline_utc": dt.isoformat(),
        "hours_left": round(hours_left, 2),
        "window": window,
    }


def score_player(p: dict) -> float:
    ep = float(p.get("ep_next") or 0.0)
    form = float(p.get("form") or 0.0)
    chance = float(p.get("chance") if p.get("chance") is not None else 100)
    status = p.get("status", "a")
    penalty = 0.0 if status == "a" else (2.5 if status == "d" else 6.0)

    selected_pct = float(p.get("selected_by_percent") or 0.0)
    ownership_bonus = min(1.0, selected_pct / 50.0) * 0.25

    base = (ep * 0.70 + form * 0.30) * (chance / 100.0) + ownership_bonus - penalty
    return round(max(0.0, base), 2)


def build_player_record(p: dict, teams_map: dict) -> dict:
    team_id = p.get("team")
    team = teams_map.get(team_id, {})
    code = p.get("code")
    status = p.get("status", "a")

    price = round(float(p.get("now_cost", 0) or 0) / 10.0, 1)
    ep_next = float(p.get("ep_next") or p.get("form") or 0.0)
    form = float(p.get("form") or 0.0)
    selected_by_percent = float(p.get("selected_by_percent") or 0.0)
    total_points = int(p.get("total_points") or 0)
    event_points = int(p.get("event_points") or 0)

    chance_raw = p.get("chance_of_playing_next_round")
    chance = (0 if status in ("i", "u", "s") else 100) if chance_raw is None else int(chance_raw)

    record = {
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
        "selected_by_percent": selected_by_percent,
        "total_points": total_points,
        "event_points": event_points,
        "chance": chance,
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "news": (p.get("news") or "").strip(),
        "photo_url": (
            f"https://resources.premierleague.com/premierleague/photos/players/110x140/p{code}.png"
            if code
            else ""
        ),
    }
    record["score"] = score_player(record)
    return record


def _can_add(cand: dict, squad_ids: set, pos_counts: dict, team_counts: dict) -> bool:
    pid = cand.get("id")
    pos = cand.get("pos")
    tid = cand.get("team_id")
    if pid in squad_ids or pos not in POS_LIMITS:
        return False
    if pos_counts[pos] >= POS_LIMITS[pos]:
        return False
    if tid is not None and team_counts.get(tid, 0) >= 3:
        return False
    return True


def _add_player(squad: list, cand: dict, squad_ids: set, pos_counts: dict, team_counts: dict, flag: str) -> dict:
    rec = dict(cand)
    rec[flag] = True
    squad.append(rec)
    squad_ids.add(rec.get("id"))
    pos_counts[rec.get("pos")] += 1
    tid = rec.get("team_id")
    if tid is not None:
        team_counts[tid] = team_counts.get(tid, 0) + 1
    return rec


def build_squad_by_rules(all_records: list, budget_millions: float = 100.0, flag: str = "draft_pick") -> tuple:
    pos_counts = {1: 0, 2: 0, 3: 0, 4: 0}
    team_counts = {}
    squad, used_ids = [], set()
    spent = 0.0

    ranked = sorted(
        all_records,
        key=lambda r: (
            1 if (r.get("status") == "a" and int(r.get("chance", 100)) >= 75) else 0,
            float(r.get("score", 0)),
            float(r.get("total_points", 0)),
        ),
        reverse=True,
    )

    for r in ranked:
        if len(squad) >= 15:
            break
        if not _can_add(r, used_ids, pos_counts, team_counts):
            continue
        price = float(r.get("price", 0.0))
        reserve = (15 - len(squad) - 1) * 3.9
        if spent + price + reserve > budget_millions:
            continue
        _add_player(squad, r, used_ids, pos_counts, team_counts, flag)
        spent = round(spent + price, 1)

    if len(squad) < 15:
        cheapest = sorted(all_records, key=lambda r: (float(r.get("price", 99.0)), -float(r.get("score", 0))))
        for r in cheapest:
            if len(squad) >= 15:
                break
            if not _can_add(r, used_ids, pos_counts, team_counts):
                continue
            price = float(r.get("price", 0.0))
            if spent + price > budget_millions:
                continue
            _add_player(squad, r, used_ids, pos_counts, team_counts, flag)
            spent = round(spent + price, 1)

    return squad, {
        "mode": flag,
        "budget_millions": round(budget_millions, 1),
        "spent_millions": spent,
        "remaining_bank": round(budget_millions - spent, 1),
        "squad_count": len(squad),
    }


def complete_squad_with_rules(squad: list, all_records: list, target_size: int = 15, preferred_pos: int = 3) -> tuple:
    if len(squad) >= target_size:
        return squad, []

    squad_ids = {p.get("id") for p in squad}
    team_counts = {}
    pos_counts = {1: 0, 2: 0, 3: 0, 4: 0}
    for p in squad:
        tid = p.get("team_id")
        pos = p.get("pos")
        if tid is not None:
            team_counts[tid] = team_counts.get(tid, 0) + 1
        if pos in pos_counts:
            pos_counts[pos] += 1

    candidates = sorted(
        [r for r in all_records if r.get("id") not in squad_ids],
        key=lambda r: (
            1 if (r.get("status") == "a" and int(r.get("chance", 100)) >= 75) else 0,
            float(r.get("score", 0)),
            float(r.get("total_points", 0)),
        ),
        reverse=True,
    )

    added_names = []
    for enforce_pos in (True, False):
        for cand in candidates:
            if len(squad) >= target_size:
                break
            if not _can_add(cand, squad_ids, pos_counts, team_counts):
                continue
            if enforce_pos and preferred_pos in POS_LIMITS:
                if pos_counts[preferred_pos] < POS_LIMITS[preferred_pos] and cand.get("pos") != preferred_pos:
                    continue
            rec = _add_player(squad, cand, squad_ids, pos_counts, team_counts, "auto_filled")
            added_names.append(rec.get("name", ""))

    return squad, added_names


def resolve_squad_records(team_cfg: dict, elements: list, teams_map: dict) -> tuple:
    elements_map = {e.get("id"): e for e in elements}
    all_records = [build_player_record(e, teams_map) for e in elements]

    player_ids = [
        int(x) for x in team_cfg.get("player_ids", [])
        if isinstance(x, (int, float, str)) and str(x).strip().isdigit()
    ]
    player_names = [str(n).strip() for n in team_cfg.get("player_names", []) if str(n).strip()]

    if bool(team_cfg.get("draft_mode", False)) or (not player_ids and not player_names):
        budget = float(team_cfg.get("squad_budget_millions", 100.0))
        squad, draft_meta = build_squad_by_rules(all_records, budget_millions=budget, flag="draft_pick")
        return squad, {
            "elements_total": len(elements),
            "ids_count": len(player_ids),
            "names_count": len(player_names),
            "matched_count": 0,
            "unmatched_names": [],
            "auto_filled_count": len(squad),
            "auto_filled_names": [p.get("name", "") for p in squad],
            "squad_count": len(squad),
            "draft_meta": draft_meta,
        }, all_records

    squad, seen_ids, unmatched_names = [], set(), []
    for pid in player_ids:
        if pid in seen_ids:
            continue
        raw = elements_map.get(pid)
        if raw:
            seen_ids.add(pid)
            squad.append(build_player_record(raw, teams_map))

    if not squad and player_names:
        for query in player_names:
            cleaned = query.lower().replace(".", "").replace("'", "").strip()
            matches = [
                rec for rec in all_records
                if rec.get("id") not in seen_ids and cleaned in (rec.get("name") or "").lower().replace(".", "").replace("'", "")
            ]
            if matches:
                best = sorted(matches, key=lambda r: (float(r.get("score", 0)), float(r.get("ep_next", 0))), reverse=True)[0]
                seen_ids.add(best.get("id"))
                squad.append(best)
            else:
                unmatched_names.append(query)

    matched_count = len(squad)
    squad, auto_filled_names = complete_squad_with_rules(squad, all_records, target_size=15, preferred_pos=3)

    return squad, {
        "elements_total": len(elements),
        "ids_count": len(player_ids),
        "names_count": len(player_names),
        "matched_count": matched_count,
        "unmatched_names": unmatched_names,
        "auto_filled_count": len(auto_filled_names),
        "auto_filled_names": auto_filled_names,
        "squad_count": len(squad),
        "draft_meta": {"mode": "manual_plus_rules"},
    }, all_records


def _has_impact_keyword(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in IMPACT_KEYWORDS)


def fetch_squad_news(squad: list, feeds: list = NEWS_FEEDS, limit: int = 8) -> list:
    if not feeds:
        return []

    player_terms = []
    for p in squad or []:
        name = (p.get("name") or "").strip().lower()
        if len(name) >= 4:
            player_terms.append((name, p.get("name"), p.get("team_short")))

    items_out = []
    seen_links = set()

    for url in feeds:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (FPL-Radar-Bot)"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                xml_data = resp.read()
            root = ET.fromstring(xml_data)
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_date = (item.findtext("pubDate") or "").strip()
                if not title or link in seen_links:
                    continue

                hay = title.lower()
                matched_player = next(((p_name, t_short) for kw, p_name, t_short in player_terms if kw in hay), None)
                is_impact = _has_impact_keyword(hay)

                if matched_player:
                    if not is_impact and len(matched_player[0]) <= 5:
                        continue
                    category = "player_impact" if is_impact else "player_squad"
                    label_player, label_team = matched_player
                elif is_impact:
                    category = "league_impact"
                    label_player, label_team = "الدوري / السوق", "EPL"
                else:
                    continue

                seen_links.add(link)
                sig = hashlib.sha256(f"{link}|{title}".encode("utf-8")).hexdigest()[:16]
                items_out.append({
                    "id": sig,
                    "title": title,
                    "link": link,
                    "published": pub_date,
                    "category": category,
                    "player": label_player,
                    "team_short": label_team,
                })
                if len(items_out) >= limit:
                    return items_out
        except Exception:
            continue

    return items_out


def pick_best_captain_id(squad: list) -> int | None:
    if not squad:
        return None
    ready = [p for p in squad if int(p.get("chance", 100)) >= 75]
    ranked = sorted(
        ready if len(ready) >= 2 else squad,
        key=lambda p: (float(p.get("score", 0)), float(p.get("ep_next", 0))),
        reverse=True,
    )
    return ranked[0].get("id") if ranked else None


def select_starting_xi_ids(squad: list) -> set:
    if not squad:
        return set()
    sorted_sq = sorted(squad, key=lambda p: (float(p.get("score", 0)), float(p.get("ep_next", 0))), reverse=True)
    gks = [p for p in sorted_sq if p.get("pos") == 1]
    defs = [p for p in sorted_sq if p.get("pos") == 2]
    mids = [p for p in sorted_sq if p.get("pos") == 3]
    fwds = [p for p in sorted_sq if p.get("pos") == 4]

    xi = []
    if gks:
        xi.append(gks[0])
    xi.extend(defs[:3])
    xi.extend(mids[:3])
    xi.extend(fwds[:1])

    used = {p.get("id") for p in xi}
    for p in sorted_sq:
        if len(xi) >= 11:
            break
        if p.get("id") not in used and p.get("pos") != 1:
            xi.append(p)
            used.add(p.get("id"))
    return {p.get("id") for p in xi}


def build_decision_engine(squad: list, all_records: list, bank_millions: float, draft_meta: dict) -> dict:
    squad_ids = {p.get("id") for p in squad}
    team_counts = {}
    for p in squad:
        tid = p.get("team_id")
        if tid is not None:
            team_counts[tid] = team_counts.get(tid, 0) + 1

    candidates = [
        p for p in all_records
        if p.get("id") not in squad_ids and p.get("status") in ("a", "d")
    ]

    sell_target = (
        min(squad, key=lambda p: (float(p.get("score", 0)), float(p.get("ep_next", 0)), -float(p.get("price", 0))))
        if squad
        else None
    )

    buy_suggestions = []
    free_roam_plans = []
    max_budget = None

    if sell_target:
        max_budget = round(float(bank_millions) + float(sell_target.get("price", 0)), 2)
        sell_tid = sell_target.get("team_id")

        same_pos_strict = [
            p for p in candidates
            if p.get("pos") == sell_target.get("pos")
            and float(p.get("price", 999)) <= max_budget
            and (p.get("team_id") == sell_tid or team_counts.get(p.get("team_id"), 0) < 3)
        ]
        same_pos_relaxed = [
            p for p in candidates
            if p.get("pos") == sell_target.get("pos")
            and float(p.get("price", 999)) <= max_budget
        ]
        pool = same_pos_strict or same_pos_relaxed
        pool.sort(key=lambda p: (float(p.get("score", 0)), float(p.get("total_points", 0))), reverse=True)

        for p in pool[:3]:
            gain = round(float(p.get("score", 0)) - float(sell_target.get("score", 0)), 2)
            buy_suggestions.append({
                "id": p.get("id"),
                "name": p.get("name"),
                "team_short": p.get("team_short"),
                "price": p.get("price"),
                "ep_next": p.get("ep_next"),
                "score": p.get("score"),
                "gain_vs_sell": gain,
                "reason": f"بديل {p.get('pos_label')} ضمن £{max_budget}m | فرق التقييم: {'+' if gain >= 0 else ''}{gain}",
            })

        if not buy_suggestions or max(x["gain_vs_sell"] for x in buy_suggestions) <= 0:
            higher_sellers = sorted(
                [p for p in squad if p.get("id") != sell_target.get("id")],
                key=lambda p: (float(p.get("price", 0)), -float(p.get("score", 0))),
                reverse=True,
            )[:2]
            for hs in higher_sellers:
                unlocked = round(float(bank_millions) + float(hs.get("price", 0)), 2)
                hs_tid = hs.get("team_id")
                upgrades = [
                    c for c in candidates
                    if c.get("pos") == hs.get("pos")
                    and float(c.get("price", 999)) <= unlocked
                    and float(c.get("score", 0)) > float(hs.get("score", 0))
                    and (c.get("team_id") == hs_tid or team_counts.get(c.get("team_id"), 0) < 3)
                ]
                upgrades.sort(key=lambda c: float(c.get("score", 0)), reverse=True)
                if upgrades:
                    top_u = upgrades[0]
                    free_roam_plans.append({
                        "type": "upgrade_via_other_sell",
                        "sell_name": hs.get("name"),
                        "buy_name": top_u.get("name"),
                        "buy_price": top_u.get("price"),
                        "gain": round(float(top_u.get("score", 0)) - float(hs.get("score", 0)), 2),
                        "reason": f"بيع {hs.get('name')} (£{hs.get('price')}m) لضم {top_u.get('name')} (£{top_u.get('price')}m) ضمن حد الأندية",
                    })
            if not free_roam_plans:
                free_roam_plans.append({
                    "type": "roll_transfer",
                    "sell_name": None,
                    "buy_name": None,
                    "buy_price": None,
                    "gain": 0.0,
                    "reason": "الاحتفاظ بالتبديل (Roll Transfer) أفضل من تبديل بلا قيمة مضافة",
                })

    ready_squad = [p for p in squad if int(p.get("chance", 100)) >= 75]
    ranked = sorted(
        ready_squad if len(ready_squad) >= 2 else squad,
        key=lambda p: (float(p.get("score", 0)), float(p.get("ep_next", 0))),
        reverse=True,
    )
    captain = ranked[0] if ranked else None
    vice = ranked[1] if len(ranked) > 1 else None

    risky_count = sum(1 for p in squad if p.get("status") != "a" or int(p.get("chance", 100)) < 75)
    top_gain = buy_suggestions[0]["gain_vs_sell"] if buy_suggestions else 0.0
    ep_total = round(sum(float(p.get("ep_next", 0)) for p in squad), 1)
    score_total = round(sum(float(p.get("score", 0)) for p in squad), 2)

    verdict = (
        f"بيع {sell_target.get('name')} لا يملك ترقية مباشرة ضمن £{max_budget}m — راجع خطة التصرف الحر"
        if (sell_target and not buy_suggestions)
        else f"أولوية البيع: {sell_target.get('name')} (مؤشر {sell_target.get('score')}) وأقصى تحسن: {'+' if top_gain >= 0 else ''}{top_gain}"
    ) if squad else "تشكيلة بلا لاعبين — راجع team.json"

    return {
        "sell": ({
            "id": sell_target.get("id"),
            "name": sell_target.get("name"),
            "team_short": sell_target.get("team_short"),
            "price": sell_target.get("price"),
            "ep_next": sell_target.get("ep_next"),
            "score": sell_target.get("score"),
            "chance": sell_target.get("chance"),
            "news": sell_target.get("news"),
            "reason": f"الأقل من حيث المؤشر المعدّل بالمخاطرة ({sell_target.get('score')}) وجاهزية {sell_target.get('chance')}%",
        } if sell_target else None),
        "buy_alternatives": buy_suggestions,
        "free_roam_plans": free_roam_plans,
        "captain": captain.get("name") if captain else None,
        "vice_captain": vice.get("name") if vice else None,
        "draft_evaluation": {
            "mode": draft_meta.get("mode"),
            "squad_ep_total": ep_total,
            "squad_score_total": score_total,
            "risky_players": risky_count,
            "remaining_bank": bank_millions,
        },
        "analysis_summary": {
            "squad_count": len(squad),
            "risky_players": risky_count,
            "max_upgrade_budget": max_budget if max_budget is not None else round(float(bank_millions), 2),
            "best_transfer_gain": top_gain,
            "squad_ep_total": ep_total,
            "squad_score_total": score_total,
            "verdict": verdict,
        },
    }


def build_comparison_payload(squad: list, analyst_squad: list, decision_engine: dict) -> dict:
    user_ids = {p.get("id"): p for p in squad}
    analyst_ids = {p.get("id"): p for p in analyst_squad}

    shared_ids = sorted(set(user_ids.keys()) & set(analyst_ids.keys()))
    only_user = [user_ids[pid] for pid in sorted(set(user_ids.keys()) - set(analyst_ids.keys()))]
    only_analyst = [analyst_ids[pid] for pid in sorted(set(analyst_ids.keys()) - set(user_ids.keys()))]

    user_ep = round(sum(float(p.get("ep_next", 0)) for p in squad), 1)
    analyst_ep = round(sum(float(p.get("ep_next", 0)) for p in analyst_squad), 1)

    return {
        "user_ep_total": user_ep,
        "analyst_ep_total": analyst_ep,
        "ep_diff": round(analyst_ep - user_ep, 1),
        "shared_count": len(shared_ids),
        "shared_players": [user_ids[pid].get("name") for pid in shared_ids],
        "only_user": [{"id": p.get("id"), "name": p.get("name"), "team_short": p.get("team_short"), "ep_next": p.get("ep_next")} for p in only_user],
        "only_analyst": [{"id": p.get("id"), "name": p.get("name"), "team_short": p.get("team_short"), "ep_next": p.get("ep_next")} for p in only_analyst],
        "analyst_captain": decision_engine.get("captain"),
        "analyst_vice_captain": decision_engine.get("vice_captain"),
    }


def update_accuracy_log(prev_state: dict, deadline_info: dict, squad: list, analyst_squad: list, decision_engine: dict, all_map: dict) -> list:
    log = list(prev_state.get("accuracy_log", []))
    snapshots = dict(prev_state.get("pre_deadline_snapshots", {}))

    event_id = deadline_info.get("event_id")
    window = deadline_info.get("window")

    if event_id and window in ("24h", "2h"):
        key = str(event_id)
        if key not in snapshots:
            user_xi = sorted(select_starting_xi_ids(squad))
            analyst_xi = sorted(select_starting_xi_ids(analyst_squad))
            snapshots[key] = {
                "event_id": event_id,
                "event_name": deadline_info.get("name"),
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "user_xi_ids": user_xi,
                "analyst_xi_ids": analyst_xi,
                "user_captain_id": pick_best_captain_id(squad),
                "analyst_captain_id": pick_best_captain_id(analyst_squad),
            }

    updated_entries = []
    existing_by_event = {str(item.get("event_id")): item for item in log}

    for key, snap in snapshots.items():
        u_xi = snap.get("user_xi_ids") or snap.get("user_ids") or []
        a_xi = snap.get("analyst_xi_ids") or snap.get("analyst_ids") or []
        if not u_xi or not a_xi:
            continue

        u_pts = sum(int(all_map.get(pid, {}).get("event_points", 0)) for pid in u_xi)
        a_pts = sum(int(all_map.get(pid, {}).get("event_points", 0)) for pid in a_xi)

        u_cap = int(all_map.get(snap.get("user_captain_id"), {}).get("event_points", 0))
        a_cap = int(all_map.get(snap.get("analyst_captain_id"), {}).get("event_points", 0))

        user_total = u_pts + u_cap
        analyst_total = a_pts + a_cap

        entry = {
            "event_id": snap.get("event_id"),
            "event_name": snap.get("event_name"),
            "captured_at": snap.get("captured_at"),
            "user_points": user_total,
            "analyst_points": analyst_total,
            "diff": analyst_total - user_total,
            "note": "الأساسيون (11) + مضاعفة الكابتن المستقل بدون تبديلات يدوية",
        }
        existing_by_event[key] = entry

    for key in sorted(existing_by_event.keys(), key=lambda x: int(x) if x.isdigit() else 0):
        updated_entries.append(existing_by_event[key])

    prev_state["pre_deadline_snapshots"] = snapshots
    prev_state["accuracy_log"] = updated_entries[-15:]
    return prev_state["accuracy_log"]


def format_telegram_message(deadline_info: dict, decision_engine: dict, status_alerts: list, impact_news: list, window_triggered: str | None) -> str:
    lines = ["رادار الفانتازي — تنبيه مشروط"]
    if window_triggered:
        lines.append(f"السبب: نافذة الديدلاين ({window_triggered}) — {deadline_info.get('name')}")
    else:
        lines.append(f"السبب: تغيّر مؤثر — {deadline_info.get('name')}")

    lines.append(
        f"الكابتن: {decision_engine.get('captain') or '—'} | النائب: {decision_engine.get('vice_captain') or '—'}"
    )
    sell = decision_engine.get("sell")
    if sell:
        lines.append(f"أولوية البيع: {sell.get('name')} ({sell.get('team_short')})")

    if status_alerts:
        lines.append("تغيّر جاهزية:")
        for a in status_alerts[:4]:
            lines.append(f"• {a}")

    if impact_news:
        lines.append("أخبار مؤثرة:")
        for n in impact_news[:2]:
            lines.append(f"• {n.get('player')} ({n.get('team_short')}): {n.get('title')}")

    return "\n".join(lines)


def send_telegram_if_configured(message: str) -> None:
    token = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat_id or not message:
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({"chat_id": chat_id, "text": message}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15):
            pass
    except Exception:
        pass


def main() -> None:
    now_utc = datetime.now(timezone.utc)
    bootstrap = fetch_json(BOOTSTRAP_URL)
    elements = bootstrap.get("elements", [])
    events = bootstrap.get("events", [])
    teams_map = {t.get("id"): t for t in bootstrap.get("teams", [])}

    deadline_info = get_next_deadline_info(events, now_utc)

    team_cfg = load_json_file(
        TEAM_FILE,
        {"draft_mode": False, "squad_budget_millions": 100.0, "bank_millions": 0.0, "player_ids": [], "player_names": []},
    )
    bank_millions = float(team_cfg.get("bank_millions", 0.0))

    squad, debug_counts, all_records = resolve_squad_records(team_cfg, elements, teams_map)
    all_map = {p.get("id"): p for p in all_records}

    draft_meta = debug_counts.get("draft_meta", {})
    if draft_meta.get("mode") == "draft_pick":
        bank_millions = float(draft_meta.get("remaining_bank", bank_millions))

    squad_value = round(sum(float(p.get("price", 0.0)) for p in squad) + bank_millions, 1)
    analyst_budget = squad_value if squad_value >= 80.0 else 100.0
    analyst_squad, analyst_meta = build_squad_by_rules(
        all_records,
        budget_millions=analyst_budget,
        flag="analyst_pick",
    )

    market_top = sorted(
        all_records,
        key=lambda p: (float(p.get("score", 0)), float(p.get("total_points", 0)), float(p.get("form", 0))),
        reverse=True,
    )[:60]

    prev_state = load_json_file(STATE_FILE, {})
    prev_statuses = prev_state.get("statuses", {})
    seen_alert_sigs = set(prev_state.get("seen_alert_sigs", []))
    sent_deadline_windows = set(prev_state.get("sent_deadline_windows", []))

    current_statuses = {}
    status_alerts = []
    in_app_alerts = []

    for p in squad:
        pid = p.get("id")
        pid_str = str(pid)
        st = p.get("status")
        chance = int(p.get("chance", 100))
        news = p.get("news", "")
        current_statuses[pid_str] = st

        prev_st = prev_statuses.get(pid_str)
        if prev_st and prev_st != st and st != "a":
            sig = hashlib.sha256(f"{pid}|{prev_st}->{st}|{chance}|{news}".encode("utf-8")).hexdigest()[:16]
            msg = f"{p.get('name')} ({p.get('team_short')}): {p.get('status_label')} — {news or 'تحديث جاهزية'}"
            status_alerts.append(msg)
            if sig not in seen_alert_sigs:
                seen_alert_sigs.add(sig)
                in_app_alerts.append({
                    "id": sig,
                    "type": "status_change",
                    "title": msg,
                    "created_at": now_utc.isoformat(),
                })

    news_feed = fetch_squad_news(squad)
    impact_news_new = []
    for n in news_feed:
        sig = n.get("id")
        if n.get("category") in ("player_impact", "league_impact") and sig and sig not in seen_alert_sigs:
            seen_alert_sigs.add(sig)
            impact_news_new.append(n)
            in_app_alerts.append({
                "id": sig,
                "type": "news_impact",
                "title": f"{n.get('player')} ({n.get('team_short')}): {n.get('title')}",
                "link": n.get("link"),
                "created_at": now_utc.isoformat(),
            })

    decision_engine = build_decision_engine(squad, all_records, bank_millions, draft_meta)
    comparison = build_comparison_payload(squad, analyst_squad, decision_engine)
    accuracy_log = update_accuracy_log(prev_state, deadline_info, squad, analyst_squad, decision_engine, all_map)

    window_triggered = None
    ev_id = deadline_info.get("event_id")
    win = deadline_info.get("window")
    if ev_id and win:
        win_key = f"{ev_id}:{win}"
        if win_key not in sent_deadline_windows:
            sent_deadline_windows.add(win_key)
            window_triggered = win
            dl_id = hashlib.sha256(win_key.encode("utf-8")).hexdigest()[:16]
            in_app_alerts.insert(0, {
                "id": dl_id,
                "type": "deadline",
                "title": f"اقتراب الموعد النهائي ({win}) — {deadline_info.get('name')}",
                "created_at": now_utc.isoformat(),
            })

    cap_name = decision_engine.get("captain") or "—"
    vice_name = decision_engine.get("vice_captain") or "—"
    now_iso = now_utc.isoformat()

    save_json_file(REPORT_FILE, {
        "updated_at": now_iso,
        "deadline": deadline_info,
        "bank_millions": bank_millions,
        "squad_value_millions": squad_value,
        "alerts": [a.get("title") for a in in_app_alerts],
        "alerts_detail": in_app_alerts,
        "news_feed": news_feed,
        "captain_tip": f"الكابتن المقترح: {cap_name} | النائب: {vice_name}",
        "squad": squad,
        "analyst_squad": analyst_squad,
        "analyst_meta": analyst_meta,
        "market_top": market_top,
        "decision_engine": decision_engine,
        "comparison": comparison,
        "accuracy_log": accuracy_log,
        "debug_counts": debug_counts,
    })

    save_json_file(STATE_FILE, {
        "updated_at": now_iso,
        "statuses": current_statuses,
        "seen_alert_sigs": list(seen_alert_sigs)[-400:],
        "sent_deadline_windows": list(sent_deadline_windows)[-40:],
        "pre_deadline_snapshots": prev_state.get("pre_deadline_snapshots", {}),
        "accuracy_log": accuracy_log,
    })

    if status_alerts or impact_news_new or window_triggered:
        msg = format_telegram_message(deadline_info, decision_engine, status_alerts, impact_news_new, window_triggered)
        send_telegram_if_configured(msg)


if __name__ == "__main__":
    main()
