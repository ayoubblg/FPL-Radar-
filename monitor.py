import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FIXTURES_URL = "https://fantasy.premierleague.com/api/fixtures/"

ENTRY_ID = int(os.environ.get("FPL_ENTRY_ID", "11484432"))
RIVAL_ID = int(os.environ.get("FPL_RIVAL_ID", "11497611"))
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

REPORT_FILE = "latest_report.json"
MEMORY_FILE = "learning_memory.json"
MINUTES_CACHE_FILE = "minutes_cache.json"
MINUTES_CACHE_TTL_SEC = 24 * 60 * 60

_SUMMARY_CACHE: Dict[int, List[int]] = {}
_SUMMARY_FAILURES = 0
_SUMMARY_DISABLED = False


def fetch_json(url: str, timeout: int = 15) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 PitchIQ/1.5"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_json_safe(url: str, default: Any, timeout: int = 8) -> Any:
    try:
        return fetch_json(url, timeout=timeout)
    except Exception:
        return default


def load_json_safe(path: str, default: Any) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path: str, data: Any) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_current_and_next_gw(events: List[Dict[str, Any]]) -> tuple[int, int]:
    current_gw = 1
    for ev in events:
        if ev.get("is_current"):
            current_gw = int(ev["id"])
            break
    else:
        for ev in events:
            if ev.get("finished"):
                current_gw = int(ev["id"])
    next_gw = min(38, current_gw + 1)
    for ev in events:
        if ev.get("is_next"):
            next_gw = int(ev["id"])
            break
    return current_gw, next_gw


def build_risk(el: Dict[str, Any]) -> Optional[Dict[str, str]]:
    status = (el.get("status") or "").lower()
    chance = el.get("chance_of_playing_next_round")
    news = (el.get("news") or "").strip()

    if status == "i":
        return {"type": "i", "label": "إصابة", "detail": news or "غير متاح"}
    if status == "s":
        return {"type": "s", "label": "إيقاف", "detail": news or "موقوف"}
    if status == "u":
        return {"type": "u", "label": "غير متاح", "detail": news or "خارج الحسابات"}
    if chance is not None and int(chance) <= 50:
        return {"type": "d", "label": f"شك {chance}%", "detail": news or "جاهزية غير مؤكدة"}
    return None


def build_next_3_fixtures(
    team_id: int,
    fixtures: List[Dict[str, Any]],
    teams_by_id: Dict[int, Dict[str, Any]],
    next_gw: int,
) -> List[Dict[str, Any]]:
    upcoming = []
    for fx in fixtures:
        ev = fx.get("event")
        if ev is None or int(ev) < next_gw:
            continue
        if int(fx.get("team_h", -1)) == team_id:
            opp_id = int(fx["team_a"])
            upcoming.append({
                "gw": int(ev),
                "opp": teams_by_id.get(opp_id, {}).get("short_name", "OPP"),
                "is_home": True,
                "fdr": int(fx.get("team_h_difficulty") or 3),
            })
        elif int(fx.get("team_a", -1)) == team_id:
            opp_id = int(fx["team_h"])
            upcoming.append({
                "gw": int(ev),
                "opp": teams_by_id.get(opp_id, {}).get("short_name", "OPP"),
                "is_home": False,
                "fdr": int(fx.get("team_a_difficulty") or 3),
            })
    upcoming.sort(key=lambda x: x["gw"])
    return upcoming[:3]


