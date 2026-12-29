import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FIXTURES_URL = "https://fantasy.premierleague.com/api/fixtures/"
USER_AGENT = "Mozilla/5.0 (compatible; FPLRadarV2/2.8; +https://ayoublbg.github.io)"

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
            "strength_att": t.get("strength_attack_home", 1000),
            "strength_def": t.get("strength_defence_home", 1000),
        }
        for t in teams
    }


def build_horizon_fixtures(fixtures: list[dict], start_event_id: int | None, horizon: int = 3):
    """يجمع الخصوم وFDR لأفق 3 جولات قادمة لتجنب مطاردة فورة جولة واحدة."""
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


def fetch_live_elements(event_id: int | None) -> dict[int, dict]:
    if not event_id:
        return {}
    try:
        data = fetch_json(f"https://fantasy.premierleague.com/api/event/{int(event_id)}/live/", timeout=12)
        out = {}
        for row in data.get("elements") or []:
            eid = row.get("id")
            st = row.get("stats") or {}
            if eid is not None:
                out[int(eid)] = {
                    "live_points": int(st.get("total_points") or 0),
                    "minutes": int(st.get("minutes") or 0),
                    "bonus": int(st.get("bonus") or 0),
                    "bps": int(st.get("bps") or 0),
                }
        return out
    except Exception:
        return {}


def match_element(name_or_alias: str, elements_by_id: dict, alias_index: dict):
    if not name_or_alias:
        return None
    cleaned = re.sub(r"\s*\(.*?\)\s*", "", str(name_or_alias)).strip()
    key = norm_text(cleaned)
    if key in alias_index:
        return elements_by_id.get(alias_index[key])
    for el in elements_by_id.values():
        candidates = [
            el.get("web_name", ""),
            f"{el.get('first_name', '')} {el.get('second_name', '')}",
            el.get("second_name", ""),
        ]
        if any(norm_text(c) == key for c in candidates):
            return el
    for el in elements_by_id.values():
        wn = norm_text(el.get("web_name", ""))
        if key and (wn.startswith(key) or key.startswith(wn)):
            return el
    return None


def compute_horizon_score(el: dict, fx_list: list, live_info: dict | None = None) -> tuple[float, float]:
    """يرجع (score_3gw, ep_3gw_avg) بناءً على EP + xGI + الدقائق + سلسلة 3 جولات."""
    ep_next = float(el.get("ep_next") or 0.0)
    form = float(el.get("form") or 0.0)
    ppg = float(el.get("points_per_game") or 0.0)
    xg = float(el.get("expected_goals") or 0.0)
    xa = float(el.get("expected_assists") or 0.0)
    xgi_rate = (xg + xa) / max(1.0, float(el.get("minutes") or 1.0) / 90.0)

    chance = el.get("chance_of_playing_next_round")
    if chance is None:
        chance = 100 if el.get("status") == "a" else 0
    chance_factor = max(0.0, min(1.0, float(chance) / 100.0))

    mins = int(el.get("minutes") or 0)
    mins_factor = 0.65 if mins < 270 else (0.88 if mins < 630 else 1.0)

    if fx_list:
        fdrs = [x[3] for x in fx_list[:3]]
        avg_fdr = sum(fdrs) / len(fdrs)
    else:
        avg_fdr = 3.0

    fdr_factor = max(0.72, min(1.25, 1.0 + (3.0 - avg_fdr) * 0.11))
    status_penalty = 0.20 if el.get("status") not in ("a", None) else 1.0

    # أفق 3 جولات تقريبي لتفادي ملاحقة فورة مباراة واحدة
    ep_3gw = round(ep_next * (0.45 + 0.55 * fdr_factor), 2)
    base = (ep_next * 0.45 + ep_3gw * 0.25 + form * 0.15 + ppg * 0.10 + xgi_rate * 2.2)
    score = round(base * chance_factor * mins_factor * status_penalty, 2)

    if live_info and live_info.get("minutes", 0) > 0 and live_info.get("bonus", 0) > 0:
        score = round(score + 0.15, 2)
    return score, ep_3gw


