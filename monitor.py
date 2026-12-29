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
USER_AGENT = "Mozilla/5.0 (compatible; FPLRadarV2/2.7; +https://ayoublbg.github.io)"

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


def build_fixtures_map(fixtures: list[dict], next_event_id: int | None):
    opp_map = {}
    if not next_event_id:
        return opp_map
    for fx in fixtures:
        if fx.get("event") != next_event_id:
            continue
        h_id, a_id = fx.get("team_h"), fx.get("team_a")
        h_diff, a_diff = fx.get("team_h_difficulty", 3), fx.get("team_a_difficulty", 3)
        opp_map.setdefault(h_id, []).append((a_id, True, h_diff))
        opp_map.setdefault(a_id, []).append((h_id, False, a_diff))
    return opp_map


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


def compute_radar_score(el: dict, fdr: int) -> float:
    ep = float(el.get("ep_next") or 0.0)
    form = float(el.get("form") or 0.0)
    chance = el.get("chance_of_playing_next_round")
    if chance is None:
        chance = 100 if el.get("status") == "a" else 0
    chance_factor = max(0.0, min(1.0, float(chance) / 100.0))
    fdr_factor = {1: 1.22, 2: 1.12, 3: 1.0, 4: 0.88, 5: 0.76}.get(int(fdr or 3), 1.0)
    status_penalty = 0.25 if el.get("status") not in ("a", None) else 1.0
    return round((ep * 0.65 + form * 0.35) * chance_factor * fdr_factor * status_penalty, 2)


def serialize_player(el: dict, teams_map: dict, fixtures_map: dict, custom_name: str | None = None):
    pid = el["id"]
    tid = el["team"]
    t_info = teams_map.get(tid, {"short": "", "name": "", "code": 0})
    fx_list = fixtures_map.get(tid, [])
    if fx_list:
        opp_id, is_home, fdr = fx_list[0]
        opp_short = teams_map.get(opp_id, {}).get("short", "—")
        next_opp = f"{opp_short} ({'H' if is_home else 'A'})"
    else:
        fdr = 3
        next_opp = "—"

    code = el.get("code", 0)
    t_code = t_info.get("code", 0)
    pos = el.get("element_type", 3)
    status = el.get("status", "a")
    chance = el.get("chance_of_playing_next_round")
    if chance is None:
        chance = 100 if status == "a" else 0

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
        "form": float(el.get("form") or 0.0),
        "total_points": int(el.get("total_points") or 0),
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
        "score": compute_radar_score(el, int(fdr)),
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
    lp = team_cfg.get("lineup_preview") or team_cfg.get("lineup_plan") or {}
    combined = list(lp.get("starters") or []) + list(lp.get("bench") or [])
    return [x.get("name") if isinstance(x, dict) else str(x) for x in combined if x]


def try_fetch_fpl_picks(entry_id: int | None, event_id: int, elements_by_id: dict, teams_map: dict, fixtures_map: dict):
    if not entry_id:
        return [], None, None
    try:
        data = fetch_json(f"https://fantasy.premierleague.com/api/entry/{int(entry_id)}/event/{int(event_id)}/picks/", timeout=12)
        picks = data.get("picks") or []
        if not picks:
            return [], None, None
        squad, cap_name, vc_name = [], "", ""
        for pk in sorted(picks, key=lambda x: x.get("position", 99)):
            el = elements_by_id.get(pk.get("element"))
            if not el:
                continue
            p = serialize_player(el, teams_map, fixtures_map)
            squad.append(p)
            if pk.get("is_captain"):
                cap_name = p["name"]
            if pk.get("is_vice_captain"):
                vc_name = p["name"]
        return squad, cap_name, vc_name
    except Exception:
        return [], None, None