def fetch_last_3_minutes(
    player_id: int,
    current_gw: int,
    fallback_el: Dict[str, Any],
    disk_cache: Dict[str, Any],
    now_ts: float,
) -> tuple[List[int], str]:
    global _SUMMARY_FAILURES, _SUMMARY_DISABLED

    if player_id in _SUMMARY_CACHE:
        return _SUMMARY_CACHE[player_id], "mem_cache"

    key = str(player_id)
    entry = disk_cache.get(key)
    if isinstance(entry, dict):
        ts = float(entry.get("fetched_at") or 0.0)
        cached_gw = int(entry.get("gw") or 0)
        mins = entry.get("mins")
        if isinstance(mins, list) and mins and cached_gw == current_gw and (now_ts - ts) < MINUTES_CACHE_TTL_SEC:
            clean_mins = [int(x) for x in mins]
            _SUMMARY_CACHE[player_id] = clean_mins
            return clean_mins, "disk_cache"

    if not _SUMMARY_DISABLED:
        data = fetch_json_safe(f"https://fantasy.premierleague.com/api/element-summary/{player_id}/", None, timeout=6)
        if isinstance(data, dict) and isinstance(data.get("history"), list):
            hist = data.get("history") or []
            recent = [h for h in hist if int(h.get("round") or 0) <= current_gw]
            recent.sort(key=lambda h: int(h.get("round") or 0))
            mins = [int(h.get("minutes") or 0) for h in recent[-3:]]
            if mins:
                _SUMMARY_CACHE[player_id] = mins
                disk_cache[key] = {"gw": current_gw, "fetched_at": now_ts, "mins": mins}
                return mins, "api"
        else:
            _SUMMARY_FAILURES += 1
            if _SUMMARY_FAILURES >= 3:
                _SUMMARY_DISABLED = True

    if isinstance(entry, dict) and isinstance(entry.get("mins"), list) and entry.get("mins"):
        clean_mins = [int(x) for x in entry["mins"]]
        _SUMMARY_CACHE[player_id] = clean_mins
        return clean_mins, "stale_cache"

    total_mins = int(fallback_el.get("minutes") or 0)
    if total_mins > 0 and current_gw > 0:
        est = min(90, round(total_mins / max(1, current_gw)))
        mins = [est]
    else:
        mins = []
    _SUMMARY_CACHE[player_id] = mins
    return mins, "fallback"


def estimate_ep_3gw(el: Dict[str, Any], next_3: List[Dict[str, Any]], weights: Dict[str, float]) -> float:
    ep_next = float(el.get("ep_next") or 0.0)
    form = float(el.get("form") or 0.0)
    fdr_factor = 1.0
    if next_3:
        avg_fdr = sum(x["fdr"] for x in next_3) / len(next_3)
        fdr_factor = max(0.75, min(1.25, 1.0 + (3.0 - avg_fdr) * 0.08))
    base = (ep_next * 1.85 + form * 0.45) * fdr_factor
    ep_mult = float(weights.get("ep_multiplier", 1.0))
    return round(max(0.0, base * ep_mult), 2)


