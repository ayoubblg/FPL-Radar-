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

POS_LIMITS = {
    1: 2,
    2: 5,
    3: 5,
    4: 3,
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


def score_player(p: dict) -> float:
    ep = float(p.get("ep_next") or 0.0)
    form = float(p.get("form") or 0.0)
    chance = float(p.get("chance") if p.get("chance") is not None else 100)
    status = p.get("status", "a")

    if status == "a":
        penalty = 0.0
    elif status == "d":
        penalty = 2.5
    else:
        penalty = 6.0

    raw_score = (ep * 0.75 + form * 0.25) * (chance / 100.0) - penalty
    return round(max(0.0, raw_score), 2)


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
    record["score"] = score_player(record)
    return record


def build_starter_squad_by_rules(
    all_records: list,
    budget_millions: float = 100.0,
) -> tuple:
    pos_counts = {1: 0, 2: 0, 3: 0, 4: 0}
    team_counts = {}
    squad = []
    used_ids = set()
    spent = 0.0

    ranked = sorted(
        all_records,
        key=lambda r: (
            1 if (r.get("status") == "a" and int(r.get("chance", 100)) >= 75) else 0,
            float(r.get("score", 0)),
            float(r.get("ep_next", 0)),
        ),
        reverse=True,
    )

    for r in ranked:
        if len(squad) >= 15:
            break
        pid = r.get("id")
        pos = r.get("pos")
        tid = r.get("team_id")
        price = float(r.get("price", 0.0))

        if pid in used_ids or pos not in POS_LIMITS:
            continue
        if pos_counts[pos] >= POS_LIMITS[pos]:
            continue
        if tid is not None and team_counts.get(tid, 0) >= 3:
            continue

        remaining_slots = 15 - len(squad) - 1
        min_reserve = remaining_slots * 3.9
        if spent + price + min_reserve > budget_millions:
            continue

        rec = dict(r)
        rec["draft_pick"] = True
        squad.append(rec)
        used_ids.add(pid)
        pos_counts[pos] += 1
        if tid is not None:
            team_counts[tid] = team_counts.get(tid, 0) + 1
        spent = round(spent + price, 1)

    if len(squad) < 15:
        cheapest_first = sorted(
            all_records,
            key=lambda r: (float(r.get("price", 99.0)), -float(r.get("score", 0))),
        )
        for r in cheapest_first:
            if len(squad) >= 15:
                break
            pid = r.get("id")
            pos = r.get("pos")
            tid = r.get("team_id")
            price = float(r.get("price", 0.0))

            if pid in used_ids or pos not in POS_LIMITS:
                continue
            if pos_counts[pos] >= POS_LIMITS[pos]:
                continue
            if tid is not None and team_counts.get(tid, 0) >= 3:
                continue
            if spent + price > budget_millions:
                continue

            rec = dict(r)
            rec["draft_pick"] = True
            squad.append(rec)
            used_ids.add(pid)
            pos_counts[pos] += 1
            if tid is not None:
                team_counts[tid] = team_counts.get(tid, 0) + 1
            spent = round(spent + price, 1)

    meta = {
        "mode": "draft_rules",
        "budget_millions": budget_millions,
        "spent_millions": spent,
        "remaining_bank": round(budget_millions - spent, 1),
        "squad_count": len(squad),
    }
    return squad, meta


def complete_squad_with_rules(
    squad: list,
    all_records: list,
    target_size: int = 15,
    preferred_pos: int = 3,
) -> tuple:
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
            float(r.get("ep_next", 0)),
        ),
        reverse=True,
    )

    added_names = []

    def try_fill(enforce_preferred_pos: bool) -> None:
        nonlocal added_names
        for cand in candidates:
            if len(squad) >= target_size:
                break
            pid = cand.get("id")
            pos = cand.get("pos")
            tid = cand.get("team_id")
            if pid in squad_ids or pos not in POS_LIMITS:
                continue
            if pos_counts[pos] >= POS_LIMITS[pos]:
                continue
            if tid is not None and team_counts.get(tid, 0) >= 3:
                continue
            if enforce_preferred_pos and preferred_pos in POS_LIMITS:
                if pos_counts[preferred_pos] < POS_LIMITS[preferred_pos] and pos != preferred_pos:
                    continue

            record_copy = dict(cand)
            record_copy["auto_filled"] = True
            squad.append(record_copy)
            squad_ids.add(pid)
            pos_counts[pos] += 1
            if tid is not None:
                team_counts[tid] = team_counts.get(tid, 0) + 1
            added_names.append(record_copy.get("name", ""))

    try_fill(enforce_preferred_pos=True)
    if len(squad) < target_size:
        try_fill(enforce_preferred_pos=False)

    return squad, added_names


