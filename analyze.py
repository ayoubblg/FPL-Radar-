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
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()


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


def fetch_json_post(
    url: str,
    body: Dict[str, Any],
    timeout: int = 35,
    headers: Dict[str, str] | None = None,
) -> Dict[str, Any]:
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=req_headers,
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


def compact_bundle(bundle: Dict[str, Any]) -> Dict[str, Any]:
    players = [
        {
            "id": p.get("id"),
            "name": p.get("name"),
            "team": p.get("team_short"),
            "pos": p.get("element_type"),
            "starter": p.get("is_starter"),
            "cap": p.get("is_captain"),
            "vc": p.get("is_vice_captain"),
            "price": p.get("price"),
            "form": p.get("form"),
            "ep_3gw": p.get("ep_3gw"),
            "avg_fdr": p.get("avg_fdr"),
            "mins_3": p.get("minutes_last_3"),
            "risk": p.get("risk"),
            "next_3": p.get("next_3"),
        }
        for p in (bundle.get("squad") or [])
    ]
    return {
        "id": bundle.get("id"),
        "name": bundle.get("name"),
        "points": bundle.get("points"),
        "overall_points": bundle.get("overall_points"),
        "bank": bundle.get("bank"),
        "action_plan": bundle.get("action_plan"),
        "players": players,
    }


def strip_code_fences(txt: str) -> str:
    cleaned = txt.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned or "{}"


def extract_json_text(raw: Dict[str, Any]) -> str:
    candidates = raw.get("candidates") or []
    if not candidates:
        return "{}"
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    for part in parts:
        txt = part.get("text")
        if txt:
            return strip_code_fences(txt)
    return "{}"


def build_prompt(payload: Dict[str, Any]) -> str:
    return (
        "أنت محلل فانتازي الدوري الإنجليزي الممتاز (FPL). "
        "حلّل كل حساب بشكل مستقل تماماً عن الآخر (لا تقارن حساباً بالآخر ولا تذكر اسم الحساب الآخر في تحليله). "
        "التزم حرفياً بأسماء ومعرفات اللاعبين وبيانات risk وmins_3 وcaptain_matrix الخاصة بكل حساب. "
        "اجعل player_notes تغطي 5 إلى 6 لاعبين مؤثرين في كل تشكيلة (بما فيهم لاعب من الدكة عند الإمكان). "
        "أعد JSON صالحاً فقط بالشكل التالي:\n"
        "{\n"
        '  "user_analysis": {\n'
        '    "team_verdict": "حكم مستقل على تشكيلة الحساب الأول",\n'
        '    "next_gw_plan": "خطة متسقة مع safe captain والتبديل والدكة",\n'
        '    "lesson_learned": "درس عملي واحد",\n'
        '    "chips_note": "ملاحظة الخواص",\n'
        '    "checklist": ["...", "..."],\n'
        '    "events": ["..."],\n'
        '    "fixtures_plan": ["...", "..."],\n'
        '    "player_notes": { "ID": "ملاحظة دقيقة" }\n'
        "  },\n"
        '  "rival_analysis": {\n'
        '    "team_verdict": "حكم مستقل على تشكيلة الحساب الثاني",\n'
        '    "next_gw_plan": "خطة متسقة مع safe captain والتبديل والدكة",\n'
        '    "lesson_learned": "درس عملي واحد",\n'
        '    "chips_note": "ملاحظة الخواص",\n'
        '    "checklist": ["...", "..."],\n'
        '    "events": ["..."],\n'
        '    "fixtures_plan": ["...", "..."],\n'
        '    "player_notes": { "ID": "ملاحظة دقيقة" }\n'
        "  }\n"
        "}\n"
        f"البيانات:\n{json.dumps(payload, ensure_ascii=False)}"
    )


