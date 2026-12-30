import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Tuple

try:
    from fact_checker import verify_ai_output
except Exception:
    verify_ai_output = None

REPORT_FILE = "latest_report.json"
MEMORY_FILE = "learning_memory.json"
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
PREFERRED_MODEL = os.environ.get("GEMINI_MODEL", "").strip()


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


def fetch_json_post(url: str, body: Dict[str, Any], timeout: int = 35) -> Dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def is_text_model(name: str) -> bool:
    low = name.lower()
    blocked = ("tts", "audio", "imagen", "veo", "embedding", "aqa", "live")
    return not any(b in low for b in blocked)


def list_available_models() -> List[str]:
    found: List[str] = []
    for api_ver in ("v1beta", "v1"):
        url = f"https://generativelanguage.googleapis.com/{api_ver}/models?key={GEMINI_API_KEY}"
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for m in data.get("models") or []:
                methods = m.get("supportedGenerationMethods") or []
                if "generateContent" not in methods:
                    continue
                name = str(m.get("name") or "")
                if name.startswith("models/"):
                    name = name[len("models/") :]
                if name and is_text_model(name) and name not in found:
                    found.append(name)
        except Exception:
            continue
    return found


def build_compact_payload(report: Dict[str, Any], memory: Dict[str, Any]) -> Dict[str, Any]:
    players = []
    for p in report.get("squad", []):
        players.append({
            "id": p.get("id"),
            "name": p.get("name"),
            "team": p.get("team_short"),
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
            "next_3": p.get("next_3"),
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
        "team_summary": report.get("team_summary"),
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
                lines = cleaned.splitlines()[1:]
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                cleaned = "\n".join(lines).strip()
            return cleaned
    return "{}"


def build_local_fallback_sections(report: Dict[str, Any]) -> Dict[str, Any]:
    plan = report.get("action_plan") or {}
    squad = report.get("squad") or []
    gk_start = next((p["name"] for p in squad if p.get("element_type") == 1 and p.get("is_starter")), "-")
    gk_bench = next((p["name"] for p in squad if p.get("element_type") == 1 and not p.get("is_starter")), "-")
    starters = [p["name"] for p in squad if p.get("is_starter") and p.get("element_type") != 1]
    bench_order = [b.get("name") for b in (plan.get("bench_order") or []) if b.get("name")]

    tr = (plan.get("transfer_advice") or {}).get("primary")
    tr_txt = f"أخرج {tr['out_name']} ← أدخل {tr['in_name']}" if tr else "لا شيء الآن، احتفظ بالتبديل المجاني."

    events: List[str] = []
    for p in squad:
        if p.get("risk"):
            events.append(f"{p.get('name')}: {p['risk'].get('label')} — {p['risk'].get('detail')}")
    if not events:
        events.append("لا توجد إصابات أو إيقافات مؤكدة في تشكيلتك الحالية حسب آخر قراءة.")

    chips_warn = (plan.get("chips_guard") or {}).get("warning")
    chips_note = chips_warn or "راجع الخواص المتبقية قبل إغلاق نصف الموسم."

    return {
        "checklist": [
            f"بيع وشراء: {tr_txt}",
            f"الحارس: {gk_start} أساسي و{gk_bench} احتياط.",
            f"الأساسي: {', '.join(starters[:10])}.",
            f"ترتيب الدكة: {' ثم '.join(bench_order[:4])}.",
        ],
        "events": events[:5],
        "fixtures_plan": [
            f"الجولة {report.get('next_gw')}: ثبّت الكابتن الآمن وراقب الجاهزية قبل الموعد النهائي.",
            "الجولة 20 وما بعدها: راجع متوسط الصعوبة (FDR) قبل أي خصم نقاط (-4).",
        ],
        "chips_note": chips_note,
    }


def sanitize_string_list(val: Any, fallback: List[str], limit: int = 6) -> List[str]:
    if not isinstance(val, list):
        return fallback
    out = [str(x).strip() for x in val if isinstance(x, (str, int, float)) and str(x).strip()]
    return out[:limit] if out else fallback


def call_gemini_free(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], str, List[str]]:
    prompt = (
        "أنت محلل فانتازي الدوري الإنجليزي الممتاز (FPL) صارم ومختصر. "
        "التزم حرفياً بأسماء ومعرفات اللاعبين الموجودين في البيانات فقط، ولا تخترع لاعبين أو أندية أو إنذارات غير موجودة في JSON. "
        "إذا كانت mins_3 فارغة أو ناقصة فاذكر ذلك بوضوح ولا تدّعِ دقائق غير مؤكدة. "
        "كل ملاحظة لاعب يجب أن تكون حقيقة رقمية/تكتيكية واحدة مختصرة (دكة/أساسي، جدول next_3، ep_3gw، أو فارق ضد المنافس). "
        "أعد JSON فقط بالشكل التالي:\n"
        "{\n"
        '  "team_verdict": "حكم مباشر مبني على الفارق والبنك والخواص",\n'
        '  "next_gw_plan": "أمر تبديل/شارة/دكة مبني على action_plan",\n'
        '  "lesson_learned": "درس عملي واحد قصير",\n'
        '  "chips_note": "تنبيه الخواص المتبقية ونصف الموسم",\n'
        '  "checklist": ["بيع وشراء: ...", "الحارس: ...", "الأساسي: ...", "الدكة: ..."],\n'
        '  "events": ["حدث حقيقي من البيانات فقط"],\n'
        '  "fixtures_plan": ["خطة الجولة القادمة", "خطة ما بعدها"],\n'
        '  "player_notes": { "PLAYER_ID": "ملاحظة مختصرة ودقيقة" }\n'
        "}\n"
        f"البيانات:\n{json.dumps(payload, ensure_ascii=False)}"
    )

    priority_models = [
        m for m in [PREFERRED_MODEL, "gemini-flash-latest", "gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.0-flash-lite"] if m
    ]
    candidates: List[str] = list(dict.fromkeys(priority_models))

    body_json = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    body_plain = {"contents": [{"parts": [{"text": prompt}]}]}

    tried: List[str] = []
    last_error: Exception = RuntimeError("No Gemini model available")

    for model_name in candidates:
        tried.append(model_name)
        for api_ver in ("v1beta", "v1"):
            url = (
                f"https://generativelanguage.googleapis.com/{api_ver}/models/"
                f"{model_name}:generateContent?key={GEMINI_API_KEY}"
            )
            for attempt in range(2):
                for body in (body_json, body_plain):
                    try:
                        raw = fetch_json_post(url, body, timeout=35)
                        parsed = json.loads(extract_json_text(raw))
                        if isinstance(parsed, dict):
                            return parsed, f"{api_ver}/{model_name}", tried
                    except urllib.error.HTTPError as exc:
                        last_error = RuntimeError(f"{api_ver}/{model_name}: HTTP {exc.code}")
                        if exc.code == 400 and body is body_json:
                            continue
                        if exc.code in (429, 503) and attempt == 0:
                            time.sleep(2.5)
                            break
                        break
                    except Exception as exc:
                        last_error = RuntimeError(f"{api_ver}/{model_name}: {exc}")
                        break
                else:
                    continue
                break

    discovered = [m for m in list_available_models() if is_text_model(m)]
    for model_name in discovered[:4]:
        if model_name in candidates:
            continue
        tried.append(model_name)
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={GEMINI_API_KEY}"
        )
        try:
            raw = fetch_json_post(url, body_plain, timeout=35)
            parsed = json.loads(extract_json_text(raw))
            if isinstance(parsed, dict):
                return parsed, f"v1beta/{model_name}", tried
        except Exception as exc:
            last_error = RuntimeError(f"v1beta/{model_name}: {exc}")

    raise RuntimeError(f"{last_error} | models={','.join(tried)}")