def resolve_squad_records(team_cfg: dict, elements: list, teams_map: dict) -> tuple:
    elements_map = {e.get("id"): e for e in elements}
    all_records = [build_player_record(e, teams_map) for e in elements]

    raw_ids = team_cfg.get("player_ids", [])
    player_ids = [
        int(x)
        for x in raw_ids
        if isinstance(x, (int, float, str)) and str(x).strip().isdigit()
    ]
    player_names = [
        str(n).strip()
        for n in team_cfg.get("player_names", [])
        if str(n).strip()
    ]

    draft_mode = bool(team_cfg.get("draft_mode", False))
    if draft_mode or (not player_ids and not player_names):
        budget = float(team_cfg.get("squad_budget_millions", 100.0))
        squad, draft_meta = build_starter_squad_by_rules(all_records, budget_millions=budget)
        debug_counts = {
            "elements_total": len(elements),
            "ids_count": len(player_ids),
            "names_count": len(player_names),
            "matched_count": 0,
            "unmatched_names": [],
            "auto_filled_count": len(squad),
            "auto_filled_names": [p.get("name", "") for p in squad],
            "squad_count": len(squad),
            "draft_meta": draft_meta,
        }
        return squad, debug_counts, all_records

    squad = []
    seen_ids = set()
    unmatched_names = []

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
                rec
                for rec in all_records
                if rec.get("id") not in seen_ids
                and (
                    (rec.get("name") or "").lower().replace(".", "").replace("'", "") == cleaned
                    or cleaned in (rec.get("name") or "").lower().replace(".", "").replace("'", "").split()
                )
            ]
            if not matches:
                matches = [
                    rec
                    for rec in all_records
                    if rec.get("id") not in seen_ids
                    and cleaned in (rec.get("name") or "").lower().replace(".", "").replace("'", "")
                ]
            if matches:
                best = sorted(
                    matches,
                    key=lambda r: (float(r.get("score", 0)), float(r.get("ep_next", 0))),
                    reverse=True,
                )[0]
                seen_ids.add(best.get("id"))
                squad.append(best)
            else:
                unmatched_names.append(query)

    matched_count = len(squad)
    squad, auto_filled_names = complete_squad_with_rules(
        squad=squad,
        all_records=all_records,
        target_size=15,
        preferred_pos=3,
    )

    debug_counts = {
        "elements_total": len(elements),
        "ids_count": len(player_ids),
        "names_count": len(player_names),
        "matched_count": matched_count,
        "unmatched_names": unmatched_names,
        "auto_filled_count": len(auto_filled_names),
        "auto_filled_names": auto_filled_names,
        "squad_count": len(squad),
        "draft_meta": {"mode": "manual_plus_rules"},
    }
    return squad, debug_counts, all_records