def build_analyst_squad(serialized_all: list[dict]) -> list[dict]:
    ranked = sorted(serialized_all, key=lambda p: (p["score"], p["ep_next"]), reverse=True)
    picked = []
    team_counts = {}
    pos_counts = {1: 0, 2: 0, 3: 0, 4: 0}
    pos_caps = {1: 2, 2: 5, 3: 5, 4: 3}

    for p in ranked:
        if len(picked) >= 15:
            break
        pos, tid = p["pos"], p["team_id"]
        if pos_counts[pos] >= pos_caps[pos] or team_counts.get(tid, 0) >= 3:
            continue
        picked.append(p)
        pos_counts[pos] += 1
        team_counts[tid] = team_counts.get(tid, 0) + 1

    starters = []
    used_ids = set()
    s_pos = {1: 0, 2: 0, 3: 0, 4: 0}
    s_caps = {1: 1, 2: 5, 3: 5, 4: 3}
    min_req = {1: 1, 2: 3, 3: 3, 4: 1}

    for pos, req in min_req.items():
        candidates = [p for p in picked if p["pos"] == pos and p["id"] not in used_ids]
        for p in candidates[:req]:
            starters.append(p)
            used_ids.add(p["id"])
            s_pos[pos] += 1

    for p in picked:
        if len(starters) >= 11:
            break
        if p["id"] in used_ids:
            continue
        pos = p["pos"]
        if s_pos[pos] < s_caps[pos]:
            starters.append(p)
            used_ids.add(p["id"])
            s_pos[pos] += 1

    bench_outfield = [p for p in picked if p["id"] not in used_ids and p["pos"] != 1]
    bench_gk = [p for p in picked if p["id"] not in used_ids and p["pos"] == 1]
    return starters + bench_outfield + bench_gk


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


