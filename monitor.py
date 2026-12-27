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
    penalty = 0.0 if status == "a" else (2.5 if status == "d" else 6.0)

    selected_pct = float(p.get("selected_by_percent") or 0.0)
    crowd_bonus = min(1.2, selected_pct / 40.0) * 0.35

    base = (ep * 0.72 + form * 0.28) * (chance / 100.0) + crowd_bonus - penalty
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


def build_starter_squad_by_rules(all_records: list, budget_millions: float = 100.0) -> tuple:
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
        _add_player(squad, r, used_ids, pos_counts, team_counts, "draft_pick")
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
            _add_player(squad, r, used_ids, pos_counts, team_counts, "draft_pick")
            spent = round(spent + price, 1)

    return squad, {
        "mode": "draft_rules",
        "budget_millions": budget_millions,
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
        squad, draft_meta = build_starter_squad_by_rules(all_records, budget_millions=budget)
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


def fetch_squad_news(squad: list, feeds: list = NEWS_FEEDS, limit: int = 12) -> list:
    if not squad or not feeds:
        return []

    keywords = []
    for p in squad:
        name = (p.get("name") or "").strip().lower()
        team = (p.get("team_short") or "").strip().lower()
        if len(name) >= 4:
            keywords.append((name, p.get("name"), p.get("team_short")))
        if team:
            keywords.append((team, p.get("name"), p.get("team_short")))

    items_out = []
    seen_links = set()

    for url in feeds:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (FPL-Radar-Bot)"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                xml_data = resp.read()
            root = ET.fromstring(xml_data)
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_date = (item.findtext("pubDate") or "").strip()
                if not title or link in seen_links:
                    continue

                hay = title.lower()
                matched = next(((p_name, t_short) for kw, p_name, t_short in keywords if kw in hay), None)
                if matched:
                    seen_links.add(link)
                    items_out.append({
                        "title": title,
                        "link": link,
                        "published": pub_date,
                        "player": matched[0],
                        "team_short": matched[1],
                    })
                if len(items_out) >= limit:
                    return items_out
        except Exception:
            continue

    return items_out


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
                upgrades = [
                    c for c in candidates
                    if c.get("pos") == hs.get("pos")
                    and float(c.get("price", 999)) <= unlocked
                    and float(c.get("score", 0)) > float(hs.get("score", 0))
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
                        "reason": f"بيع {hs.get('name')} (£{hs.get('price')}m) لضم {top_u.get('name')} (£{top_u.get('price')}m)",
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
    bootstrap = fetch_json(BOOTSTRAP_URL)
    elements = bootstrap.get("elements", [])
    teams_map = {t.get("id"): t for t in bootstrap.get("teams", [])}

    team_cfg = load_json_file(
        TEAM_FILE,
        {"draft_mode": True, "squad_budget_millions": 100.0, "bank_millions": 0.0, "player_ids": [], "player_names": []},
    )
    bank_millions = float(team_cfg.get("bank_millions", 0.0))

    squad, debug_counts, all_records = resolve_squad_records(team_cfg, elements, teams_map)
    draft_meta = debug_counts.get("draft_meta", {})
    if draft_meta.get("mode") == "draft_rules":
        bank_millions = float(draft_meta.get("remaining_bank", bank_millions))

    market_top = sorted(
        all_records,
        key=lambda p: (float(p.get("score", 0)), float(p.get("total_points", 0)), float(p.get("form", 0))),
        reverse=True,
    )[:60]

    prev_state = load_json_file(STATE_FILE, {})
    prev_statuses = prev_state.get("statuses", {})
    seen_news_links = set(prev_state.get("seen_news_links", []))

    current_statuses, alerts = {}, []
    for p in squad:
        pid_str = str(p.get("id"))
        st = p.get("status")
        current_statuses[pid_str] = st
        if prev_statuses.get(pid_str) and prev_statuses.get(pid_str) != st and st != "a":
            alerts.append(f"{p.get('name')} ({p.get('team_short')}): {p.get('status_label')} - {p.get('news')}")

    news_feed = fetch_squad_news(squad)
    for n in news_feed:
        link = n.get("link")
        if link and link not in seen_news_links:
            seen_news_links.add(link)
            alerts.append(f"[خبر] {n.get('player')} ({n.get('team_short')}): {n.get('title')}")

    decision_engine = build_decision_engine(squad, all_records, bank_millions, draft_meta)
    cap_name = decision_engine.get("captain") or "—"
    vice_name = decision_engine.get("vice_captain") or "—"

    now_iso = datetime.now(timezone.utc).isoformat()
    save_json_file(REPORT_FILE, {
        "updated_at": now_iso,
        "bank_millions": bank_millions,
        "alerts": alerts,
        "news_feed": news_feed,
        "captain_tip": f"الكابتن المقترح: {cap_name} | النائب: {vice_name}",
        "squad": squad,
        "market_top": market_top,
        "decision_engine": decision_engine,
        "debug_counts": debug_counts,
    })
    save_json_file(STATE_FILE, {
        "updated_at": now_iso,
        "statuses": current_statuses,
        "seen_news_links": list(seen_news_links)[-200:],
    })

    if alerts:
        send_telegram_if_configured("FPL Radar Alerts:\n" + "\n".join(alerts))


if __name__ == "__main__":
    main()