def build_decision_engine(squad: list, market_top: list, bank_millions: float) -> dict:
    squad_ids = {p.get("id") for p in squad}
    team_counts = {}
    for p in squad:
        tid = p.get("team_id")
        if tid is not None:
            team_counts[tid] = team_counts.get(tid, 0) + 1

    candidates = [p for p in market_top if p.get("id") not in squad_ids]

    sell_target = (
        min(
            squad,
            key=lambda p: (
                float(p.get("score", 0)),
                float(p.get("ep_next", 0)),
                -float(p.get("price", 0)),
            ),
        )
        if squad
        else None
    )

    buy_suggestions = []
    max_budget = None
    if sell_target:
        max_budget = round(float(bank_millions) + float(sell_target.get("price", 0)), 2)
        sell_tid = sell_target.get("team_id")
        same_pos = [
            p
            for p in candidates
            if p.get("pos") == sell_target.get("pos")
            and float(p.get("price", 999)) <= max_budget
            and (
                p.get("team_id") == sell_tid
                or team_counts.get(p.get("team_id"), 0) < 3
            )
        ]
        same_pos.sort(
            key=lambda p: (float(p.get("score", 0)), float(p.get("ep_next", 0))),
            reverse=True,
        )
        for p in same_pos[:3]:
            gain = round(float(p.get("score", 0)) - float(sell_target.get("score", 0)), 2)
            buy_suggestions.append(
                {
                    "id": p.get("id"),
                    "name": p.get("name"),
                    "team_short": p.get("team_short"),
                    "price": p.get("price"),
                    "ep_next": p.get("ep_next"),
                    "score": p.get("score"),
                    "gain_vs_sell": gain,
                    "reason": (
                        f"نفس المركز ({p.get('pos_label')})، ضمن الميزانية (£{max_budget}m) وحد النادي "
                        f"| فرق التقييم: {'+' if gain >= 0 else ''}{gain}"
                    ),
                }
            )

    ready_squad = [p for p in squad if int(p.get("chance", 100)) >= 75]
    captain_pool = ready_squad if len(ready_squad) >= 2 else squad
    ranked = sorted(
        captain_pool,
        key=lambda p: (float(p.get("score", 0)), float(p.get("ep_next", 0))),
        reverse=True,
    )
    captain = ranked[0] if len(ranked) > 0 else None
    vice = ranked[1] if len(ranked) > 1 else None

    risky_count = sum(1 for p in squad if p.get("status") != "a" or int(p.get("chance", 100)) < 75)
    top_gain = buy_suggestions[0]["gain_vs_sell"] if buy_suggestions else 0.0

    analysis_summary = {
        "squad_count": len(squad),
        "risky_players": risky_count,
        "max_upgrade_budget": max_budget if max_budget is not None else round(float(bank_millions), 2),
        "best_transfer_gain": top_gain,
        "verdict": (
            "تشكيلة بلا لاعبين — راجع team.json"
            if not squad
            else (
                f"أولوية البيع: {sell_target.get('name')} (مؤشر {sell_target.get('score')}) "
                f"وأقصى تحسن متوقع: {'+' if top_gain >= 0 else ''}{top_gain}"
            )
        ),
    }

    return {
        "sell": (
            {
                "id": sell_target.get("id"),
                "name": sell_target.get("name"),
                "team_short": sell_target.get("team_short"),
                "price": sell_target.get("price"),
                "ep_next": sell_target.get("ep_next"),
                "score": sell_target.get("score"),
                "chance": sell_target.get("chance"),
                "news": sell_target.get("news"),
                "reason": (
                    f"الأقل من حيث المؤشر المعدّل بالمخاطرة ({sell_target.get('score')}) "
                    f"وجاهزية {sell_target.get('chance')}%"
                ),
            }
            if sell_target
            else None
        ),
        "buy_alternatives": buy_suggestions,
        "captain": captain.get("name") if captain else None,
        "vice_captain": vice.get("name") if vice else None,
        "analysis_summary": analysis_summary,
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

    team_cfg = load_json_file(
        TEAM_FILE,
        {"draft_mode": True, "squad_budget_millions": 100.0, "bank_millions": 0.0, "player_ids": [], "player_names": []},
    )
    bank_millions = float(team_cfg.get("bank_millions", 0.0))

    squad, debug_counts, all_records = resolve_squad_records(team_cfg, elements, teams_map)

    if debug_counts.get("draft_meta", {}).get("mode") == "draft_rules":
        bank_millions = float(debug_counts["draft_meta"].get("remaining_bank", bank_millions))

    market_top = sorted(
        all_records,
        key=lambda p: (float(p.get("score", 0)), float(p.get("ep_next", 0)), float(p.get("form", 0))),
        reverse=True,
    )[:60]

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

    decision_engine = build_decision_engine(squad, market_top, bank_millions)
    cap_name = decision_engine.get("captain") or "—"
    vice_name = decision_engine.get("vice_captain") or "—"
    captain_tip = f"الكابتن المقترح: {cap_name} | النائب: {vice_name}"

    now_iso = datetime.now(timezone.utc).isoformat()
    report = {
        "updated_at": now_iso,
        "bank_millions": bank_millions,
        "alerts": alerts,
        "captain_tip": captain_tip,
        "squad": squad,
        "market_top": market_top,
        "decision_engine": decision_engine,
        "debug_counts": debug_counts,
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
