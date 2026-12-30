import re
from typing import Any, Dict, List, Set


def _risky_names(squad: List[Dict[str, Any]]) -> Set[str]:
    return {
        str(p.get("name") or "").strip().lower()
        for p in squad
        if p.get("risk") and p.get("name")
    }


def _normalize_text(text: str) -> str:
    txt = re.sub(r"\s+", " ", str(text or "")).strip()
    txt = re.sub(r"\b([A-Za-zÀ-ÿ\.\-]{3,})g\b", r"\1", txt)
    return txt.strip(" .،؛")


def _clean_line(text: str, risky: Set[str]) -> str:
    txt = _normalize_text(text)
    if not txt:
        return ""
    if not risky and re.search(r"(موقوف رسمياً|إصابة مؤكدة|يغيب رسمياً)", txt):
        txt = re.sub(
            r"[^.،؛]*?(موقوف رسمياً|إصابة مؤكدة|يغيب رسمياً)[^.،؛]*[.،؛]?",
            "",
            txt,
        ).strip()
        txt = _normalize_text(txt)
    return txt


def _dedupe_lines(lines: List[str], fallback: List[str], limit: int = 5) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for raw in list(lines) + list(fallback):
        cleaned = _normalize_text(raw)
        key = re.sub(r"[\W_]+", "", cleaned.lower())
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= limit:
            break
    return out


def format_chips_note(chips_guard: Dict[str, Any], raw_note: str = "") -> str:
    rem = chips_guard.get("remaining_chips") or []
    left = chips_guard.get("gws_left_in_half")
    if rem and left is not None and int(left) <= 2:
        n = int(left)
        if n == 1:
            rem_txt = "جولة واحدة"
        elif n == 2:
            rem_txt = "جولتان"
        else:
            rem_txt = "آخر جولة"
        return f"تبقّت {rem_txt} على إغلاق النصف؛ المتبقي: {', '.join(rem)}."
    cleaned = _normalize_text(raw_note)
    return cleaned or "راجع الخواص المتبقية قبل إغلاق النصف."


def verify_single_account_analysis(
    bundle: Dict[str, Any],
    ai_block: Dict[str, Any],
    fallback_block: Dict[str, Any],
) -> Dict[str, Any]:
    squad = bundle.get("squad") or []
    risky = _risky_names(squad)
    valid_ids = {str(p.get("id")) for p in squad if p.get("id") is not None}
    plan = bundle.get("action_plan") or {}
    safe_cap = ((plan.get("captain_matrix") or {}).get("safe") or {}).get("name") or ""

    verdict = _clean_line(ai_block.get("team_verdict", ""), risky) or fallback_block.get("team_verdict", "")
    next_plan = _clean_line(ai_block.get("next_gw_plan", ""), risky) or fallback_block.get("next_gw_plan", "")
    lesson = _clean_line(ai_block.get("lesson_learned", ""), risky) or fallback_block.get("lesson_learned", "")
    chips_note = format_chips_note(plan.get("chips_guard") or {}, ai_block.get("chips_note", ""))

    def clean_list(key: str, limit: int) -> List[str]:
        raw = ai_block.get(key)
        fb = fallback_block.get(key) or []
        items = [_clean_line(str(x), risky) for x in raw] if isinstance(raw, list) else []
        items = [x for x in items if x]
        return _dedupe_lines(items, fb, limit)

    checklist = clean_list("checklist", 4)
    events = clean_list("events", 4)
    fixtures_plan = clean_list("fixtures_plan", 3)

    raw_notes = ai_block.get("player_notes") or {}
    clean_notes: Dict[str, str] = {}
    seen_notes: Set[str] = set()
    if isinstance(raw_notes, dict):
        for k, v in raw_notes.items():
            sid = str(k).strip()
            if sid not in valid_ids:
                continue
            cleaned = _clean_line(str(v), risky)
            if not cleaned:
                continue
            if safe_cap and sid == str(((plan.get("captain_matrix") or {}).get("safe") or {}).get("id")):
                cleaned = re.sub(r"الأفضل للشارة[^\.]*", f"خيار الكابتن الآمن ({safe_cap})", cleaned)
            nkey = re.sub(r"[\W_]+", "", cleaned.lower())
            if nkey in seen_notes:
                continue
            seen_notes.add(nkey)
            clean_notes[sid] = cleaned

    return {
        "team_verdict": verdict,
        "next_gw_plan": next_plan,
        "lesson_learned": lesson,
        "chips_note": chips_note,
        "checklist": checklist,
        "events": events,
        "fixtures_plan": fixtures_plan,
        "player_notes": clean_notes,
    }


def verify_ai_output(
    report: Dict[str, Any],
    ai_out: Dict[str, Any],
    fallback_sections: Dict[str, Any],
) -> Dict[str, Any]:
    accounts = report.get("accounts") or {}
    user_bundle = accounts.get("user") or {}
    rival_bundle = accounts.get("rival") or {}

    fb_user = fallback_sections.get("user_analysis") or {}
    fb_rival = fallback_sections.get("rival_analysis") or {}

    user_ai = ai_out.get("user_analysis") if isinstance(ai_out.get("user_analysis"), dict) else ai_out
    rival_ai = ai_out.get("rival_analysis") if isinstance(ai_out.get("rival_analysis"), dict) else {}

    user_verified = verify_single_account_analysis(user_bundle, user_ai, fb_user)
    rival_verified = verify_single_account_analysis(rival_bundle, rival_ai, fb_rival)

    return {
        "user_analysis": user_verified,
        "rival_analysis": rival_verified,
        # توافق خلفي للحقول المباشرة في الواجهة
        "team_verdict": user_verified["team_verdict"],
        "next_gw_plan": user_verified["next_gw_plan"],
        "lesson_learned": user_verified["lesson_learned"],
        "chips_note": user_verified["chips_note"],
        "checklist": user_verified["checklist"],
        "events": user_verified["events"],
        "fixtures_plan": user_verified["fixtures_plan"],
        "player_notes": user_verified["player_notes"],
    }