def serialize_player(el: dict, teams_map: dict, horizon_map: dict, live_map: dict, custom_name: str | None = None):
    pid = el["id"]
    tid = el["team"]
    t_info = teams_map.get(tid, {"short": "", "name": "", "code": 0})
    fx_list = horizon_map.get(tid, [])
    if fx_list:
        _, opp_id, is_home, fdr = fx_list[0]
        opp_short = teams_map.get(opp_id, {}).get("short", "—")
        next_opp = f"{opp_short} ({'H' if is_home else 'A'})"
        fdr_3gw = round(sum(x[3] for x in fx_list[:3]) / len(fx_list[:3]), 1)
    else:
        fdr, fdr_3gw = 3, 3.0
        next_opp = "—"

    code = el.get("code", 0)
    t_code = t_info.get("code", 0)
    pos = el.get("element_type", 3)
    status = el.get("status", "a")
    chance = el.get("chance_of_playing_next_round")
    if chance is None:
        chance = 100 if status == "a" else 0

    live_info = live_map.get(pid, {})
    score, ep_3gw = compute_horizon_score(el, fx_list, live_info)

    photo_url = f"https://resources.premierleague.com/premierleague/photos/players/110x140/p{code}.png" if code else ""
    shirt_suffix = "1-110" if (pos == 1 and t_code) else "110"
    jersey_url = (
        f"https://fantasy.premierleague.com/dist/img/shirts/standard/shirt_{t_code}_{shirt_suffix}.png"
        if t_code else ""
    )

    return {
        "id": pid,
        "name": custom_name or el.get("web_name", ""),
        "web_name": el.get("web_name", ""),
        "pos": pos,
        "pos_label": POS_LABELS.get(pos, "MID"),
        "team_id": tid,
        "team_short": t_info.get("short", ""),
        "price": round(float(el.get("now_cost", 0)) / 10.0, 1),
        "ep_next": round(float(el.get("ep_next") or 0.0), 2),
        "ep_3gw": ep_3gw,
        "fdr_3gw": fdr_3gw,
        "form": float(el.get("form") or 0.0),
        "total_points": int(el.get("total_points") or 0),
        "live_points": int(live_info.get("live_points") or 0),
        "live_minutes": int(live_info.get("minutes") or 0),
        "points_per_game": float(el.get("points_per_game") or 0.0),
        "selected_by_percent": float(el.get("selected_by_percent") or 0.0),
        "minutes": int(el.get("minutes") or 0),
        "xg": float(el.get("expected_goals") or 0.0),
        "xa": float(el.get("expected_assists") or 0.0),
        "ict": float(el.get("ict_index") or 0.0),
        "chance": int(chance),
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "news": el.get("news") or "",
        "next_opp": next_opp,
        "fdr": int(fdr),
        "score": score,
        "photo_url": photo_url,
        "jersey_url": jersey_url,
    }


def extract_raw_players(team_cfg: dict) -> list[str]:
    if not isinstance(team_cfg, dict):
        return []
    for key in ("players", "squad", "picks", "players_preview"):
        val = team_cfg.get(key)
        if isinstance(val, list) and val:
            out = []
            for item in val:
                if isinstance(item, dict):
                    out.append(item.get("name") or item.get("web_name") or str(item.get("id", "")))
                else:
                    out.append(str(item))
            return [x for x in out if x]
    return []


def try_fetch_fpl_picks(entry_id, event_id: int, elements_by_id: dict, teams_map: dict, horizon_map: dict, live_map: dict):
    if not entry_id:
        return [], "", ""
    try:
        data = fetch_json(f"https://fantasy.premierleague.com/api/entry/{int(entry_id)}/event/{int(event_id)}/picks/", timeout=12)
        picks = data.get("picks") or []
        if not picks:
            return [], "", ""
        squad, cap_name, vc_name = [], "", ""
        for pk in sorted(picks, key=lambda x: x.get("position", 99)):
            el = elements_by_id.get(pk.get("element"))
            if not el:
                continue
            p = serialize_player(el, teams_map, horizon_map, live_map)
            squad.append(p)
            if pk.get("is_captain"):
                cap_name = p["name"]
            if pk.get("is_vice_captain"):
                vc_name = p["name"]
        return squad, cap_name, vc_name
    except Exception:
        return [], "", ""