def main() -> None:
    report = load_json(REPORT_FILE, None)
    if not report:
        return

    memory = load_json(MEMORY_FILE, {})
    local_sections = build_local_fallback_sections(report)
    valid_ids = {str(p.get("id")) for p in (report.get("squad") or []) if p.get("id") is not None}
    tried_models: List[str] = []

    if not GEMINI_API_KEY:
        report["ai_engine"] = {
            "status": "skipped_no_key",
            "team_verdict": report.get("decision", {}).get("headline", ""),
            "next_gw_plan": (report.get("action_plan") or {}).get("order_line", ""),
            "lesson_learned": "أضف GEMINI_API_KEY في GitHub Secrets لتفعيل التحليل الذكي المجاني.",
            "player_notes": {},
            **local_sections,
        }
        save_json(REPORT_FILE, report)
        return

    try:
        payload = build_compact_payload(report, memory)
        ai_out, used_model, tried_models = call_gemini_free(payload)

        if callable(verify_ai_output):
            verified = verify_ai_output(report, ai_out, local_sections)
        else:
            notes = ai_out.get("player_notes") or {}
            verified = {
                "team_verdict": str(ai_out.get("team_verdict") or report.get("decision", {}).get("headline", "")).strip(),
                "next_gw_plan": str(ai_out.get("next_gw_plan") or (report.get("action_plan") or {}).get("order_line", "")).strip(),
                "lesson_learned": str(ai_out.get("lesson_learned") or "").strip(),
                "chips_note": str(ai_out.get("chips_note") or local_sections["chips_note"]).strip(),
                "checklist": sanitize_string_list(ai_out.get("checklist"), local_sections["checklist"], 5),
                "events": sanitize_string_list(ai_out.get("events"), local_sections["events"], 5),
                "fixtures_plan": sanitize_string_list(ai_out.get("fixtures_plan"), local_sections["fixtures_plan"], 4),
                "player_notes": {
                    str(k): str(v).strip()
                    for k, v in notes.items()
                    if str(k) in valid_ids and str(v).strip()
                },
            }

        report["ai_engine"] = {
            "status": "ok",
            "verified": bool(callable(verify_ai_output)),
            "model": used_model,
            "tried_models": tried_models,
            **verified,
        }
        save_json(REPORT_FILE, report)
    except Exception as exc:
        report["ai_engine"] = {
            "status": "fallback",
            "verified": False,
            "error": str(exc)[:240],
            "tried_models": tried_models,
            "team_verdict": report.get("decision", {}).get("headline", ""),
            "next_gw_plan": (report.get("action_plan") or {}).get("order_line", ""),
            "lesson_learned": "ضغط مؤقت على المحرك المجاني (503/429)؛ تم الإبقاء على التحليل المحلي.",
            "player_notes": {},
            **local_sections,
        }
        save_json(REPORT_FILE, report)


if __name__ == "__main__":
    main()
