import re
from typing import Any, Dict, List, Set


def _allowed_names(report: Dict[str, Any]) -> Set[str]:
    names: Set[str] = set()
    for p in report.get("squad") or []:
        n = str(p.get("name") or "").strip()
        if n:
            names.add(n.lower())
    for k in ("user_diffs", "rival_diffs"):
        for n in (report.get("comparison") or {}).get(k) or []:
            if str(n).strip():
                names.add(str(n).strip().lower())
    plan = report.get("action_plan") or {}
    tr = (plan.get("transfer_advice") or {}).get("primary") or {}
    for key in ("out_name", "in_name"):
        if tr.get(key):
            names.add(str(tr[key]).strip().lower())
    cap = plan.get("captain_matrix") or {}
    for key in ("safe", "differential"):
        obj = cap.get(key) or {}
        if obj.get("name"):
            names.add(str(obj["name"]).strip().lower())
    return names


def _risky_names(report: Dict[str, Any]) -> Set[str]:
    risky: Set[str] = set()
    for p in report.get("squad") or []:
        if p.get("risk") and p.get("name"):
            risky.add(str(p["name"]).strip().lower())
    return risky


def _normalize_text(text: str) -> str:
    txt = re.sub(r"\s+", " ", str(text or "")).strip()
    txt = re.sub(r"\b([A-Za-zÀ-ÿ\.\-]{3,})g\b", r"\1", txt)
    return txt.strip(" .،؛")


def _clean_line(text: str, allowed: Set[str], risky: Set[str], allow_rival_mentions: bool = True) -> str:
    txt = _normalize_text(text)
    if not txt:
        return ""

    # إذا لم يكن هناك أي لاعب في حالة خطر فعلية، أزل جملة الادعاء المباشر بالإصابة/الإيقاف فقط
    if not risky and re.search(r"(موقوف رسمياً|إصابة مؤكدة|يغيب رسمياً)", txt):
        txt = re.sub(
            r"[^.،؛]*?(موقوف رسمياً|إصابة مؤكدة|يغيب رسمياً)[^.،؛]*[.،؛]?",
            "",
            txt,
        ).strip()
        txt = _normalize_text(txt)

    # منع أسماء لاعبين/أندية أجنبية شائعة غير موجودة في المقارنة إذا لم يُسمح بذكر المنافس
    if not allow_rival_mentions:
        foreign = ("isak", "wirtz", "szoboszlai", "ipswich", "coventry")
        low = txt.lower()
        if any(tok in low and not any(tok in a for a in allowed) for tok in foreign):
            return ""

    return txt


def _dedupe_lines(lines: List[str], seen_global: Set[str], fallback: List[str], limit: int = 5) -> List[str]:
    out: List[str] = []
    for raw in lines:
        key = re.sub(r"[\W_]+", "", raw.lower())
        if not key or key in out or key in seen_global:
            continue
        out.append(raw)
        seen_global.add(key)
        if len(out) >= limit:
            break
    if out:
        return out
    for fb in fallback:
        key = re.sub(r"[\W_]+", "", fb.lower())
        if key and key not in out:
            out.append(fb)
    return out[:limit]


def verify_ai_output(
    report: Dict[str, Any],
    ai_out: Dict[str, Any],
    fallback_sections: Dict[str, Any],
) -> Dict[str, Any]:
    allowed = _allowed_names(report)
    risky = _risky_names(report)
    valid_ids = {str(p.get("id")) for p in (report.get("squad") or []) if p.get("id") is not None}
    seen_global: Set[str] = set()

    verdict = _clean_line(ai_out.get("team_verdict", ""), allowed, risky)
    if not verdict:
        verdict = str((report.get("decision") or {}).get("headline") or "")
    seen_global.add(re.sub(r"[\W_]+", "", verdict.lower()))

    outlook = _clean_line(ai_out.get("head_to_head_outlook", ""), allowed, risky)
    if not outlook:
        outlook = fallback_sections.get("head_to_head_outlook", "")
    if outlook:
        seen_global.add(re.sub(r"[\W_]+", "", outlook.lower()))

    plan_txt = _clean_line(ai_out.get("next_gw_plan", ""), allowed, risky)
    if not plan_txt:
        plan_txt = str((report.get("action_plan") or {}).get("order_line") or "")

    lesson = _clean_line(ai_out.get("lesson_learned", ""), allowed, risky)
    if not lesson:
        lesson = "وازن بين أمان الدقائق لفريقك وسقف الفروق أمام المنافس قبل حسم التبديل."

    chips_guard = (report.get("action_plan") or {}).get("chips_guard") or {}
    rem = chips_guard.get("remaining_chips") or []
    left = chips_guard.get("gws_left_in_half")
    chips_note = _clean_line(ai_out.get("chips_note", ""), allowed, risky)
    if rem and left is not None and left <= 2:
        chips_note = f"تبقّت {left} جولات على إغلاق النصف؛ المتبقي: {', '.join(rem)}."
    elif not chips_note:
        chips_note = fallback_sections.get("chips_note", "")

    def clean_list(key: str, limit: int) -> List[str]:
        raw = ai_out.get(key)
        fb = fallback_sections.get(key) or []
        if not isinstance(raw, list):
            return _dedupe_lines(fb, seen_global, fb, limit)
        cleaned = [_clean_line(str(x), allowed, risky) for x in raw]
        cleaned = [x for x in cleaned if x]
        return _dedupe_lines(cleaned, seen_global, fb, limit)

    checklist = clean_list("checklist", 5)
    events = clean_list("events", 5)
    fixtures_plan = clean_list("fixtures_plan", 4)

    raw_notes = ai_out.get("player_notes") or {}
    clean_notes: Dict[str, str] = {}
    seen_notes: Set[str] = set()
    if isinstance(raw_notes, dict):
        for k, v in raw_notes.items():
            sid = str(k).strip()
            if sid not in valid_ids:
                continue
            cleaned = _clean_line(str(v), allowed, risky, allow_rival_mentions=False)
            if not cleaned:
                continue
            nkey = re.sub(r"[\W_]+", "", cleaned.lower())
            if nkey in seen_notes:
                continue
            seen_notes.add(nkey)
            clean_notes[sid] = cleaned

    return {
        "team_verdict": verdict,
        "head_to_head_outlook": outlook,
        "next_gw_plan": plan_txt,
        "lesson_learned": lesson,
        "chips_note": chips_note,
        "checklist": checklist,
        "events": events,
        "fixtures_plan": fixtures_plan,
        "player_notes": clean_notes,
    }