def analyze_stacking(squad: list[dict]) -> dict:
    club_counts = {}
    club_positions = {}
    for p in squad:
        short = p.get("team_short") or str(p.get("team_id"))
        club_counts[short] = club_counts.get(short, 0) + 1
        club_positions.setdefault(short, []).append(p.get("pos"))

    gk_def_stacks = [
        club for club, pos_list in club_positions.items()
        if (1 in pos_list and 2 in pos_list)
    ]
    heavy_clubs = {c: n for c, n in club_counts.items() if n >= 3}
    return {
        "club_counts": club_counts,
        "gk_def_stacks": gk_def_stacks,
        "heavy_clubs": heavy_clubs,
        "has_stacking_risk": bool(gk_def_stacks or heavy_clubs),
    }


def optimize_analyst_squad(serialized_all: list[dict], budget_m: float = 100.0) -> list[dict]:
    """
    محسّن رياضي مقيد (Beam/Greedy مع إصلاح ميزانية وتجنب تكديس GK+DEF):
    - 15 لاعباً: 2 GK, 5 DEF, 5 MID, 3 FWD
    - ميزانية <= budget_m (مع سقوط تلقائي إذا كانت الأسعار المحدّثة تتجاوزها)
    - حد أقصى 3 من كل نادٍ + منع تكديس GK+DEF من نفس النادي
    """
    pool = [p for p in serialized_all if p["status"] == "a" and p["chance"] >= 50]
    if len(pool) < 15:
        pool = list(serialized_all)

    def solve(enforce_budget: bool, avoid_gk_def: bool) -> list[dict]:
        by_pos = {
            1: sorted([p for p in pool if p["pos"] == 1], key=lambda x: x["score"], reverse=True),
            2: sorted([p for p in pool if p["pos"] == 2], key=lambda x: x["score"], reverse=True),
            3: sorted([p for p in pool if p["pos"] == 3], key=lambda x: x["score"], reverse=True),
            4: sorted([p for p in pool if p["pos"] == 4], key=lambda x: x["score"], reverse=True),
        }
        quotas = [(1, 2), (2, 5), (3, 5), (4, 3)]
        picked = []
        used_ids = set()
        team_cnt = {}
        gk_teams = set()
        def_teams = set()
        spent = 0.0

        # أولاً: ضمان أرخص/أفضل أساسيات لكل مركز ضمن الميزانية
        for pos, q in quotas:
            candidates = by_pos[pos]
            for p in candidates:
                if len([x for x in picked if x["pos"] == pos]) >= q:
                    break
                if p["id"] in used_ids:
                    continue
                tid = p["team_id"]
                if team_cnt.get(tid, 0) >= 3:
                    continue
                if avoid_gk_def:
                    if pos == 1 and tid in def_teams:
                        continue
                    if pos == 2 and tid in gk_teams:
                        continue
                rem_slots = 15 - len(picked) - 1
                min_rem_cost = rem_slots * 4.0
                if enforce_budget and (spent + p["price"] + min_rem_cost) > budget_m:
                    continue
                picked.append(p)
                used_ids.add(p["id"])
                team_cnt[tid] = team_cnt.get(tid, 0) + 1
                if pos == 1:
                    gk_teams.add(tid)
                elif pos == 2:
                    def_teams.add(tid)
                spent += p["price"]

        if len(picked) < 15:
            for p in sorted(pool, key=lambda x: x["score"], reverse=True):
                if len(picked) >= 15:
                    break
                if p["id"] not in used_ids:
                    picked.append(p)
                    used_ids.add(p["id"])
        return picked

    picked = solve(True, True)
    if len(picked) < 15:
        picked = solve(False, True)
    if len(picked) < 15:
        picked = solve(False, False)

    # اختيار 11 أساسياً قانونياً بأعلى score
    starters, used = [], set()
    s_pos = {1: 0, 2: 0, 3: 0, 4: 0}
    s_caps = {1: 1, 2: 5, 3: 5, 4: 3}
    for pos, req in [(1, 1), (2, 3), (3, 3), (4, 1)]:
        cands = sorted([p for p in picked if p["pos"] == pos], key=lambda x: x["score"], reverse=True)
        for p in cands[:req]:
            starters.append(p)
            used.add(p["id"])
            s_pos[pos] += 1

    for p in sorted(picked, key=lambda x: x["score"], reverse=True):
        if len(starters) >= 11:
            break
        if p["id"] in used:
            continue
        pos = p["pos"]
        if s_pos[pos] < s_caps[pos]:
            starters.append(p)
            used.add(p["id"])
            s_pos[pos] += 1

    bench_out = sorted([p for p in picked if p["id"] not in used and p["pos"] != 1], key=lambda x: x["score"], reverse=True)
    bench_gk = [p for p in picked if p["id"] not in used and p["pos"] == 1]
    return starters + bench_out + bench_gk