def generate_ai_verdict(
    squad: list[dict],
    analyst_squad: list[dict],
    comp_status: str,
    bank_m: float,
    ft: int,
    news_feed: list[dict] | None = None,
) -> str:
    ranked = sorted(squad, key=lambda p: (p["score"], p["ep_next"]), reverse=True)
    top_cap = ranked[0] if ranked else None
    weak = [p for p in squad if p["status"] != "a" or p["chance"] < 75 or p["score"] < 3.0]
    u_ep = round(sum(p["ep_next"] for p in squad[:11]), 1)
    a_ep = round(sum(p["ep_next"] for p in analyst_squad[:11]), 1)

    news_titles = [
        f"{n.get('player', 'EPL')}: {n.get('title', '')}".strip(": ")
        for n in (news_feed or [])[:3]
        if n.get("title")
    ]

    local_summary = (
        f"الامتثال: {comp_status} | الرصيد: £{bank_m:.1f}m | التبديلات: {ft}. "
        f"أفضل خيار للشارة حالياً: {top_cap['name'] if top_cap else '-'} (S: {top_cap['score'] if top_cap else 0}). "
        f"مقارنة EP الأساسي: قائمتك {u_ep} مقابل المحلل {a_ep}. "
        + (f"تنبيهات: {', '.join(p['name'] for p in weak[:3])}." if weak else "لا توجد تنبيهات حادة.")
    )

    api_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if not api_key:
        return local_summary

    model = (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={quote(api_key)}"
    prompt = (
        "أنت محلل فانتازي الدوري الإنجليزي حاد ومنافس. اكتب 3 جمل عربية مركزة جداً حول: "
        "الكابتن، أضعف نقطة في القائمة، ومقارنة خطتك بخطة المحلل.\n"
        f"الملخص: {local_summary}\n"
        f"أخبار مختصرة: {' | '.join(news_titles) if news_titles else 'لا توجد'}"
    )

    try:
        payload = json.dumps(
            {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.4, "maxOutputTokens": 220},
            }
        ).encode("utf-8")
        req = Request(endpoint, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        text = " ".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        return text or local_summary
    except Exception:
        return local_summary


def main():
    root_dir = Path(__file__).resolve().parent
    team_cfg = load_json_file(root_dir / "team.json", {})
    prev_report = load_json_file(root_dir / "latest_report.json", {})
    aliases_cfg = load_json_file(root_dir / "aliases.json", {})

    bootstrap = fetch_json(BOOTSTRAP_URL)
    fixtures = fetch_json(FIXTURES_URL)

    events = bootstrap.get("events", [])
    next_ev = next((e for e in events if e.get("is_next")), None) or next((e for e in events if e.get("is_current")), {})
    event_id = next_ev.get("id", 18)

    deadline_str = next_ev.get("deadline_time", "")
    hours_left = None
    if deadline_str:
        dl_dt = datetime.fromisoformat(deadline_str.replace("Z", "+00:00"))
        hours_left = round((dl_dt - datetime.now(timezone.utc)).total_seconds() / 3600.0, 1)

    teams_map = build_team_maps(bootstrap.get("teams", []))
    fixtures_map = build_fixtures_map(fixtures, event_id)
    elements = bootstrap.get("elements", [])
    elements_by_id = {e["id"]: e for e in elements}

    alias_index = {norm_text(k): int(v) for k, v in (aliases_cfg.items() if isinstance(aliases_cfg, dict) else [])}
    serialized_all = [serialize_player(e, teams_map, fixtures_map) for e in elements]

    raw_players = extract_raw_players(team_cfg)
    squad, missing = [], []
    for name in raw_players:
        el = match_element(name, elements_by_id, alias_index)
        if el:
            squad.append(serialize_player(el, teams_map, fixtures_map, custom_name=name))
        else:
            missing.append(name)

    api_cap, api_vc = "", ""
    if not squad:
        entry_id = team_cfg.get("entry_id") or team_cfg.get("team_id") or os.getenv("FPL_ENTRY_ID")
        squad, api_cap, api_vc = try_fetch_fpl_picks(entry_id, event_id, elements_by_id, teams_map, fixtures_map)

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

    ranked_starters = sorted(starters, key=lambda p: (p["score"], p["ep_next"]), reverse=True)
    squad_names_norm = {norm_text(p["name"]): p["name"] for p in squad}
    cfg_cap = norm_text(str(team_cfg.get("captain") or ""))
    cfg_vc = norm_text(str(team_cfg.get("vice_captain") or ""))

    captain_name = squad_names_norm.get(cfg_cap) or api_cap or (ranked_starters[0]["name"] if ranked_starters else "")
    vc_name = squad_names_norm.get(cfg_vc) or api_vc or (ranked_starters[1]["name"] if len(ranked_starters) > 1 else "")

    analyst_squad = build_analyst_squad(serialized_all)
    user_ep_total = round(sum(p["ep_next"] for p in starters), 1)
    analyst_ep_total = round(sum(p["ep_next"] for p in analyst_squad[:11]), 1)
    user_names = {norm_text(p["web_name"]) for p in squad}
    analyst_names = {norm_text(p["web_name"]) for p in analyst_squad}
    shared_players = sorted(user_names.intersection(analyst_names))

    bank_m = float(team_cfg.get("bank_millions", prev_report.get("bank_millions", 0.0)) or 0.0)
    ft = int(team_cfg.get("free_transfers", prev_report.get("free_transfers", 1)) or 0)
    chips = team_cfg.get("chips") or prev_report.get("chips") or {
        "bench_boost": True,
        "triple_captain": True,
        "wildcard": False,
        "free_hit": False,
    }

    flagged_names = [p["name"] for p in squad if p["status"] != "a" or p["chance"] < 75]
    news_feed = fetch_rss_news(flagged_names or ([captain_name] if captain_name else ["Premier League"]))
    ai_verdict = generate_ai_verdict(squad, analyst_squad, comp_status, bank_m, ft, news_feed=news_feed)

    report = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "deadline": {"event_id": event_id, "deadline_time": deadline_str, "hours_left": hours_left},
        "bank_millions": bank_m,
        "free_transfers": ft,
        "chips": chips,
        "compliance": {"status": comp_status, "reasons": reasons},
        "squad": squad,
        "analyst_squad": analyst_squad,
        "lineup_plan": {
            "formation": f"{pos_cnt[2]}-{pos_cnt[3]}-{pos_cnt[4]}",
            "starters_ids": starter_ids,
            "starters": starters,
            "bench": bench,
        },
        "decision_engine": {
            "captain": captain_name,
            "vice_captain": vc_name,
            "analysis_summary": {
                "verdict": "الاحتفاظ بالتبديل ومراقبة الجاهزية" if comp_status == "PASS" else "مراجعة الامتثال فوراً",
                "ai_verdict": ai_verdict,
            },
        },
        "comparison": {
            "user_ep_total": user_ep_total,
            "analyst_ep_total": analyst_ep_total,
            "shared_count": len(shared_players),
            "shared_players": shared_players,
        },
        "risk_warnings": [f"{p['name']}: {p['status_label']} ({p['chance']}%)" for p in squad if p["status"] != "a" or p["chance"] < 75],
        "uncertainty_items": [f"الاعتماد على EP تقديري قبل إغلاق الجولة {event_id}."],
        "news_feed": news_feed,
    }

    (root_dir / "latest_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Updated latest_report.json for GW{event_id} ({comp_status}, squad={len(squad)})")


if __name__ == "__main__":
    main()