def build_single_fallback(bundle: Dict[str, Any], next_gw: Any) -> Dict[str, Any]:
    plan = bundle.get("action_plan") or {}
    squad = bundle.get("squad") or []
    gk = next((p["name"] for p in squad if p.get("element_type") == 1 and p.get("is_starter")), "-")
    starters = [p["name"] for p in squad if p.get("is_starter") and p.get("element_type") != 1]
    bench = [b.get("name") for b in (plan.get("bench_order") or []) if b.get("name")]
    tr = (plan.get("transfer_advice") or {}).get("primary")
    tr_txt = f"أخرج {tr['out_name']} ← أدخل {tr['in_name']}" if tr else "الاحتفاظ بالتبديل المجاني."
    safe_cap = ((plan.get("captain_matrix") or {}).get("safe") or {}).get("name") or "-"

    events = [f"{p['name']}: {p['risk']['label']} — {p['risk']['detail']}" for p in squad if p.get("risk")]
    if not events:
        events = ["لا توجد إصابات أو إيقافات معلنة في التشكيلة الحالية."]

    return {
        "team_verdict": f"{bundle.get('name')} يملك {bundle.get('summary', {}).get('ep_total_3gw', '-')} نقطة متوقعة لـ 3 جولات و{bundle.get('bank', 0)}m في البنك.",
        "next_gw_plan": f"{tr_txt} | الشارة الآمنة: {safe_cap} | الدكة: {' ← '.join(bench[:3]) or '-'}.",
        "lesson_learned": "إعطاء الأولوية للدقائق المؤكدة والجدول السهل قبل أي خصم نقاط.",
        "chips_note": (plan.get("chips_guard") or {}).get("warning") or "احتفظ بالخواص للجولات الحاسمة.",
        "checklist": [
            f"السوق: {tr_txt}",
            f"الأساسي: {gk} + {', '.join(starters[:5])}",
            f"ترتيب الدكة: {' ← '.join(bench[:3]) or '-'}",
        ],
        "events": events[:4],
        "fixtures_plan": [
            f"الجولة {next_gw}: تثبيت الكابتن ومراجعة جاهزية الأساسيين.",
            "الجولات التالية: متابعة متوسط الصعوبة (FDR) قبل أي تبديل.",
        ],
        "player_notes": {},
    }


def call_gemini_free(prompt: str) -> Tuple[Dict[str, Any], str, List[str]]:
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY missing")

    priority_models = [
        m for m in [PREFERRED_MODEL, "gemini-flash-latest", "gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.0-flash-lite"] if m
    ]
    candidates: List[str] = list(dict.fromkeys(priority_models))
    body_json = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json"}}
    body_plain = {"contents": [{"parts": [{"text": prompt}]}]}

    tried: List[str] = []
    last_error: Exception = RuntimeError("No Gemini model available")

    for model_name in candidates:
        tried.append(model_name)
        for api_ver in ("v1beta", "v1"):
            url = f"https://generativelanguage.googleapis.com/{api_ver}/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
            for attempt in range(2):
                for body in (body_json, body_plain):
                    try:
                        raw = fetch_json_post(url, body, timeout=35)
                        parsed = json.loads(extract_json_text(raw))
                        if isinstance(parsed, dict):
                            return parsed, f"gemini:{api_ver}/{model_name}", tried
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

    for model_name in [m for m in list_available_models() if is_text_model(m)][:4]:
        if model_name in candidates:
            continue
        tried.append(model_name)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        try:
            raw = fetch_json_post(url, body_plain, timeout=35)
            parsed = json.loads(extract_json_text(raw))
            if isinstance(parsed, dict):
                return parsed, f"gemini:v1beta/{model_name}", tried
        except Exception as exc:
            last_error = RuntimeError(f"v1beta/{model_name}: {exc}")

    raise RuntimeError(f"{last_error} | models={','.join(tried)}")


