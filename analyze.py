import json
import os
import urllib.error
import urllib.request
from typing import Any, Dict, List, Tuple

REPORT_FILE = "latest_report.json"
MEMORY_FILE = "learning_memory.json"
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

CANDIDATE_MODELS: List[str] = [
    os.environ.get("GEMINI_MODEL", "").strip(),
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-1.5-flash",
    "gemini-1.5-flash-8b",
]


def load_json(path: str, default: Any) -> Any:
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


def get_models_to_try() -> List[str]:
    seen = set()
    ordered: List[str] = []
    for m in CANDIDATE_MODELS:
        if m and m not in seen:
            seen.add(m)
            ordered.append(m)
    return ordered


def build_compact_payload(report: Dict[str, Any], memory: Dict[str, Any]) -> Dict[str, Any]:
    players = []
    for p in report.get("squad", []):
        players.append({
            "id": p.get("id"),
            "name": p.get("name"),
            "pos": p.get("element_type"),
            "starter": p.get("is_starter"),
            "cap": p.get("is_captain"),
            "vc": p.get("is_vice_captain"),
            "diff": p.get("is_differential"),
            "price": p.get("price"),
            "form": p.get("form"),
            "ep_3gw": p.get("ep_3gw"),
            "avg_fdr": p.get("avg_fdr"),
            "mins_3": p.get("minutes_last_3"),
            "risk": p.get("risk"),
        })

    return {
        "gw": report.get("current_gw"),
        "next_gw": report.get("next_gw"),
        "user_pts": (report.get("user") or {}).get("points"),
        "rival_pts": (report.get("rival") or {}).get("points"),
        "avg_pts": report.get("average_points"),
        "bank": (report.get("user") or {}).get("bank"),
        "comparison": report.get("comparison"),
        "action_plan": report.get("action_plan"),
        "credibility": report.get("credibility"),
        "memory_lessons": {
            "evaluated_gws": memory.get("evaluated_gws", 0),
            "transfer_regret_sum": memory.get("transfer_regret_sum", 0.0),
        },
        "players": players,
    }


def extract_json_text(raw: Dict[str, Any]) -> str:
    candidates = raw.get("candidates") or []
    if not candidates:
        return "{}"
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    for part in parts:
        txt = part.get("text")
        if txt:
            cleaned = txt.strip()
            if cleaned.startswith("```"):
                lines = cleaned.splitlines()
                lines = lines[1:]
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                cleaned = "\n".join(lines).strip()
            return cleaned
    return "{}"


def call_gemini_free(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    prompt = (
        "أنت محلل فانتازي الدوري الإنجليزي الممتاز (FPL) خبير. "
        "أعطني تحليلاً واقعياً ومختلفاً لكل لاعب بناءً على مركزه، دقائق آخر 3 جولات، الفورم، الفارق ضد المنافس، والجدول. "
        "لا تكرر نفس الجملة للاعبين. أعد JSON فقط بالشكل التالي:\n"
        "{\n"
        '  "team_verdict": "حكم شامل ومباشر للفريق والجولة",\n'
        '  "next_gw_plan": "أمر تبديل/شارة/دكة واضح ومبرر",\n'
        '  "lesson_learned": "درس واحد مستخرج من الذاكرة",\n'
        '  "player_notes": { "PLAYER_ID": "ملاحظة خاصة باللاعب" }\n'
        "}\n"
        f"البيانات:\n{json.dumps(payload, ensure_ascii=False)}"
    )

    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    encoded = json.dumps(body).encode("utf-8")

    last_error: Exception = RuntimeError("No Gemini model attempted")
    for model_name in get_models_to_try():
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={GEMINI_API_KEY}"
        )
        req = urllib.request.Request(
            url,
            data=encoded,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            parsed = json.loads(extract_json_text(raw))
            if isinstance(parsed, dict):
                return parsed, model_name
        except urllib.error.HTTPError as exc:
            last_error = RuntimeError(f"{model_name}: HTTP {exc.code}")
            if exc.code in (400, 404):
                continue
            continue
        except Exception as exc:
            last_error = RuntimeError(f"{model_name}: {exc}")
            continue

    raise last_error


def main() -> None:
    report = load_json(REPORT_FILE, None)
    if not report:
        return

    memory = load_json(MEMORY_FILE, {})
    if not GEMINI_API_KEY:
        report["ai_engine"] = {
            "status": "skipped_no_key",
            "team_verdict": report.get("decision", {}).get("headline", ""),
            "next_gw_plan": (report.get("action_plan") or {}).get("order_line", ""),
            "lesson_learned": "أضف GEMINI_API_KEY في GitHub Secrets لتفعيل التحليل الذكي المجاني.",
            "player_notes": {},
        }
        save_json(REPORT_FILE, report)
        return

    try:
        payload = build_compact_payload(report, memory)
        ai_out, used_model = call_gemini_free(payload)
        notes = ai_out.get("player_notes") or {}
        clean_notes = {str(k): str(v) for k, v in notes.items()}

        report["ai_engine"] = {
            "status": "ok",
            "model": used_model,
            "team_verdict": str(ai_out.get("team_verdict") or ""),
            "next_gw_plan": str(ai_out.get("next_gw_plan") or ""),
            "lesson_learned": str(ai_out.get("lesson_learned") or ""),
            "player_notes": clean_notes,
        }
        save_json(REPORT_FILE, report)
    except Exception as exc:
        report["ai_engine"] = {
            "status": "fallback",
            "error": str(exc)[:220],
            "tried_models": get_models_to_try(),
            "team_verdict": report.get("decision", {}).get("headline", ""),
            "next_gw_plan": (report.get("action_plan") or {}).get("order_line", ""),
            "lesson_learned": "تعذر الاتصال بالمحرك المجاني حالياً؛ تم الإبقاء على التحليل المحلي.",
            "player_notes": {},
        }
        save_json(REPORT_FILE, report)


if __name__ == "__main__":
    main()
