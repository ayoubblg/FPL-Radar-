import json
import os
import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FIXTURES_URL = "https://fantasy.premierleague.com/api/fixtures/"
USER_AGENT = "Mozilla/5.0 (compatible; PitchIQ/6.1; +https://ayoublbg.github.io)"

POS_LABELS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
STATUS_LABELS = {
    "a": "جاهز",
    "d": "مشكوك في مشاركته",
    "i": "مصاب",
    "s": "موقوف",
    "u": "غير متاح",
    "n": "خارج القائمة",
}


def norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def fetch_json(url: str, timeout: int = 20):
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_json_file(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def build_team_maps(teams: list[dict]):
    return {
        t["id"]: {
            "short": t.get("short_name", ""),
            "name": t.get("name", ""),
            "code": t.get("code", 0),
        }
        for t in teams
    }


def build_horizon_fixtures(fixtures: list[dict], start_event_id: int | None, horizon: int = 3):
    opp_map = {}
    if not start_event_id:
        return opp_map
    target_events = {start_event_id + i for i in range(horizon)}
    for fx in fixtures:
        ev = fx.get("event")
        if ev not in target_events:
            continue
        h_id, a_id = fx.get("team_h"), fx.get("team_a")
        h_diff, a_diff = fx.get("team_h_difficulty", 3), fx.get("team_a_difficulty", 3)
        opp_map.setdefault(h_id, []).append((ev, a_id, True, int(h_diff or 3)))
        opp_map.setdefault(a_id, []).append((ev, h_id, False, int(a_diff or 3)))
    for tid in opp_map:
        opp_map[tid].sort(key=lambda x: x[0])
    return opp_map


def count_remaining_fixtures_in_gw(fixtures: list[dict], live_event_id: int | None) -> dict[int, int]:
    rem = {}
    if not live_event_id:
        return rem
    for fx in fixtures:
        if fx.get("event") != live_event_id or fx.get("finished"):
            continue
        for k in ("team_h", "team_a"):
            tid = fx.get(k)
            if tid:
                rem[tid] = rem.get(tid, 0) + 1
    return rem


def fetch_live_elements(event_id: int | None) -> dict[int, dict]:
    if not event_id:
        return {}
    try:
        data = fetch_json(f"https://fantasy.premierleague.com/api/event/{int(event_id)}/live/", timeout=14)
        out = {}
        for row in data.get("elements") or []:
            eid = row.get("id")
            st = row.get("stats") or {}
            if eid is None:
                continue
            out[int(eid)] = {
                "live_points": int(st.get("total_points") or 0),
                "minutes": int(st.get("minutes") or 0),
                "bonus": int(st.get("bonus") or 0),
                "bps": int(st.get("bps") or 0),
                "goals": int(st.get("goals_scored") or 0),
                "assists": int(st.get("assists") or 0),
                "yellow_cards": int(st.get("yellow_cards") or 0),
                "red_cards": int(st.get("red_cards") or 0),
            }
        return out
    except Exception:
        return {}


def fetch_entry_history(entry_id) -> dict:
    if not entry_id:
        return {"current": []}
    try:
        data = fetch_json(f"https://fantasy.premierleague.com/api/entry/{int(entry_id)}/history/", timeout=14)
        current = data.get("current") or []
        return {
            "current": [
                {
                    "event": r.get("event"),
                    "points": r.get("points", 0),
                    "total_points": r.get("total_points", 0),
                    "rank": r.get("overall_rank"),
                    "bench": r.get("points_on_bench", 0),
                }
                for r in current[-8:]
            ]
        }
    except Exception:
        return {"current": []}


def compute_horizon_score(el: dict, fx_list: list, live_info: dict | None = None) -> tuple[float, float]:
    ep_next = float(el.get("ep_next") or 0.0)
    form = float(el.get("form") or 0.0)
    ppg = float(el.get("points_per_game") or 0.0)
    xg = float(el.get("expected_goals") or 0.0)
    xa = float(el.get("expected_assists") or 0.0)
    mins = int(el.get("minutes") or 0)
    xgi_rate = (xg + xa) / max(1.0, mins / 90.0)

    chance = el.get("chance_of_playing_next_round")
    if chance is None:
        chance = 100 if el.get("status") == "a" else 0
    chance_factor = max(0.0, min(1.0, float(chance) / 100.0))
    mins_factor = 0.60 if mins < 270 else (0.88 if mins < 630 else 1.0)

    fdrs = [x[3] for x in fx_list[:3]] if fx_list else [3]
    avg_fdr = sum(fdrs) / len(fdrs)
    fdr_factor = max(0.72, min(1.25, 1.0 + (3.0 - avg_fdr) * 0.11))
    status_penalty = 0.15 if el.get("status") not in ("a", None) else 1.0

    ep_3gw = round(ep_next * (0.45 + 0.55 * fdr_factor), 2)
    base = ep_next * 0.45 + ep_3gw * 0.25 + form * 0.15 + ppg * 0.10 + xgi_rate * 2.2
    score = round(base * chance_factor * mins_factor * status_penalty, 2)
    if live_info and live_info.get("minutes", 0) > 0 and live_info.get("bonus", 0) > 0:
        score = round(score + 0.15, 2)
    return score, ep_3gw


def build_player_flags(el: dict, live_info: dict) -> list[str]:
    flags = []
    if live_info.get("red_cards", 0) > 0:
        flags.append("إيقاف")
    if live_info.get("yellow_cards", 0) > 0:
        flags.append("بطاقة")
    if live_info.get("goals", 0) > 0:
        flags.append(f"هدف×{live_info['goals']}")
    if live_info.get("assists", 0) > 0:
        flags.append(f"أسيست×{live_info['assists']}")
    if live_info.get("bonus", 0) > 0:
        flags.append(f"بونص+{live_info['bonus']}")
    if el.get("status") not in ("a", None):
        flags.append(STATUS_LABELS.get(el.get("status"), "تنبيه"))
    return flags


def serialize_player(
    el: dict, teams_map: dict, horizon_map: dict, live_map: dict, rem_fx_map: dict,
    multiplier: int = 1, is_captain: bool = False, is_vice_captain: bool = False,
):
    pid = el["id"]
    tid = el["team"]
    t_info = teams_map.get(tid, {"short": "", "name": "", "code": 0})
    fx_list = horizon_map.get(tid, [])
    if fx_list:
        _, opp_id, is_home, fdr = fx_list[0]
        opp_short = teams_map.get(opp_id, {}).get("short", "—")
        next_opp = f"{opp_short} ({'H' if is_home else 'A'})"
        fdr_3gw = round(sum(x[3] for x in fx_list[:3]) / len(fx_list[:3]), 1)
        upcoming = [
            f"{teams_map.get(oid, {}).get('short', '—')}({'H' if ih else 'A'})"
            for _, oid, ih, _ in fx_list[:3]
        ]
    else:
        fdr, fdr_3gw, next_opp, upcoming = 3, 3.0, "—", []

    t_code = t_info.get("code", 0)
    pos = el.get("element_type", 3)
    status = el.get("status", "a")
    chance = el.get("chance_of_playing_next_round")
    if chance is None:
        chance = 100 if status == "a" else 0

    live_info = live_map.get(pid, {})
    raw_live = int(live_info.get("live_points") or 0)
    effective_live = raw_live * (multiplier if multiplier > 0 else 1)
    score, ep_3gw = compute_horizon_score(el, fx_list, live_info)

    shirt_suffix = "1-110" if (pos == 1 and t_code) else "110"
    jersey_url = (
        f"https://fantasy.premierleague.com/dist/img/shirts/standard/shirt_{t_code}_{shirt_suffix}.png"
        if t_code else ""
    )

    return {
        "id": pid,
        "name": el.get("web_name", ""),
        "pos": pos,
        "pos_label": POS_LABELS.get(pos, "MID"),
        "team_id": tid,
        "team_short": t_info.get("short", ""),
        "price": round(float(el.get("now_cost", 0)) / 10.0, 1),
        "ep_next": round(float(el.get("ep_next") or 0.0), 2),
        "ep_3gw": ep_3gw,
        "fdr_3gw": fdr_3gw,
        "upcoming": upcoming,
        "form": float(el.get("form") or 0.0),
        "live_points": raw_live,
        "effective_live_points": effective_live,
        "multiplier": multiplier,
        "is_captain": is_captain,
        "is_vice_captain": is_vice_captain,
        "live_minutes": int(live_info.get("minutes") or 0),
        "remaining_fixtures": int(rem_fx_map.get(tid, 0)),
        "bonus": int(live_info.get("bonus") or 0),
        "bps": int(live_info.get("bps") or 0),
        "flags": build_player_flags(el, live_info),
        "chance": int(chance),
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "news": el.get("news") or "",
        "next_opp": next_opp,
        "fdr": int(fdr),
        "score": score,
        "jersey_url": jersey_url,
    }


def fetch_fpl_picks(entry_id, event_id: int, elements_by_id: dict, teams_map: dict, horizon_map: dict, live_map: dict, rem_fx_map: dict):
    if not entry_id:
        return [], "", "", {}
    try:
        data = fetch_json(f"https://fantasy.premierleague.com/api/entry/{int(entry_id)}/event/{int(event_id)}/picks/", timeout=14)
        picks = data.get("picks") or []
        if not picks:
            return [], "", "", {}
        squad, cap_name, vc_name = [], "", ""
        for pk in sorted(picks, key=lambda x: x.get("position", 99)):
            el = elements_by_id.get(pk.get("element"))
            if not el:
                continue
            mult = int(pk.get("multiplier") or 0)
            is_c = bool(pk.get("is_captain"))
            is_vc = bool(pk.get("is_vice_captain"))
            p = serialize_player(el, teams_map, horizon_map, live_map, rem_fx_map, mult, is_c, is_vc)
            squad.append(p)
            if is_c:
                cap_name = p["name"]
            if is_vc:
                vc_name = p["name"]
        eh = data.get("entry_history") or {}
        meta = {
            "bank_millions": round(float(eh.get("bank") or 0) / 10.0, 1),
            "points_on_bench": int(eh.get("points_on_bench") or 0),
        }
        return squad, cap_name, vc_name, meta
    except Exception:
        return [], "", "", {}


def analyze_stacking(squad: list[dict]) -> dict:
    club_counts, club_positions = {}, {}
    for p in squad:
        short = p.get("team_short") or str(p.get("team_id"))
        club_counts[short] = club_counts.get(short, 0) + 1
        club_positions.setdefault(short, []).append(p.get("pos"))
    gk_def = [c for c, pos_list in club_positions.items() if (1 in pos_list and 2 in pos_list)]
    heavy = {c: n for c, n in club_counts.items() if n >= 3}
    return {"club_counts": club_counts, "gk_def_stacks": gk_def, "heavy_clubs": heavy, "has_risk": bool(gk_def or heavy)}


def optimize_analyst_squad(serialized_all: list[dict], budget_m: float = 100.0) -> list[dict]:
    pool = [p for p in serialized_all if p["status"] == "a" and p["chance"] >= 50] or list(serialized_all)

    def solve(enforce_budget: bool, avoid_gk_def: bool) -> list[dict]:
        by_pos = {pos: sorted([p for p in pool if p["pos"] == pos], key=lambda x: x["score"], reverse=True) for pos in (1, 2, 3, 4)}
        quotas = [(1, 2), (2, 5), (3, 5), (4, 3)]
        picked, used, team_cnt, gk_t, def_t, spent = [], set(), {}, set(), set(), 0.0
        for pos, q in quotas:
            for p in by_pos[pos]:
                if len([x for x in picked if x["pos"] == pos]) >= q:
                    break
                if p["id"] in used or team_cnt.get(p["team_id"], 0) >= 3:
                    continue
                if avoid_gk_def and ((pos == 1 and p["team_id"] in def_t) or (pos == 2 and p["team_id"] in gk_t)):
                    continue
                rem_slots = 15 - len(picked) - 1
                if enforce_budget and (spent + p["price"] + rem_slots * 4.0) > budget_m:
                    continue
                picked.append(p)
                used.add(p["id"])
                team_cnt[p["team_id"]] = team_cnt.get(p["team_id"], 0) + 1
                if pos == 1:
                    gk_t.add(p["team_id"])
                elif pos == 2:
                    def_t.add(p["team_id"])
                spent += p["price"]
        for p in sorted(pool, key=lambda x: x["score"], reverse=True):
            if len(picked) >= 15:
                break
            if p["id"] not in used:
                picked.append(p)
                used.add(p["id"])
        return picked

    picked = solve(True, True)
    if len(picked) < 15:
        picked = solve(False, True)
    if len(picked) < 15:
        picked = solve(False, False)

    starters, used = [], set()
    s_pos, s_caps = {1: 0, 2: 0, 3: 0, 4: 0}, {1: 1, 2: 5, 3: 5, 4: 3}
    for pos, req in [(1, 1), (2, 3), (3, 3), (4, 1)]:
        for p in sorted([x for x in picked if x["pos"] == pos], key=lambda x: x["score"], reverse=True)[:req]:
            starters.append(p)
            used.add(p["id"])
            s_pos[pos] += 1
    for p in sorted(picked, key=lambda x: x["score"], reverse=True):
        if len(starters) >= 11:
            break
        if p["id"] not in used and s_pos[p["pos"]] < s_caps[p["pos"]]:
            starters.append(p)
            used.add(p["id"])
            s_pos[p["pos"]] += 1
    bench_out = sorted([p for p in picked if p["id"] not in used and p["pos"] != 1], key=lambda x: x["score"], reverse=True)
    bench_gk = [p for p in picked if p["id"] not in used and p["pos"] == 1]
    return starters + bench_out + bench_gk


def compute_best_transfer(squad: list[dict], market_pool: list[dict], bank_m: float, ft: int) -> dict:
    if not squad or not market_pool:
        return {"out": None, "in": None, "net_3gw": 0.0, "hit": 0, "recommend": False, "action": "الاحتفاظ بالتبديل"}
    squad_ids = {p["id"] for p in squad}
    club_counts = {}
    for p in squad:
        club_counts[p["team_id"]] = club_counts.get(p["team_id"], 0) + 1
    hit = 0 if ft >= 1 else 4
    best = None
    candidates_out = [p for p in squad if p["pos"] != 1 or p["status"] != "a"] or squad
    for out_p in sorted(candidates_out, key=lambda x: (x["status"] == "a", x["ep_3gw"]))[:6]:
        for in_p in market_pool:
            if in_p["id"] in squad_ids or in_p["pos"] != out_p["pos"]:
                continue
            if (in_p["price"] - out_p["price"]) > bank_m + 0.001:
                continue
            new_cnt = club_counts.get(in_p["team_id"], 0) - (1 if in_p["team_id"] == out_p["team_id"] else 0) + 1
            if new_cnt > 3:
                continue
            net_3gw = round((in_p["ep_3gw"] - out_p["ep_3gw"]) - hit, 2)
            if best is None or net_3gw > best["net_3gw"]:
                best = {"out": out_p["name"], "in": in_p["name"], "net_3gw": net_3gw, "hit": hit}
    if not best:
        return {"out": None, "in": None, "net_3gw": 0.0, "hit": hit, "recommend": False, "action": "الاحتفاظ بالتبديل"}
    best["recommend"] = best["net_3gw"] >= (1.0 if hit == 0 else 2.5)
    best["action"] = (
        f"ادخل {best['in']} مكان {best['out']} ({'+' if best['net_3gw']>=0 else ''}{best['net_3gw']} خلال 3 جولات)"
        if best["recommend"]
        else f"أجّل التبديل؛ أفضل خيار {best['in']} مكان {best['out']} لا يبرر الصرف الآن"
    )
    return best


def fetch_rss_news(queries: list[str], limit: int = 3) -> list[dict]:
    items = []
    for q in queries[:2]:
        url = f"https://news.google.com/rss/search?q={quote(q + ' FPL injury')}&hl=en-GB&gl=GB&ceid=GB:en"
        try:
            xml_data = urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=6).read()
            root = ET.fromstring(xml_data)
            for it in root.findall(".//item")[:2]:
                title = (it.findtext("title") or "").strip()
                if title:
                    items.append({"player": q, "title": title})
                if len(items) >= limit:
                    return items
        except (URLError, TimeoutError, ET.ParseError, Exception):
            continue
    return items