def call_openai_compatible(url: str, api_key: str, model: str, prompt: str, label: str, extra_headers: Dict[str, str] | None = None) -> Dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}"}
    if extra_headers:
        headers.update(extra_headers)
    body = {
        "model": model,
        "temperature": 0.3,
        "messages": [
            {"role": "system", "content": "أعد JSON صالحاً فقط بدون أي شرح إضافي."},
            {"role": "user", "content": prompt},
        ],
    }
    raw = fetch_json_post(url, body, timeout=35, headers=headers)
    content = (((raw.get("choices") or [{}])[0]).get("message") or {}).get("content") or "{}"
    parsed = json.loads(strip_code_fences(content))
    if not isinstance(parsed, dict):
        raise RuntimeError(f"{label}: invalid JSON object")
    return parsed


def call_agent_with_fallbacks(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], str, List[str]]:
    prompt = build_prompt(payload)
    tried_models: List[str] = []
    errors: List[str] = []

    if GEMINI_API_KEY:
        try:
            ai_out, used_model, tried = call_gemini_free(prompt)
            tried_models.extend(tried)
            return ai_out, used_model, tried_models
        except Exception as exc:
            errors.append(f"gemini({exc})")

    if GROQ_API_KEY:
        tried_models.append("groq:llama-3.3-70b-versatile")
        try:
            ai_out = call_openai_compatible("https://api.groq.com/openai/v1/chat/completions", GROQ_API_KEY, "llama-3.3-70b-versatile", prompt, "groq")
            return ai_out, "groq:llama-3.3-70b-versatile", tried_models
        except Exception as exc:
            errors.append(f"groq({exc})")

    if OPENROUTER_API_KEY:
        tried_models.append("openrouter:free")
        try:
            ai_out = call_openai_compatible(
                "https://openrouter.ai/api/v1/chat/completions",
                OPENROUTER_API_KEY,
                "openrouter/free",
                prompt,
                "openrouter",
                extra_headers={"HTTP-Referer": "https://ayoublbg.github.io", "X-Title": "Pitch IQ"},
            )
            return ai_out, "openrouter:free", tried_models
        except Exception as exc:
            errors.append(f"openrouter({exc})")

    raise RuntimeError(" | ".join(errors)[:240] or "No AI provider available")


def main() -> None:
    report = load_json(REPORT_FILE, None)
    if not report:
        return

    memory = load_json(MEMORY_FILE, {})
    accounts = report.get("accounts") or {}
    user_bundle = accounts.get("user") or {}
    rival_bundle = accounts.get("rival") or {}
    next_gw = report.get("next_gw")

    fallback_sections = {
        "user_analysis": build_single_fallback(user_bundle, next_gw),
        "rival_analysis": build_single_fallback(rival_bundle, next_gw),
    }

    payload = {
        "gw": report.get("current_gw"),
        "next_gw": next_gw,
        "avg_pts": report.get("average_points"),
        "user": compact_bundle(user_bundle),
        "rival": compact_bundle(rival_bundle),
        "memory_lessons": {
            "evaluated_gws": memory.get("evaluated_gws", 0),
            "transfer_regret_sum": memory.get("transfer_regret_sum", 0.0),
        },
    }

    tried_models: List[str] = []
    try:
        ai_out, used_model, tried_models = call_agent_with_fallbacks(payload)
        verified = verify_ai_output(report, ai_out, fallback_sections) if callable(verify_ai_output) else fallback_sections
        report["ai_engine"] = {
            "status": "ok",
            "verified": bool(callable(verify_ai_output)),
            "model": used_model,
            "tried_models": tried_models,
            **verified,
        }
    except Exception as exc:
        verified = verify_ai_output(report, {}, fallback_sections) if callable(verify_ai_output) else fallback_sections
        report["ai_engine"] = {
            "status": "fallback",
            "verified": False,
            "error": str(exc)[:240],
            "tried_models": tried_models,
            **verified,
        }

    save_json(REPORT_FILE, report)


if __name__ == "__main__":
    main()