def calc_bench_order(bench_cards: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    def score(c: Dict[str, Any]):
        risk = c.get("risk")
        penalty = 2 if (risk and risk.get("type") in ("i", "s", "u")) else (1 if risk else 0)
        mins = c.get("minutes_last_3") or []
        last_min = mins[-1] if mins else 0
        return (-penalty, 1 if last_min >= 45 else 0, float(c.get("ep_3gw") or 0.0))

    ordered = sorted(bench_cards, key=score, reverse=True)
    out = []
    for idx, c in enumerate(ordered, start=1):
        risk = c.get("risk")
        out.append({
            "order": idx,
            "id": c["id"],
            "name": c["name"],
            "ep_3gw": c["ep_3gw"],
            "reason": f"خطر: {risk['label']}" if risk else f"متوقع 3 جولات: {c['ep_3gw']}",
        })
    return out


def calc_captain_matrix(starters: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not starters:
        return {"safe": None, "differential": None}
    safe = max(
        starters,
        key=lambda c: (0 if c.get("risk") else 1, float(c.get("ep_3gw") or 0.0), 0 if c.get("is_differential") else 1),
    )
    diffs = [c for c in starters if c.get("is_differential")]
    diff = max(diffs, key=lambda c: (0 if c.get("risk") else 1, float(c.get("ep_3gw") or 0.0))) if diffs else safe
    return {
        "safe": {"id": safe["id"], "name": safe["name"], "ep_3gw": safe["ep_3gw"], "why": "أمان الدقائق والجدول"},
        "differential": {"id": diff["id"], "name": diff["name"], "ep_3gw": diff["ep_3gw"], "why": "خيار هجومي بديل"},
    }


def calc_transfer_advice(
    squad_cards: List[Dict[str, Any]],
    elements_by_id: Dict[int, Dict[str, Any]],
    fixtures: List[Dict[str, Any]],
    teams_by_id: Dict[int, Dict[str, Any]],
    next_gw: int,
    bank_m: float,
    weights: Dict[str, float],
) -> Dict[str, Any]:
    owned_ids = {int(c["id"]) for c in squad_cards}
    team_counts: Dict[int, int] = {}
    for c in squad_cards:
        tid = int(c.get("team_id") or 0)
        team_counts[tid] = team_counts.get(tid, 0) + 1

    candidates = []
    ranked_out = sorted(
        squad_cards,
        key=lambda c: (float(c.get("ep_3gw") or 0.0) - (4.0 if c.get("risk") else 0.0)),
    )[:3]

    for out_c in ranked_out:
        pos = int(out_c["element_type"])
        out_tid = int(out_c.get("team_id") or 0)
        max_price = float(out_c["price"]) + bank_m
        best_in = None

        for pid, el in elements_by_id.items():
            if pid in owned_ids or int(el.get("element_type") or 0) != pos:
                continue
            in_tid = int(el.get("team") or 0)
            if in_tid != out_tid and team_counts.get(in_tid, 0) >= 3:
                continue
            price = round(float(el.get("now_cost") or 0) / 10.0, 1)
            if price > max_price:
                continue
            fx = build_next_3_fixtures(in_tid, fixtures, teams_by_id, next_gw)
            ep_in = estimate_ep_3gw(el, fx, weights)
            if best_in is None or ep_in > best_in["ep_3gw"]:
                best_in = {"id": pid, "name": el.get("web_name", str(pid)), "price": price, "ep_3gw": ep_in}

        if best_in:
            gain = round(best_in["ep_3gw"] - float(out_c.get("ep_3gw") or 0.0), 2)
            candidates.append({
                "out_id": out_c["id"],
                "out_name": out_c["name"],
                "out_price": out_c["price"],
                "in_id": best_in["id"],
                "in_name": best_in["name"],
                "in_price": best_in["price"],
                "ep_gain_3gw": gain,
                "hit_net_3gw": round(gain - 4.0, 2),
                "has_risk": bool(out_c.get("risk")),
            })

    candidates.sort(key=lambda x: (x["has_risk"], x["ep_gain_3gw"]), reverse=True)
    primary = candidates[0] if candidates else None
    recommend_hit = bool(primary and primary["has_risk"] and primary["hit_net_3gw"] >= 2.5)
    return {"primary": primary, "recommend_hit": recommend_hit, "candidates": candidates[:3]}


def extract_chips_used(entry_info: Dict[str, Any], history_data: Dict[str, Any], current_gw: int) -> List[str]:
    half = 1 if current_gw <= 19 else 2
    used: List[str] = []

    for ch in history_data.get("chips") or []:
        name = str(ch.get("name") or "").lower()
        ev = int(ch.get("event") or 0)
        ch_half = 1 if ev <= 19 else 2
        if name and ch_half == half and name not in used:
            used.append(name)

    if not used:
        for ch in entry_info.get("chips") or []:
            name = str(ch.get("name") or "").lower()
            if name and name not in used:
                used.append(name)

    return used


def calc_chips_guard(current_gw: int, chips_used: List[str]) -> Dict[str, Any]:
    used = {str(x).lower() for x in chips_used}
    all_chips = ["wildcard", "freehit", "bboost", "3xc"]
    remaining = [c for c in all_chips if c not in used]
    half_end = 19 if current_gw <= 19 else 38
    left_in_half = max(0, half_end - current_gw)
    warning = None
    if left_in_half <= 2 and remaining:
        if left_in_half == 1:
            rem_txt = "جولة واحدة"
        elif left_in_half == 2:
            rem_txt = "جولتان"
        else:
            rem_txt = "آخر جولة"
        warning = f"تبقّت {rem_txt} على إغلاق النصف {'الأول' if half_end == 19 else 'الثاني'}؛ خواص متبقية: {', '.join(remaining)}"
    return {
        "half": 1 if current_gw <= 19 else 2,
        "gws_left_in_half": left_in_half,
        "chips_used_this_half": sorted(used),
        "remaining_chips": remaining,
        "warning": warning,
    }


def build_squad_cards(
    picks_data: Dict[str, Any],
    other_ids: set[int],
    elements_by_id: Dict[int, Dict[str, Any]],
    teams_by_id: Dict[int, Dict[str, Any]],
    fixtures: List[Dict[str, Any]],
    live_pts: Dict[int, int],
    next_gw: int,
    current_gw: int,
    weights: Dict[str, float],
    disk_cache: Dict[str, Any],
    now_ts: float,
    cache_sources: Dict[str, int],
) -> tuple[List[Dict[str, Any]], List[str]]:
    cards: List[Dict[str, Any]] = []
    diffs: List[str] = []

    for pick in picks_data.get("picks", []):
        pid = int(pick["element"])
        el = elements_by_id.get(pid, {})
        tid = int(el.get("team") or 0)
        next_3 = build_next_3_fixtures(tid, fixtures, teams_by_id, next_gw)
        avg_fdr = round(sum(x["fdr"] for x in next_3) / len(next_3), 2) if next_3 else 3.0
        risk = build_risk(el)
        ep_3gw = estimate_ep_3gw(el, next_3, weights)
        mins_3, mins_src = fetch_last_3_minutes(pid, current_gw, el, disk_cache, now_ts)
        cache_sources[mins_src] = cache_sources.get(mins_src, 0) + 1
        is_diff = pid not in other_ids
        name = el.get("web_name", str(pid))
        if is_diff:
            diffs.append(name)

        cards.append({
            "id": pid,
            "name": name,
            "team_id": tid,
            "team_short": teams_by_id.get(tid, {}).get("short_name", ""),
            "element_type": int(el.get("element_type") or 0),
            "price": round(float(el.get("now_cost") or 0) / 10.0, 1),
            "form": float(el.get("form") or 0.0),
            "selected_by": float(el.get("selected_by_percent") or 0.0),
            "avg_fdr": avg_fdr,
            "points": live_pts.get(pid, 0),
            "multiplier": int(pick.get("multiplier") or 1),
            "is_starter": int(pick.get("position") or 15) <= 11,
            "is_captain": bool(pick.get("is_captain")),
            "is_vice_captain": bool(pick.get("is_vice_captain")),
            "is_differential": is_diff,
            "risk": risk,
            "ep_3gw": ep_3gw,
            "minutes_last_3": mins_3,
            "next_3": next_3,
        })

    return cards, diffs


def build_account_bundle(
    account_id: int,
    entry_info: Dict[str, Any],
    picks_data: Dict[str, Any],
    history_data: Dict[str, Any],
    squad_cards: List[Dict[str, Any]],
    diffs: List[str],
    elements_by_id: Dict[int, Dict[str, Any]],
    fixtures: List[Dict[str, Any]],
    teams_by_id: Dict[int, Dict[str, Any]],
    next_gw: int,
    current_gw: int,
    weights: Dict[str, float],
) -> Dict[str, Any]:
    pts = int((picks_data.get("entry_history") or {}).get("points") or 0)
    overall_pts = int(entry_info.get("summary_overall_points") or 0)
    bank_m = round(float((picks_data.get("entry_history") or {}).get("bank") or 0) / 10.0, 1)
    chips_used = extract_chips_used(entry_info, history_data, current_gw)
    chips_guard = calc_chips_guard(current_gw, chips_used)

    starters = [c for c in squad_cards if c["is_starter"]]
    bench = [c for c in squad_cards if not c["is_starter"]]
    bench_order = calc_bench_order(bench)
    captain_matrix = calc_captain_matrix(starters)
    transfer_advice = calc_transfer_advice(squad_cards, elements_by_id, fixtures, teams_by_id, next_gw, bank_m, weights)

    primary_tr = transfer_advice.get("primary")
    if primary_tr and (primary_tr.get("has_risk") or primary_tr.get("ep_gain_3gw", 0) >= 3.0):
        hit_txt = " (-4 مستحق)" if transfer_advice.get("recommend_hit") else " (مجاني/تأجيل الخصم)"
        order_line = f"أخرج {primary_tr['out_name']} ← أدخل {primary_tr['in_name']}{hit_txt}"
    else:
        order_line = "ادّخر التبديل وركّز على الشارة والدكة"

    safe_cap_name = (captain_matrix.get("safe") or {}).get("name") or "-"
    diff_cap_name = (captain_matrix.get("differential") or {}).get("name") or "-"

    return {
        "id": account_id,
        "name": entry_info.get("name", f"Team {account_id}"),
        "points": pts,
        "overall_points": overall_pts,
        "bank": bank_m,
        "diffs": diffs[:10],
        "summary": {
            "ep_total_3gw": round(sum(float(c.get("ep_3gw") or 0.0) for c in squad_cards), 2),
            "risk_count": sum(1 for c in squad_cards if c.get("risk")),
            "diff_count": len(diffs),
        },
        "decision": {
            "headline": order_line,
            "safe_captain": safe_cap_name,
            "diff_captain": diff_cap_name,
            "transfer_rec": primary_tr,
        },
        "action_plan": {
            "order_line": order_line,
            "captain_matrix": captain_matrix,
            "transfer_advice": transfer_advice,
            "bench_order": bench_order,
            "chips_guard": chips_guard,
        },
        "squad": squad_cards,
    }


def update_memory(memory: Dict[str, Any], current_gw: int, squad_cards: List[Dict[str, Any]], action_plan: Dict[str, Any]) -> None:
    snapshots = memory.setdefault("snapshots", {})
    prev_gw = str(current_gw - 1)

    if prev_gw in snapshots and prev_gw not in memory.setdefault("evaluated", []):
        prev = snapshots[prev_gw]
        pts_map = {int(c["id"]): int(c.get("points") or 0) for c in squad_cards}

        cap_id = prev.get("safe_captain_id")
        if cap_id in pts_map:
            memory["captain_total"] = int(memory.get("captain_total") or 0) + 1
            if pts_map[cap_id] >= 6:
                memory["captain_hits"] = int(memory.get("captain_hits") or 0) + 1

        risk_ids = prev.get("risk_ids") or []
        if risk_ids:
            memory["risk_total"] = int(memory.get("risk_total") or 0) + len(risk_ids)
            hits = sum(1 for rid in risk_ids if pts_map.get(int(rid), 0) <= 2)
            memory["risk_true_positives"] = int(memory.get("risk_true_positives") or 0) + hits

        tr = prev.get("transfer_primary") or {}
        if tr.get("in_id") and tr.get("out_id"):
            regret = round((pts_map.get(int(tr["out_id"]), 0) - pts_map.get(int(tr["in_id"]), 0)) * 0.25, 2)
            memory["transfer_regret_sum"] = round(float(memory.get("transfer_regret_sum") or 0.0) + regret, 2)

        memory["evaluated_gws"] = int(memory.get("evaluated_gws") or 0) + 1
        memory["evaluated"].append(prev_gw)

    snapshots[str(current_gw)] = {
        "safe_captain_id": (action_plan.get("captain_matrix") or {}).get("safe", {}).get("id"),
        "risk_ids": [c["id"] for c in squad_cards if c.get("risk")],
        "transfer_primary": (action_plan.get("transfer_advice") or {}).get("primary"),
    }


def send_telegram(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram skipped: missing BOT_TOKEN or CHAT_ID")
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        payload = json.dumps({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text[:4000],
            "disable_web_page_preview": True,
        }).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            print(f"Telegram sent ({resp.status}): {body[:160]}")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else ""
        print(f"Telegram HTTP error {exc.code}: {err_body[:200]}")
    except Exception as exc:
        print(f"Telegram error: {exc}")


def main() -> None:
    bootstrap = fetch_json(BOOTSTRAP_URL, timeout=20)
    fixtures = fetch_json(FIXTURES_URL, timeout=20)

    elements = bootstrap.get("elements", [])
    teams = bootstrap.get("teams", [])
    events = bootstrap.get("events", [])

    elements_by_id = {int(e["id"]): e for e in elements}
    teams_by_id = {int(t["id"]): t for t in teams}
    current_gw, next_gw = get_current_and_next_gw(events)

    avg_pts = 0
    for ev in events:
        if int(ev["id"]) == current_gw:
            avg_pts = int(ev.get("average_entry_score") or 0)
            break

    entry_info = fetch_json(f"https://fantasy.premierleague.com/api/entry/{ENTRY_ID}/", timeout=15)
    rival_info = fetch_json(f"https://fantasy.premierleague.com/api/entry/{RIVAL_ID}/", timeout=15)
    history_data = fetch_json_safe(f"https://fantasy.premierleague.com/api/entry/{ENTRY_ID}/history/", {}, timeout=10)
    rival_history_data = fetch_json_safe(f"https://fantasy.premierleague.com/api/entry/{RIVAL_ID}/history/", {}, timeout=10)
    picks_data = fetch_json(f"https://fantasy.premierleague.com/api/entry/{ENTRY_ID}/event/{current_gw}/picks/", timeout=15)
    rival_picks_data = fetch_json(f"https://fantasy.premierleague.com/api/entry/{RIVAL_ID}/event/{current_gw}/picks/", timeout=15)
    live_data = fetch_json(f"https://fantasy.premierleague.com/api/event/{current_gw}/live/", timeout=15)

    live_pts = {int(el["id"]): int((el.get("stats") or {}).get("total_points") or 0) for el in live_data.get("elements", [])}
    user_ids = {int(p["element"]) for p in picks_data.get("picks", [])}
    rival_ids = {int(p["element"]) for p in rival_picks_data.get("picks", [])}

    memory = load_json_safe(MEMORY_FILE, {
        "evaluated_gws": 0,
        "captain_hits": 0,
        "captain_total": 0,
        "risk_true_positives": 0,
        "risk_total": 0,
        "transfer_regret_sum": 0.0,
        "weights": {"ep_multiplier": 1.0},
        "snapshots": {},
        "evaluated": [],
    })
    weights = memory.get("weights") or {"ep_multiplier": 1.0}

    disk_cache = load_json_safe(MINUTES_CACHE_FILE, {})
    if not isinstance(disk_cache, dict):
        disk_cache = {}
    now_ts = time.time()
    cache_sources: Dict[str, int] = {"api": 0, "disk_cache": 0, "mem_cache": 0, "stale_cache": 0, "fallback": 0}

    user_squad, user_diffs = build_squad_cards(
        picks_data, rival_ids, elements_by_id, teams_by_id, fixtures, live_pts,
        next_gw, current_gw, weights, disk_cache, now_ts, cache_sources,
    )
    rival_squad, rival_diffs = build_squad_cards(
        rival_picks_data, user_ids, elements_by_id, teams_by_id, fixtures, live_pts,
        next_gw, current_gw, weights, disk_cache, now_ts, cache_sources,
    )

    save_json(MINUTES_CACHE_FILE, disk_cache)

    user_bundle = build_account_bundle(
        ENTRY_ID, entry_info, picks_data, history_data, user_squad, user_diffs,
        elements_by_id, fixtures, teams_by_id, next_gw, current_gw, weights,
    )
    rival_bundle = build_account_bundle(
        RIVAL_ID, rival_info, rival_picks_data, rival_history_data, rival_squad, rival_diffs,
        elements_by_id, fixtures, teams_by_id, next_gw, current_gw, weights,
    )

    update_memory(memory, current_gw, user_squad, user_bundle["action_plan"])

    cap_acc = f"{round((memory['captain_hits'] / memory['captain_total']) * 100)}%" if memory.get("captain_total") else "-"
    risk_acc = f"{round((memory['risk_true_positives'] / memory['risk_total']) * 100)}%" if memory.get("risk_total") else "-"

    existing_report = load_json_safe(REPORT_FILE, {})
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "current_gw": current_gw,
        "next_gw": next_gw,
        "average_points": avg_pts,
        "user": {
            "id": user_bundle["id"],
            "name": user_bundle["name"],
            "points": user_bundle["points"],
            "overall_points": user_bundle["overall_points"],
            "bank": user_bundle["bank"],
        },
        "rival": {
            "id": rival_bundle["id"],
            "name": rival_bundle["name"],
            "points": rival_bundle["points"],
            "overall_points": rival_bundle["overall_points"],
            "bank": rival_bundle["bank"],
        },
        "accounts": {
            "user": user_bundle,
            "rival": rival_bundle,
        },
        "decision": user_bundle["decision"],
        "team_summary": {
            "ep_total_3gw": user_bundle["summary"]["ep_total_3gw"],
            "risk_count": user_bundle["summary"]["risk_count"],
            "minutes_api_players": cache_sources["api"],
            "minutes_cache_sources": cache_sources,
            "minutes_api_disabled": _SUMMARY_DISABLED,
        },
        "action_plan": user_bundle["action_plan"],
        "credibility": {
            "evaluated_gws": memory.get("evaluated_gws", 0),
            "captain_accuracy": cap_acc,
            "risk_alert_accuracy": risk_acc,
            "transfer_regret_sum": memory.get("transfer_regret_sum", 0.0),
        },
        "squad": user_squad,
    }
    if isinstance(existing_report.get("ai_engine"), dict):
        report["ai_engine"] = existing_report["ai_engine"]

    save_json(REPORT_FILE, report)
    save_json(MEMORY_FILE, memory)

    digest = (
        f"GW{current_gw}→{next_gw}|"
        f"{user_bundle['points']}:{user_bundle['decision']['headline']}|"
        f"{rival_bundle['points']}:{rival_bundle['decision']['headline']}"
    )
    prev_digest = memory.get("last_telegram_digest")
    if digest != prev_digest:
        send_telegram(
            f"Pitch IQ | GW{current_gw}→{next_gw}\n"
            f"{user_bundle['name']}: {user_bundle['points']} pts | {user_bundle['decision']['headline']}\n"
            f"{rival_bundle['name']}: {rival_bundle['points']} pts | {rival_bundle['decision']['headline']}"
        )
        memory["last_telegram_digest"] = digest
        save_json(MEMORY_FILE, memory)
    else:
        print("Telegram skipped: report digest unchanged")


if __name__ == "__main__":
    main()
