import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE_URL = "https://fantasy.premierleague.com/api"
USER_AGENT = "PitchIQ/2.0 (+https://ayoublbg.github.io)"

USER_ENTRY_ID = int(os.getenv("FPL_ENTRY_ID", "11484432"))
RIVAL_ENTRY_ID = int(os.getenv("FPL_RIVAL_ID", "11497611"))

REPORT_PATH = Path(os.getenv("REPORT_PATH", "latest_report.json"))
MEMORY_PATH = Path(os.getenv("MEMORY_PATH", "learning_memory.json"))

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()


def fetch_json(url: str, retries: int = 3, timeout: int = 20) -> Optional[Any]:
    for attempt in range(retries):
        try:
            req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError):
            if attempt < retries - 1:
                time.sleep(1.2 * (attempt + 1))
    return None


def load_json_file(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return json.loads(json.dumps(default))
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else json.loads(json.dumps(default))
    except Exception:
        return json.loads(json.dumps(default))


def save_json_file(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def default_memory() -> Dict[str, Any]:
    return {
        "version": 1,
        "weights": {
            "availability": 1.0,
            "stability": 1.0,
            "fixtures": 1.0,
            "differential": 1.0,
        },
        "stats": {
            "evaluated_gws": 0,
            "captain_hits": 0,
            "captain_total": 0,
            "transfer_regret_sum": 0.0,
            "bench_waste_sum": 0.0,
            "risk_alert_hits": 0,
            "risk_alert_total": 0,
        },
        "last_error_type": "none",
        "gw_records": {},
        "pending_decisions": {},
    }


def detect_current_event(events: List[Dict[str, Any]]) -> Tuple[int, int]:
    current_gw = None
    next_gw = None
    for ev in events:
        if ev.get("is_current"):
            current_gw = ev.get("id")
        if ev.get("is_next"):
            next_gw = ev.get("id")
    if current_gw is None:
        finished = [ev.get("id") for ev in events if ev.get("finished")]
        current_gw = max(finished) if finished else 1
    if next_gw is None:
        next_gw = min(current_gw + 1, 38)
    return int(current_gw), int(next_gw)


def build_team_fixtures(
    team_id: int,
    fixtures: List[Dict[str, Any]],
    teams_by_id: Dict[int, Dict[str, Any]],
    start_gw: int,
    horizon: int = 3,
) -> List[Dict[str, Any]]:
    upcoming = []
    for fx in fixtures:
        ev = fx.get("event")
        if ev is None or ev < start_gw or ev >= start_gw + horizon:
            continue
        if fx.get("team_h") == team_id:
            opp = teams_by_id.get(fx.get("team_a"), {})
            upcoming.append({
                "gw": ev,
                "opp": opp.get("short_name", "UNK"),
                "is_home": True,
                "fdr": fx.get("team_h_difficulty", 3),
            })
        elif fx.get("team_a") == team_id:
            opp = teams_by_id.get(fx.get("team_h"), {})
            upcoming.append({
                "gw": ev,
                "opp": opp.get("short_name", "UNK"),
                "is_home": False,
                "fdr": fx.get("team_a_difficulty", 3),
            })
    upcoming.sort(key=lambda x: x["gw"])
    return upcoming


def estimate_ep_3gw(player: Dict[str, Any], next_3: List[Dict[str, Any]], weights: Dict[str, float]) -> float:
    form = float(player.get("form") or 0.0)
    ppg = float(player.get("points_per_game") or 0.0)
    status = player.get("status", "a")
    chance = player.get("chance_of_playing_next_round")
    if chance is None:
        chance = 100 if status == "a" else 0
    avail_factor = max(0.0, min(1.0, float(chance) / 100.0))

    base_per_gw = (0.55 * form) + (0.45 * ppg)
    if not next_3:
        return round(base_per_gw * 3.0 * avail_factor, 2)

    total = 0.0
    for fx in next_3:
        fdr = int(fx.get("fdr") or 3)
        fdr_mult = {1: 1.25, 2: 1.12, 3: 1.0, 4: 0.88, 5: 0.76}.get(fdr, 1.0)
        home_bonus = 1.05 if fx.get("is_home") else 0.97
        total += base_per_gw * fdr_mult * home_bonus * weights.get("fixtures", 1.0)

    total *= (0.75 + 0.25 * avail_factor) if status == "a" else avail_factor
    return round(total, 2)


def player_risk_flag(player: Dict[str, Any], recent_minutes: List[int]) -> Optional[Dict[str, str]]:
    status = player.get("status", "a")
    news = (player.get("news") or "").strip()
    if status in ("i", "s", "u", "d"):
        label = {"i": "مصاب", "s": "موقوف", "u": "غير متاح", "d": "شك في الجاهزية"}.get(status, "تنبيه")
        return {"type": status, "label": label, "detail": news or label}
    if len(recent_minutes) >= 2 and recent_minutes[-1] == 0 and recent_minutes[-2] == 0:
        return {"type": "mins", "label": "دقائق 0", "detail": "غاب عن آخر مباراتين"}
    if recent_minutes and recent_minutes[-1] < 45 and float(player.get("minutes") or 0) > 200:
        return {"type": "rot", "label": "تدوير", "detail": f"لعب {recent_minutes[-1]} دقيقة في آخر مباراة"}
    return None


def evaluate_previous_gw(
    memory: Dict[str, Any],
    gw: int,
    elements_by_id: Dict[int, Dict[str, Any]],
    user_picks_data: Optional[Dict[str, Any]],
    rival_picks_data: Optional[Dict[str, Any]],
) -> None:
    pending = memory.get("pending_decisions", {})
    key = str(gw)
    if key not in pending or memory.get("gw_records", {}).get(key):
        return
    if not user_picks_data:
        return

    rec = pending[key]
    picks = user_picks_data.get("picks", [])
    live_pts_map = {
        pid: int(elements_by_id.get(pid, {}).get("event_points") or 0)
        for pid in [p.get("element") for p in picks]
    }

    # 1. Captain evaluation
    cap_id = rec.get("captain_id")
    cap_pts = live_pts_map.get(cap_id, 0)
    max_pts = max(live_pts_map.values()) if live_pts_map else 0
    stats = memory["stats"]
    weights = memory["weights"]

    if cap_id:
        stats["captain_total"] += 1
        if cap_pts >= max_pts:
            stats["captain_hits"] += 1

    # 2. Bench waste
    bench_pts = sum(live_pts_map.get(p.get("element"), 0) for p in picks if p.get("position", 1) > 11)
    stats["bench_waste_sum"] += bench_pts

    # 3. Risk alert accuracy
    flagged = rec.get("flagged_players", [])
    for item in flagged:
        pid = item.get("id")
        pts = live_pts_map.get(pid, 0)
        stats["risk_alert_total"] += 1
        if pts <= 2:
            stats["risk_alert_hits"] += 1

    # 4. Transfer regret (if a transfer recommendation existed)
    tr = rec.get("transfer_rec")
    regret = 0.0
    if tr and tr.get("out_id") and tr.get("in_id"):
        out_pts = float(elements_by_id.get(tr["out_id"], {}).get("event_points") or 0)
        in_pts = float(elements_by_id.get(tr["in_id"], {}).get("event_points") or 0)
        hit = 4.0 if tr.get("hit") else 0.0
        diff = (in_pts - out_pts) - hit
        if diff < 0:
            regret = abs(diff)
            stats["transfer_regret_sum"] += regret

    stats["evaluated_gws"] += 1

    # Bounded weight calibration (max step +-0.08 per GW)
    step = 0.08
    if regret > 4.0:
        weights["stability"] = round(min(1.35, weights["stability"] + step), 2)
        memory["last_error_type"] = "transfer_regret"
    if stats["risk_alert_total"] >= 3:
        hit_rate = stats["risk_alert_hits"] / stats["risk_alert_total"]
        if hit_rate < 0.45:
            weights["availability"] = round(max(0.75, weights["availability"] - step), 2)
            memory["last_error_type"] = "false_risk_alert"
        elif hit_rate > 0.75:
            weights["availability"] = round(min(1.35, weights["availability"] + step), 2)
    if bench_pts >= 10:
        weights["fixtures"] = round(min(1.30, weights["fixtures"] + 0.05), 2)
        memory["last_error_type"] = "bench_waste"

    rival_pts = None
    if rival_picks_data:
        rival_pts = rival_picks_data.get("entry_history", {}).get("points")

    memory["gw_records"][key] = {
        "gw": gw,
        "captain_id": cap_id,
        "captain_pts": cap_pts,
        "max_squad_pts": max_pts,
        "bench_pts": bench_pts,
        "transfer_regret": round(regret, 2),
        "rival_pts": rival_pts,
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
    }


def send_telegram_if_needed(message: str, should_send: bool) -> None:
    if not should_send or not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = json.dumps({"chat_id": TELEGRAM_CHAT_ID, "text": message}).encode("utf-8")
    try:
        req = Request(url, data=payload, headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=15):
            pass
    except Exception:
        pass


def main() -> None:
    bootstrap = fetch_json(f"{BASE_URL}/bootstrap-static/")
    if not bootstrap:
        raise RuntimeError("تعذر جلب بيانات bootstrap-static من FPL")

    elements = bootstrap.get("elements", [])
    teams = bootstrap.get("teams", [])
    events = bootstrap.get("events", [])
    fixtures = fetch_json(f"{BASE_URL}/fixtures/") or []

    elements_by_id = {int(e["id"]): e for e in elements}
    teams_by_id = {int(t["id"]): t for t in teams}
    current_gw, next_gw = detect_current_event(events)

    memory = load_json_file(MEMORY_PATH, default_memory())
    weights = memory["weights"]

    user_entry = fetch_json(f"{BASE_URL}/entry/{USER_ENTRY_ID}/") or {}
    rival_entry = fetch_json(f"{BASE_URL}/entry/{RIVAL_ENTRY_ID}/") or {}
    user_history = fetch_json(f"{BASE_URL}/entry/{USER_ENTRY_ID}/history/") or {}
    rival_history = fetch_json(f"{BASE_URL}/entry/{RIVAL_ENTRY_ID}/history/") or {}

    user_picks_resp = fetch_json(f"{BASE_URL}/entry/{USER_ENTRY_ID}/event/{current_gw}/picks/")
    rival_picks_resp = fetch_json(f"{BASE_URL}/entry/{RIVAL_ENTRY_ID}/event/{current_gw}/picks/")

    # Evaluate previous GW if pending
    if current_gw > 1:
        prev_picks = fetch_json(f"{BASE_URL}/entry/{USER_ENTRY_ID}/event/{current_gw - 1}/picks/")
        prev_rival_picks = fetch_json(f"{BASE_URL}/entry/{RIVAL_ENTRY_ID}/event/{current_gw - 1}/picks/")
        evaluate_previous_gw(memory, current_gw - 1, elements_by_id, prev_picks, prev_rival_picks)

    picks_list = (user_picks_resp or {}).get("picks", [])
    rival_picks_list = (rival_picks_resp or {}).get("picks", [])
    user_ids = {int(p["element"]) for p in picks_list}
    rival_ids = {int(p["element"]) for p in rival_picks_list}

    # Fetch element-summary for user squad (with safe fallback)
    recent_minutes_map: Dict[int, List[int]] = {}
    for pid in user_ids:
        summary = fetch_json(f"{BASE_URL}/element-summary/{pid}/")
        if summary and isinstance(summary.get("history"), list):
            mins = [int(h.get("minutes") or 0) for h in summary["history"][-3:]]
            recent_minutes_map[pid] = mins
        else:
            recent_minutes_map[pid] = []

    squad_cards: List[Dict[str, Any]] = []
    flagged_players: List[Dict[str, Any]] = []
    total_ep_3gw = 0.0

    for p in picks_list:
        pid = int(p["element"])
        el = elements_by_id.get(pid, {})
        team_id = int(el.get("team") or 0)
        team = teams_by_id.get(team_id, {})
        next_3 = build_team_fixtures(team_id, fixtures, teams_by_id, next_gw, horizon=3)
        ep_3gw = estimate_ep_3gw(el, next_3, weights)
        mins = recent_minutes_map.get(pid, [])
        risk = player_risk_flag(el, mins)

        pos_num = int(p.get("position") or 1)
        is_starter = pos_num <= 11
        if is_starter:
            total_ep_3gw += ep_3gw

        if risk:
            flagged_players.append({"id": pid, "name": el.get("web_name"), **risk})

        card = {
            "id": pid,
            "code": el.get("code"),
            "name": el.get("web_name", str(pid)),
            "team_id": team_id,
            "team_short": team.get("short_name", ""),
            "element_type": int(el.get("element_type") or 0),
            "position": pos_num,
            "is_starter": is_starter,
            "is_captain": bool(p.get("is_captain")),
            "is_vice_captain": bool(p.get("is_vice_captain")),
            "multiplier": int(p.get("multiplier") or 1),
            "points": int(el.get("event_points") or 0),
            "price": round(float(el.get("now_cost") or 0) / 10.0, 1),
            "ep_3gw": ep_3gw,
            "minutes_last_3": mins,
            "next_3": next_3,
            "risk": risk,
            "is_differential": pid not in rival_ids,
        }
        squad_cards.append(card)

    squad_cards.sort(key=lambda x: x["position"])

    # Reference metrics (no contradictions)
    current_event_obj = next((e for e in events if int(e["id"]) == current_gw), {})
    avg_points = int(current_event_obj.get("average_entry_score") or 0)

    entry_hist = (user_picks_resp or {}).get("entry_history", {})
    rival_hist = (rival_picks_resp or {}).get("entry_history", {})
    user_points = int(entry_hist.get("points") or 0)
    rival_points = int(rival_hist.get("points") or 0)
    bank_m = round(float(entry_hist.get("bank") or 0) / 10.0, 1)
    free_transfers = int((user_picks_resp or {}).get("automatic_subs_count") == -1) or int(
        user_entry.get("summary_event_transfers") is not None
    )
    # Use bank & entry overall points reliably
    user_total = int(user_entry.get("summary_overall_points") or 0)
    rival_total = int(rival_entry.get("summary_overall_points") or 0)
    overall_gap = user_total - rival_total
    gw_gap = user_points - rival_points

    # Captaincy plan (Safe vs Differential)
    starters = [c for c in squad_cards if c["is_starter"]]
    safe_cap = max(starters, key=lambda c: (c["ep_3gw"], -1 if c["risk"] else 0)) if starters else None
    diff_candidates = [c for c in starters if c["is_differential"]]
    diff_cap = (
        max(diff_candidates, key=lambda c: (c["ep_3gw"], -1 if c["risk"] else 0))
        if diff_candidates
        else safe_cap
    )

    # Best budget-aware transfer suggestion (out from squad -> in from pool)
    transfer_rec = None
    if squad_cards:
        worst_out = min(
            squad_cards,
            key=lambda c: (c["ep_3gw"] - (4.0 if c["risk"] else 0.0)),
        )
        max_budget = worst_out["price"] + bank_m
        candidates = []
        for el in elements:
            pid = int(el["id"])
            if pid in user_ids:
                continue
            if int(el.get("element_type") or 0) != worst_out["element_type"]:
                continue
            price = round(float(el.get("now_cost") or 0) / 10.0, 1)
            if price > max_budget:
                continue
            tid = int(el.get("team") or 0)
            next_3 = build_team_fixtures(tid, fixtures, teams_by_id, next_gw, horizon=3)
            ep_in = estimate_ep_3gw(el, next_3, weights)
            candidates.append((ep_in, pid, el.get("web_name"), price))
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            best_in_ep, best_in_id, best_in_name, best_in_price = candidates[0]
            gain = round(best_in_ep - worst_out["ep_3gw"], 2)
            if gain >= 1.2 or worst_out["risk"] is not None:
                transfer_rec = {
                    "action": "replace",
                    "out_id": worst_out["id"],
                    "out_name": worst_out["name"],
                    "out_price": worst_out["price"],
                    "in_id": best_in_id,
                    "in_name": best_in_name,
                    "in_price": best_in_price,
                    "ep_gain_3gw": gain,
                    "hit": False,
                    "reason": (
                        f"معالجة خطر ({worst_out['risk']['label']})"
                        if worst_out["risk"]
                        else f"تحسن متوقع +{gain} خلال 3 جولات ضمن الميزانية"
                    ),
                }

    # Build concise, non-contradictory executive verdict
    if flagged_players:
        top_risk = flagged_players[0]
        headline = f"انتبه لجاهزية {top_risk['name']} ({top_risk['label']})"
    elif transfer_rec:
        headline = f"أولوية التبديل: {transfer_rec['out_name']} ← {transfer_rec['in_name']}"
    else:
        headline = "التشكيلة مستقرة — احتفظ بتبديلك وراقب الفارق"

    # Credibility summary from memory
    st = memory["stats"]
    cap_rate = f"{st['captain_hits']}/{st['captain_total']}" if st["captain_total"] else "قيد البناء"
    risk_rate = (
        f"{int((st['risk_alert_hits'] / st['risk_alert_total']) * 100)}%"
        if st["risk_alert_total"]
        else "قيد البناء"
    )

    # Save pending decision for next GW evaluation
    memory["pending_decisions"][str(current_gw)] = {
        "gw": current_gw,
        "captain_id": safe_cap["id"] if safe_cap else None,
        "flagged_players": flagged_players,
        "transfer_rec": transfer_rec,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    save_json_file(MEMORY_PATH, memory)

    # Differentials lists
    user_diffs = [c["name"] for c in squad_cards if c["is_differential"]]
    rival_diffs = [
        elements_by_id.get(pid, {}).get("web_name", str(pid))
        for pid in sorted(rival_ids - user_ids)
    ]

    # Previous report comparison for conditional Telegram alert
    prev_report = load_json_file(REPORT_PATH, {})
    prev_gw_gap = prev_report.get("comparison", {}).get("gw_gap", gw_gap)
    gap_shifted = abs(gw_gap - int(prev_gw_gap)) >= 6
    should_notify = bool(flagged_players) or (transfer_rec is not None) or gap_shifted

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "current_gw": current_gw,
        "next_gw": next_gw,
        "user": {
            "entry_id": USER_ENTRY_ID,
            "name": user_entry.get("name", "My Team"),
            "points": user_points,
            "overall_points": user_total,
            "bank": bank_m,
            "ep_3gw_starters": round(total_ep_3gw, 2),
        },
        "rival": {
            "entry_id": RIVAL_ENTRY_ID,
            "name": rival_entry.get("name", "Rival"),
            "points": rival_points,
            "overall_points": rival_total,
        },
        "average_points": avg_points,
        "comparison": {
            "gw_gap": gw_gap,
            "overall_gap": overall_gap,
            "user_diffs": user_diffs,
            "rival_diffs": rival_diffs,
        },
        "decision": {
            "headline": headline,
            "safe_captain": safe_cap["name"] if safe_cap else None,
            "diff_captain": diff_cap["name"] if diff_cap else None,
            "transfer_rec": transfer_rec,
            "flagged_players": flagged_players,
        },
        "credibility": {
            "evaluated_gws": st["evaluated_gws"],
            "captain_accuracy": cap_rate,
            "risk_alert_accuracy": risk_rate,
            "transfer_regret_sum": round(st["transfer_regret_sum"], 2),
            "bench_waste_sum": st["bench_waste_sum"],
            "weights": weights,
        },
        "squad": squad_cards,
        "history": {
            "current": user_history.get("current", [])[-6:],
            "rival_current": rival_history.get("current", [])[-6:],
        },
    }

    save_json_file(REPORT_PATH, report)

    tg_msg = (
        f"Pitch IQ — GW{current_gw} → GW{next_gw}\n"
        f"{headline}\n"
        f"نقاطك: {user_points} | المنافس: {rival_points} (فارق {gw_gap:+d}) | المتوسط: {avg_points}\n"
        f"الشارة الآمنة: {report['decision']['safe_captain']} | الفارق: {report['decision']['diff_captain']}"
    )
    send_telegram_if_needed(tg_msg, should_notify)


if __name__ == "__main__":
    main()