def fetch_rss_news(queries: list[str], limit: int = 6) -> list[dict]:
    items = []
    for q in queries[:3]:
        url = f"https://news.google.com/rss/search?q={quote(q + ' FPL injury')}&hl=en-GB&gl=GB&ceid=GB:en"
        try:
            req = Request(url, headers={"User-Agent": USER_AGENT})
            xml_data = urlopen(req, timeout=8).read()
            root = ET.fromstring(xml_data)
            for it in root.findall(".//item")[:2]:
                title = (it.findtext("title") or "").strip()
                link = (it.findtext("link") or "").strip()
                if title and link:
                    items.append({"player": q, "title": title, "link": link})
                if len(items) >= limit:
                    return items
        except (URLError, TimeoutError, ET.ParseError, Exception):
            continue
    return items


def sanitize_verdict(text: str, stack_info: dict) -> str:
    """حارس تدقيق ذاتي يمنع التناقضات الواضحة بين النص وأرقام التقرير."""
    cleaned = text.strip()
    if stack_info.get("heavy_clubs"):
        forbad = ["لا تكدس", "بدون تكدس", "لا يوجد تكدس"]
        for phrase in forbad:
            cleaned = cleaned.replace(phrase, "توجد أندية بـ 3 لاعبين")
    return cleaned


