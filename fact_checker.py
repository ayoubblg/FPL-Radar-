import re
from typing import Any, Dict, List, Set


def _allowed_names(report: Dict[str, Any]) -> Set[str]:
    names: Set[str] = set()
    for p in report.get("squad") or []:
        n = str(p.get("name") or "").strip()
        if n:
            names.add(n.lower())
    plan = report.get("action_plan") or {}
    tr = (plan.get("transfer_advice") or {}).get("primary") or {}
    for k in ("out_name", "in_name"):
        if tr.get(k):
            names.add(str(tr[k]).strip().lower())
    cap = plan.get("captain_matrix") or {}
    for k in ("safe", "differential"):
        obj = cap.get(k) or {}
        if obj.get("name"):
            names.add(str(obj["name"]).strip().lower())
    return names


def _risky_names(report: Dict[str, Any]) -> Set[str]:
    risky: Set[str] = set()
    for p in report.get("squad") or []:
        if p.get("risk") and p.get("name"):
            risky.add(str(p["name"]).strip().lower())
    return risky


def _clean_text_against_facts(text: str, allowed: Set[str], risky: Set[str]) -> str:
    txt = re.sub(r"\s+", " ", str(text or "")).strip()
    if not txt:
        return ""

    if re.search(r"(إنذار|بطاقة صفراء|إيقاف|موقوف|إصابة)", txt):
        mentions_risky = any(r in txt.lower() for r in risky)
        if not mentions_risky and not risky:
            txt = re.sub(
                r"[^.،؛]*?(إنذار|بطاقة صفراء|إيقاف|موقوف|إصابة)[^.،؛]*[.،؛]?",
                "",
                txt,
            ).strip()

    txt = re.sub(r"\b([A-Za-zÀ-ÿ\.\-]{3,})g\b", r"\1", txt)

    foreign_tokens = [
        "liverpool", "arsenal", "chelsea", "tottenham", "spurs",
        "ipswich", "coventry", "isak", "wirtz", "szoboszlai", "gabriel",
    ]
    txt_low = txt.lower()
    for tok in foreign_tokens:
        if tok in txt_low and not any(tok in a for a in allowed):
            return ""

    return txt.strip(" .،؛")


def verify_ai_output(
    report: Dict[str, Any],
    ai_out: Dict[str, Any],
    fallback_sections: Dict[str, Any],
) -> Dict[str, Any]:
    allowed = _allowed_names(report)
    risky = _risky_names(report)
    valid_ids = {str(p.get("id")) for p in (report.get("squad") or []) if p.get("id") is not None}

    raw_notes = ai_out.get("player_notes") or {}
    clean_notes: Dict[str, str] = {}
    if isinstance(raw_notes, dict):
        for k, v in raw_notes.items():
            sid = str(k).strip()
            if sid not in valid_ids:
                continue
            cleaned = _clean_text_against_facts(str(v), allowed, risky)
            if cleaned:
                clean_notes[sid] = cleaned

    def clean_list(items: Any, fb: List[str], limit: int = 5) -> List[str]:
        if not isinstance(items, list):
            return fb
        out: List[str] = []
        for item in items:
            c = _clean_text_against_facts(str(item), allowed, risky)
            if c and c not in out:
                out.append(c)
        return out[:limit] if out else fb

    verdict = _clean_text_against_facts(ai_out.get("team_verdict", ""), allowed, risky)
    if not verdict:
        verdict = str((report.get("decision") or {}).get("headline") or "")

    plan_txt = _clean_text_against_facts(ai_out.get("next_gw_plan", ""), allowed, risky)
    if not plan_txt:
        plan_txt = str((report.get("action_plan") or {}).get("order_line") or "")

    lesson = _clean_text_against_facts(ai_out.get("lesson_learned", ""), allowed, risky)

    chips_guard = (report.get("action_plan") or {}).get("chips_guard") or {}
    rem = chips_guard.get("remaining_chips") or []
    left = chips_guard.get("gws_left_in_half")
    chips_note = _clean_text_against_facts(ai_out.get("chips_note", ""), allowed, risky)
    if rem and left is not None and left <= 2:
        chips_note = f"تبقّت {left} جولات على إغلاق النصف الأول؛ المتبقي: {', '.join(rem)}."
    elif not chips_note:
        chips_note = fallback_sections["chips_note"]

    return {
        "team_verdict": verdict,
        "next_gw_plan": plan_txt,
        "lesson_learned": lesson or "اعتمد على الأرقام والجاهزية قبل أي تبديل أو خصم نقاط.",
        "chips_note": chips_note,
        "checklist": clean_list(ai_out.get("checklist"), fallback_sections["checklist"], 5),
        "events": clean_list(ai_out.get("events"), fallback_sections["events"], 5),
        "fixtures_plan": clean_list(ai_out.get("fixtures_plan"), fallback_sections["fixtures_plan"], 4),
        "player_notes": clean_notes,
    }