def run_coach_engine(squad, rival_squad, stack_info, bank_m, ft, best_tx, diffs_user, diffs_rival, alerts, news_feed, avg_pts, user_live, rival_live):
    ranked = sorted(squad, key=lambda p: (p["score"], p["ep_3gw"]), reverse=True)
    u_ep = round(sum(p["ep_next"] for p in squad[:11]), 1)
    r_ep = round(sum(p["ep_next"] for p in rival_squad[:11]), 1)

    ep_gap = round(u_ep - r_ep, 1)
    ep_msg = f"تقدمك المتوقع +{ep_gap}" if ep_gap >= 0 else f"تأخرك المتوقع {ep_gap}"
    avg_msg = f" (متوسط الجولة {avg_pts})" if avg_pts else ""
    heavy_names = ", ".join(list(stack_info.get("heavy_clubs", {}).keys())[:2]) or "التوازن"
    diff_msg = f"فروقك: {', '.join(diffs_user[:2])}" if diffs_user else "لا توجد فروق كافية"

    fallback = {
        "safe_captain": ranked[0]["name"] if ranked else "",
        "differential_captain": ranked[1]["name"] if len(ranked) > 1 else (ranked[0]["name"] if ranked else ""),
        "gameplan": (
            f"{ep_msg} ({u_ep} مقابل {r_ep}){avg_msg}. {diff_msg}. "
            f"تأكد من جاهزية الأساسيين وراقب ثقل المنافس في {heavy_names}."
        ),
        "transfer_action": best_tx["action"],
        "priority_alerts": alerts[:4],
    }

    api_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if not api_key:
        return fallback

    models = [m for m in [(os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip(), "gemini-2.0-flash"] if m]
    ctx = {
        "bank_m": bank_m, "ft": ft, "user_live": user_live, "rival_live": rival_live,
        "avg_pts": avg_pts, "user_ep": u_ep, "rival_ep": r_ep,
        "diffs_user": diffs_user[:4], "diffs_rival": diffs_rival[:4],
        "heavy_clubs": stack_info.get("heavy_clubs", {}),
        "best_transfer": best_tx, "alerts": alerts[:4],
        "news": [f"{n['player']}: {n['title']}" for n in news_feed[:3]],
    }
    prompt = (
        "أنت مدرب فانتازي صريح وواقعي. لا تجامل تشكيلة متأخرة عن المتوسط أو المنافس. "
        "أعد JSON فقط: safe_captain, differential_captain, gameplan, transfer_action, priority_alerts. "
        "عربية مباشرة دون أي ذكر للتقنية.\n" + json.dumps(ctx, ensure_ascii=False)
    )

    for model in models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={quote(api_key)}"
        try:
            body = json.dumps({
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.25, "maxOutputTokens": 400, "responseMimeType": "application/json"},
            }).encode("utf-8")
            req = Request(endpoint, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urlopen(req, timeout=14) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            txt = raw.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
            parsed = json.loads(txt)
            p_alerts = parsed.get("priority_alerts")
            if not isinstance(p_alerts, list) or not p_alerts:
                p_alerts = fallback["priority_alerts"]
            return {
                "safe_captain": str(parsed.get("safe_captain") or fallback["safe_captain"]),
                "differential_captain": str(parsed.get("differential_captain") or fallback["differential_captain"]),
                "gameplan": str(parsed.get("gameplan") or fallback["gameplan"]),
                "transfer_action": str(parsed.get("transfer_action") or fallback["transfer_action"]),
                "priority_alerts": [str(x) for x in p_alerts[:4]],
            }
        except HTTPError as e:
            if e.code == 404:
                continue
            return fallback
        except Exception:
            return fallback
    return fallback


def collect_injury_alerts(squad: list[dict]) -> list[str]:
    injured = []
    for p in squad:
        status = p.get("status") or "a"
        flags = p.get("flags") or []
        is_hard_out = status in ("i", "s", "u", "n") or any("إيقاف" in f for f in flags)
        if is_hard_out:
            label = "، ".join(flags) if flags else STATUS_LABELS.get(status, status)
            injured.append(f"{p.get('name')} ({label})")
    return injured


def build_telegram_trigger(squad: list[dict], best_tx: dict, current_diff: int, prev_diff: int | None) -> tuple[bool, list[str]]:
    reasons = []
    injured = collect_injury_alerts(squad)
    if injured:
        reasons.append("إصابة/إيقاف: " + "، ".join(injured[:3]))
    if best_tx.get("recommend"):
        reasons.append(f"تبديل موصى به: {best_tx.get('action') or ''}")
    if prev_diff is not None and current_diff != prev_diff:
        sign = "+" if current_diff >= 0 else ""
        prev_sign = "+" if prev_diff >= 0 else ""
        reasons.append(f"تغير الفارق: {prev_sign}{prev_diff} ⬅ {sign}{current_diff}")
    return bool(reasons), reasons


def notify_telegram_if_needed(report: dict, prev_report: dict) -> str:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        return "skipped:missing_env"

    prev_cmp = prev_report.get("comparison") if isinstance(prev_report, dict) else {}
    prev_diff = prev_cmp.get("diff") if isinstance(prev_cmp, dict) else None
    if prev_diff is None and isinstance(prev_cmp, dict):
        u_prev, r_prev = prev_cmp.get("user_live"), prev_cmp.get("analyst_live")
        if isinstance(u_prev, (int, float)) and isinstance(r_prev, (int, float)):
            prev_diff = int(u_prev) - int(r_prev)

    cmp = report.get("comparison") or {}
    current_diff = int(cmp.get("diff") or 0)
    best_tx = ((report.get("coach") or {}).get("best_transfer")) or {}
    squad = report.get("squad") or []

    should_send, reasons = build_telegram_trigger(squad, best_tx, current_diff, prev_diff)
    if not should_send:
        return "skipped:no_trigger"

    coach = report.get("coach") or {}
    gw = report.get("gw") or {}
    sign = "+" if current_diff >= 0 else ""
    lines = [
        f"⚡ تنبيه الجولة {gw.get('live', '-')}",
        *[f"• {r}" for r in reasons],
        f"النقاط: أنت {cmp.get('user_live', 0)} مقابل المنافس {cmp.get('analyst_live', 0)} ({sign}{current_diff})",
        f"الشارة: {coach.get('safe_captain') or '—'} | فارق: {coach.get('differential_captain') or '—'}",
        "https://ayoublbg.github.io/",
    ]
    text = "\n".join(lines)[:4000]

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urlencode({"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}).encode("utf-8")
    try:
        req = Request(url, data=payload, method="POST")
        with urlopen(req, timeout=12) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return "sent:ok" if body.get("ok") else "failed:api"
    except Exception:
        return "failed:network"


def main():
    root_dir = Path(__file__).resolve().parent
    team_cfg = load_json_file(root_dir / "team.json", {})
    prev_report = load_json_file(root_dir / "latest_report.json", {})

    bootstrap = fetch_json(BOOTSTRAP_URL)
    fixtures = fetch_json(FIXTURES_URL)

    events = bootstrap.get("events", [])
    cur_ev = next((e for e in events if e.get("is_current")), None)
    next_ev = next((e for e in events if e.get("is_next")), None) or cur_ev or {}
    event_id = int(next_ev.get("id", 19))
    live_ev_id = int((cur_ev or next_ev).get("id", event_id))
    avg_pts = int((cur_ev or {}).get("average_entry_score") or 0)

    teams_map = build_team_maps(bootstrap.get("teams", []))
    horizon_map = build_horizon_fixtures(fixtures, event_id, horizon=3)
    rem_fx_map = count_remaining_fixtures_in_gw(fixtures, live_ev_id)
    live_map = fetch_live_elements(live_ev_id)

    elements = bootstrap.get("elements", [])
    elements_by_id = {e["id"]: e for e in elements}
    serialized_all = [serialize_player(e, teams_map, horizon_map, live_map, rem_fx_map) for e in elements]

    entry_id = team_cfg.get("entry_id") or os.getenv("FPL_ENTRY_ID") or 11484432
    rival_entry_id = team_cfg.get("rival_entry_id") or os.getenv("FPL_RIVAL_ENTRY_ID") or 11497611

    squad, api_cap, api_vc, user_meta = fetch_fpl_picks(
        entry_id, live_ev_id, elements_by_id, teams_map, horizon_map, live_map, rem_fx_map
    )
    if not squad and isinstance(prev_report.get("squad"), list):
        squad = prev_report["squad"]

    starters, bench = squad[:11], squad[11:15]
    pos_cnt = {1: 0, 2: 0, 3: 0, 4: 0}
    for p in starters:
        pos_cnt[p["pos"]] = pos_cnt.get(p["pos"], 0) + 1

    ranked_starters = sorted(starters, key=lambda p: (p["score"], p["ep_3gw"]), reverse=True)
    captain_name = api_cap or (ranked_starters[0]["name"] if ranked_starters else "")
    vc_name = api_vc or (ranked_starters[1]["name"] if len(ranked_starters) > 1 else "")

    analyst_squad, _, _, rival_meta = fetch_fpl_picks(
        rival_entry_id, live_ev_id, elements_by_id, teams_map, horizon_map, live_map, rem_fx_map
    )
    if len(analyst_squad) < 15:
        analyst_squad = optimize_analyst_squad(serialized_all, budget_m=100.0)

    stack_info = analyze_stacking(analyst_squad)
    user_history = fetch_entry_history(entry_id)

    u_ids = {p["id"] for p in squad}
    r_ids = {p["id"] for p in analyst_squad}
    diffs_user = [p["name"] for p in squad if p["id"] not in r_ids]
    diffs_rival = [p["name"] for p in analyst_squad if p["id"] not in u_ids]

    user_rem_fx = sum(p.get("remaining_fixtures", 0) for p in starters)
    rival_rem_fx = sum(p.get("remaining_fixtures", 0) for p in analyst_squad[:11])
    user_bench_pts = sum(p.get("live_points", 0) for p in bench)
    rival_bench_pts = sum(p.get("live_points", 0) for p in analyst_squad[11:15])

    market_pool = [
        {
            "id": p["id"], "name": p["name"], "pos": p["pos"], "pos_label": p["pos_label"],
            "team_id": p["team_id"], "team_short": p["team_short"], "price": p["price"],
            "ep_next": p["ep_next"], "ep_3gw": p["ep_3gw"], "fdr_3gw": p["fdr_3gw"],
            "live_points": p["live_points"], "bps": p["bps"], "chance": p["chance"], "status": p["status"],
        }
        for p in sorted(serialized_all, key=lambda x: (x["score"], x["ep_3gw"]), reverse=True)[:100]
    ]

    price_watch = sorted(
        [
            {
                "id": el["id"], "name": el.get("web_name", ""),
                "team": teams_map.get(el["team"], {}).get("short", ""),
                "price": round(float(el.get("now_cost", 0)) / 10.0, 1),
                "in_squad": el["id"] in u_ids,
                "delta_gw": int(el.get("cost_change_event") or 0) / 10.0,
            }
            for el in elements if int(el.get("cost_change_event") or 0) != 0
        ],
        key=lambda x: abs(x["delta_gw"]),
        reverse=True,
    )[:12]

    bank_m = float(user_meta.get("bank_millions", prev_report.get("bank_millions", 0.0)) or 0.0)
    ft = int(team_cfg.get("free_transfers", 1) or 0)
    best_tx = compute_best_transfer(squad, market_pool, bank_m, ft)

    alerts = []
    for p in squad:
        if p["flags"] or p["status"] != "a" or p["chance"] < 75:
            tag = "، ".join(p["flags"]) if p["flags"] else p["status_label"]
            alerts.append(f"{p['name']}: {tag} ({p['chance']}%)")
    for p in analyst_squad:
        if "إيقاف" in p["flags"] or p["status"] in ("i", "s"):
            alerts.append(f"المنافس لديه {p['name']} ({p['status_label']})")

    user_ep_total = round(sum(p["ep_next"] for p in starters), 1)
    analyst_ep_total = round(sum(p["ep_next"] for p in analyst_squad[:11]), 1)
    user_live_pts = sum(p.get("effective_live_points", p.get("live_points", 0)) for p in starters)
    analyst_live_pts = sum(p.get("effective_live_points", p.get("live_points", 0)) for p in analyst_squad[:11])

    if avg_pts and user_live_pts < avg_pts:
        alerts.insert(0, f"أنت تحت متوسط الجولة ({user_live_pts} مقابل {avg_pts})")

    news_feed = fetch_rss_news([p["name"] for p in squad if p["status"] != "a"] or ([captain_name] if captain_name else ["Premier League"]))
    coach = run_coach_engine(
        squad, analyst_squad, stack_info, bank_m, ft, best_tx,
        diffs_user, diffs_rival, alerts, news_feed, avg_pts, user_live_pts, analyst_live_pts
    )

    report = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "gw": {"next": event_id, "live": live_ev_id, "avg": avg_pts},
        "bank_millions": bank_m,
        "free_transfers": ft,
        "squad": squad,
        "analyst_squad": analyst_squad,
        "lineup_plan": {"formation": f"{pos_cnt[2]}-{pos_cnt[3]}-{pos_cnt[4]}", "starters": starters, "bench": bench},
        "coach": {
            "captain": captain_name,
            "vice_captain": vc_name,
            "safe_captain": coach["safe_captain"],
            "differential_captain": coach["differential_captain"],
            "gameplan": coach["gameplan"],
            "transfer_action": coach["transfer_action"],
            "best_transfer": best_tx,
            "alerts": coach["priority_alerts"],
        },
        "comparison": {
            "user_ep": user_ep_total,
            "analyst_ep": analyst_ep_total,
            "user_live": user_live_pts,
            "analyst_live": analyst_live_pts,
            "diff": user_live_pts - analyst_live_pts,
            "user_bench": user_bench_pts,
            "rival_bench": rival_bench_pts,
            "user_rem_fx": user_rem_fx,
            "rival_rem_fx": rival_rem_fx,
            "diffs_user": diffs_user,
            "diffs_rival": diffs_rival,
        },
        "history": user_history.get("current", []),
        "market_pool": market_pool,
        "price_watch": price_watch,
    }

    tg_status = notify_telegram_if_needed(report, prev_report)
    (root_dir / "latest_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"OK GW{event_id} | U:{user_live_pts} vs R:{analyst_live_pts} (AVG:{avg_pts}) | TG:{tg_status}")


if __name__ == "__main__":
    main()