def run_gemini_analyst_decision(
    squad: list[dict],
    analyst_squad: list[dict],
    stack_info: dict,
    comp_status: str,
    bank_m: float,
    ft: int,
    news_feed: list[dict],
) -> dict:
    """يجعل Gemini يشارك في القرار التحليلي (كابتن أمان/فارق، نقد التكدس، خطوة الجولة) وليس تلخيصاً فقط."""
    ranked = sorted(squad, key=lambda p: (p["score"], p["ep_3gw"]), reverse=True)
    top_3 = [{"name": p["name"], "score": p["score"], "ep_next": p["ep_next"], "ep_3gw": p["ep_3gw"], "opp": p["next_opp"]} for p in ranked[:3]]
    u_ep = round(sum(p["ep_next"] for p in squad[:11]), 1)
    a_ep = round(sum(p["ep_next"] for p in analyst_squad[:11]), 1)

    fallback = {
        "safe_captain": top_3[0]["name"] if top_3 else "",
        "differential_captain": top_3[1]["name"] if len(top_3) > 1 else (top_3[0]["name"] if top_3 else ""),
        "stacking_verdict": (
            f"تحذير تكدس: أندية بـ 3 لاعبين {stack_info['heavy_clubs']}، ارتباط GK+DEF في {stack_info['gk_def_stacks']}."
            if stack_info["has_stacking_risk"]
            else "توزيع الأندية متوازن نسبياً."
        ),
        "ai_verdict": (
            f"الامتثال {comp_status} | الرصيد £{bank_m:.1f}m | FT {ft}. "
            f"EP الأساسي: أنت {u_ep} مقابل المحلل {a_ep}. "
            f"أقوى رهان كابتن: {top_3[0]['name'] if top_3 else '-'}."
        ),
    }

    api_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if not api_key:
        return fallback

    model = (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={quote(api_key)}"
    payload_obj = {
        "compliance": comp_status,
        "bank_millions": bank_m,
        "free_transfers": ft,
        "user_ep_xi": u_ep,
        "analyst_ep_xi": a_ep,
        "top_captain_candidates": top_3,
        "stacking": stack_info,
        "news": [f"{n.get('player')}: {n.get('title')}" for n in news_feed[:4]],
    }
    prompt = (
        "أنت كبير محللي FPL. حلّل المعطيات التالية وأعد JSON فقط بالمفاتيح: "
        "safe_captain, differential_captain, stacking_verdict, ai_verdict. "
        "التزم حرفياً بقيم stacking ولا تناقضها أبداً. اكتب بالعربية المركزة.\n"
        + json.dumps(payload_obj, ensure_ascii=False)
    )

    try:
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.25, "maxOutputTokens": 350, "responseMimeType": "application/json"},
        }).encode("utf-8")
        req = Request(endpoint, data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(req, timeout=14) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        text = raw.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
        parsed = json.loads(text)
        out = {**fallback, **{k: str(parsed.get(k) or fallback[k]) for k in fallback}}
        out["stacking_verdict"] = sanitize_verdict(out["stacking_verdict"], stack_info)
        out["ai_verdict"] = sanitize_verdict(out["ai_verdict"], stack_info)
        return out
    except Exception:
        return fallback


def main():
    root_dir = Path(__file__).resolve().parent
    team_cfg = load_json_file(root_dir / "team.json", {})
    prev_report = load_json_file(root_dir / "latest_report.json", {})
    aliases_cfg = load_json_file(root_dir / "aliases.json", {})

    bootstrap = fetch_json(BOOTSTRAP_URL)
    fixtures = fetch_json(FIXTURES_URL)

    events = bootstrap.get("events", [])
    cur_ev = next((e for e in events if e.get("is_current")), None)
    next_ev = next((e for e in events if e.get("is_next")), None) or cur_ev or {}
    event_id = next_ev.get("id", 18)
    live_ev_id = (cur_ev or next_ev).get("id", event_id)

    deadline_str = next_ev.get("deadline_time", "")
    hours_left = None
    if deadline_str:
        dl_dt = datetime.fromisoformat(deadline_str.replace("Z", "+00:00"))
        hours_left = round((dl_dt - datetime.now(timezone.utc)).total_seconds() / 3600.0, 1)

    teams_map = build_team_maps(bootstrap.get("teams", []))
    horizon_map = build_horizon_fixtures(fixtures, event_id, horizon=3)
    live_map = fetch_live_elements(live_ev_id)
    elements = bootstrap.get("elements", [])
    elements_by_id = {e["id"]: e for e in elements}

    alias_index = {norm_text(k): int(v) for k, v in (aliases_cfg.items() if isinstance(aliases_cfg, dict) else [])}
    serialized_all = [serialize_player(e, teams_map, horizon_map, live_map) for e in elements]

    raw_players = extract_raw_players(team_cfg)
    squad, missing = [], []
    for name in raw_players:
        el = match_element(name, elements_by_id, alias_index)
        if el:
            squad.append(serialize_player(el, teams_map, horizon_map, live_map, custom_name=name))
        else:
            missing.append(name)

    api_cap, api_vc = "", ""
    if not squad:
        entry_id = team_cfg.get("entry_id") or team_cfg.get("team_id") or os.getenv("FPL_ENTRY_ID")
        squad, api_cap, api_vc = try_fetch_fpl_picks(entry_id, event_id, elements_by_id, teams_map, horizon_map, live_map)

    if not squad and isinstance(prev_report.get("squad"), list) and prev_report["squad"]:
        squad = prev_report["squad"]

    starters = squad[:11]
    bench = squad[11:15]
    starter_ids = [p["id"] for p in starters]

    pos_cnt = {1: 0, 2: 0, 3: 0, 4: 0}
    for p in starters:
        pos_cnt[p["pos"]] = pos_cnt.get(p["pos"], 0) + 1

    team_cnt = {}
    for p in squad:
        team_cnt[p["team_id"]] = team_cnt.get(p["team_id"], 0) + 1

    reasons = []
    if len(squad) != 15:
        reasons.append(f"عدد لاعبي القائمة {len(squad)}/15.")
    if missing:
        reasons.append(f"لم تُطابق أسماء: {', '.join(missing)}.")
    if pos_cnt[1] != 1:
        reasons.append(f"عدد حراس الأساسي {pos_cnt[1]} (المطلوب 1).")
    if not (3 <= pos_cnt[2] <= 5 and 3 <= pos_cnt[3] <= 5 and 1 <= pos_cnt[4] <= 3):
        reasons.append(f"تشكيلة غير قانونية: {pos_cnt[2]}-{pos_cnt[3]}-{pos_cnt[4]}.")
    over_teams = [teams_map[tid]["short"] for tid, c in team_cnt.items() if c > 3]
    if over_teams:
        reasons.append(f"تجاوز حد 3 لاعبين من نفس النادي: {', '.join(over_teams)}.")

    comp_status = "PASS" if not reasons else "FAIL"

    ranked_starters = sorted(starters, key=lambda p: (p["score"], p["ep_3gw"]), reverse=True)
    squad_names_norm = {norm_text(p["name"]): p["name"] for p in squad}
    cfg_cap = norm_text(str(team_cfg.get("captain") or ""))
    cfg_vc = norm_text(str(team_cfg.get("vice_captain") or ""))

    captain_name = squad_names_norm.get(cfg_cap) or api_cap or (ranked_starters[0]["name"] if ranked_starters else "")
    vc_name = squad_names_norm.get(cfg_vc) or api_vc or (ranked_starters[1]["name"] if len(ranked_starters) > 1 else "")

    bank_m = float(team_cfg.get("bank_millions", prev_report.get("bank_millions", 0.0)) or 0.0)
    ft = int(team_cfg.get("free_transfers", prev_report.get("free_transfers", 1)) or 0)

    rival_entry_id = team_cfg.get("rival_entry_id") or os.getenv("FPL_RIVAL_ENTRY_ID")
    analyst_squad, _, _ = try_fetch_fpl_picks(rival_entry_id, live_ev_id, elements_by_id, teams_map, horizon_map, live_map)
    if len(analyst_squad) < 15:
        analyst_squad = optimize_analyst_squad(serialized_all, budget_m=100.0)

    stack_info = analyze_stacking(analyst_squad)
    flagged_names = [p["name"] for p in squad if p["status"] != "a" or p["chance"] < 75]
    news_feed = fetch_rss_news(flagged_names or ([captain_name] if captain_name else ["Premier League"]))
    ai_dec = run_gemini_analyst_decision(squad, analyst_squad, stack_info, comp_status, bank_m, ft, news_feed)

    user_ep_total = round(sum(p["ep_next"] for p in starters), 1)
    analyst_ep_total = round(sum(p["ep_next"] for p in analyst_squad[:11]), 1)
    user_live_pts = sum(p.get("live_points", 0) for p in starters)
    analyst_live_pts = sum(p.get("live_points", 0) for p in analyst_squad[:11])

    report = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "deadline": {"event_id": event_id, "deadline_time": deadline_str, "hours_left": hours_left},
        "bank_millions": bank_m,
        "free_transfers": ft,
        "compliance": {"status": comp_status, "reasons": reasons},
        "squad": squad,
        "analyst_squad": analyst_squad,
        "stacking": stack_info,
        "lineup_plan": {
            "formation": f"{pos_cnt[2]}-{pos_cnt[3]}-{pos_cnt[4]}",
            "starters_ids": starter_ids,
            "starters": starters,
            "bench": bench,
        },
        "decision_engine": {
            "captain": captain_name,
            "vice_captain": vc_name,
            "safe_captain": ai_dec["safe_captain"],
            "differential_captain": ai_dec["differential_captain"],
            "stacking_verdict": ai_dec["stacking_verdict"],
            "analysis_summary": {
                "verdict": "الاحتفاظ بالتبديل ومراقبة الجاهزية" if comp_status == "PASS" else "مراجعة الامتثال فوراً",
                "ai_verdict": ai_dec["ai_verdict"],
            },
        },
        "comparison": {
            "user_ep_total": user_ep_total,
            "analyst_ep_total": analyst_ep_total,
            "user_live_points": user_live_pts,
            "analyst_live_points": analyst_live_pts,
        },
        "risk_warnings": [f"{p['name']}: {p['status_label']} ({p['chance']}%)" for p in squad if p["status"] != "a" or p["chance"] < 75],
        "news_feed": news_feed,
    }

    (root_dir / "latest_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Updated latest_report.json for GW{event_id} ({comp_status}, live_u={user_live_pts}, live_a={analyst_live_pts})")


if __name__ == "__main__":
    main()
