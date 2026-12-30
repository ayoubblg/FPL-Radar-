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

    user_info = report.get("user") or {}
    rival_info = report.get("rival") or {}
    comp = report.get("comparison") or {}
    plan = report.get("action_plan") or {}

    return {
        "gw": report.get("current_gw"),
        "next_gw": report.get("next_gw"),
        "avg_pts": report.get("average_points"),
        "accounts": {
            "user": {
                "id": user_info.get("id"),
                "name": user_info.get("name"),
                "points": user_info.get("points"),
                "bank": user_info.get("bank"),
                "diffs": comp.get("user_diffs", []),
            },
            "rival": {
                "id": rival_info.get("id"),
                "name": rival_info.get("name"),
                "points": rival_info.get("points"),
                "diffs": comp.get("rival_diffs", []),
            },
            "gw_gap": comp.get("gw_gap", 0),
            "overall_gap": comp.get("overall_gap", 0),
        },
        "captain_matrix": plan.get("captain_matrix"),
        "transfer_advice": plan.get("transfer_advice"),
        "bench_order": plan.get("bench_order"),
        "chips_guard": plan.get("chips_guard"),
        "team_summary": report.get("team_summary"),
        "credibility": report.get("credibility"),
        "memory_lessons": {
            "evaluated_gws": memory.get("evaluated_gws", 0),
            "transfer_regret_sum": memory.get("transfer_regret_sum", 0.0),
        },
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
        "أنت محلل فانتازي الدوري الإنجليزي الممتاز (FPL) خبير ومباشر. "
        "قارن بين الحسابين (user و rival) وقدّم توقعاً واقعياً لكليهما في الجولة القادمة والـ 3 جولات التالية بناءً على الفارق، الفروق، الجدول (next_3)، الدقائق (mins_3)، والـ ep_3gw. "
        "لا تكرر نفس الجملة بين الحقول، ولا تخترع إصابات أو إيقافات غير موجودة في risk. "
        "أعد JSON صالحاً فقط بالشكل التالي:\n"
        "{\n"
        '  "team_verdict": "حكم مقارن مباشر بين حسابك والمنافس",\n'
        '  "head_to_head_outlook": "توقع الجولة القادمة لكلا الحسابين (من يملك أفضلية السقف ومن يملك أفضلية الأمان)",\n'
        '  "next_gw_plan": "أمر عملي للتبديل والشارة والدكة",\n'
        '  "lesson_learned": "درس عملي واحد مبني على الذاكرة والفارق",\n'
        '  "chips_note": "قراءة الخواص المتبقية وتوقيتها",\n'
        '  "checklist": ["نقطة تنفيذية 1", "نقطة تنفيذية 2", "نقطة تنفيذية 3"],\n'
        '  "events": ["حدث حقيقي أو تنبيه جاهزية/فروق واحد"],\n'
        '  "fixtures_plan": ["خطة الجولة القادمة", "خطة الجولات التالية"],\n'
        '  "player_notes": { "PLAYER_ID": "ملاحظة فنية قصيرة ومختلفة عن غيرها" }\n'
        "}\n"
        f"البيانات:\n{json.dumps(payload, ensure_ascii=False)}"
    )


def build_local_fallback_sections(report: Dict[str, Any]) -> Dict[str, Any]:
    plan = report.get("action_plan") or {}
    squad = report.get("squad") or []
    comp = report.get("comparison") or {}
    user_name = (report.get("user") or {}).get("name") or "فريقك"
    rival_name = (report.get("rival") or {}).get("name") or "المنافس"
    gw_gap = int(comp.get("gw_gap") or 0)
    overall_gap = int(comp.get("overall_gap") or 0)

    gk_start = next((p["name"] for p in squad if p.get("element_type") == 1 and p.get("is_starter")), "-")
    starters = [p["name"] for p in squad if p.get("is_starter") and p.get("element_type") != 1]
    bench_order = [b.get("name") for b in (plan.get("bench_order") or []) if b.get("name")]

    tr = (plan.get("transfer_advice") or {}).get("primary")
    tr_txt = f"أخرج {tr['out_name']} ← أدخل {tr['in_name']}" if tr else "الاحتفاظ بالتبديل المجاني وتقييم السوق."

    if overall_gap >= 0:
        outlook = f"{user_name} متقدم إجمالياً ({overall_gap:+d})؛ {rival_name} يحتاج فروقاً هجومية لتقليص الفارق في الجولة {report.get('next_gw')}."
    else:
        outlook = f"{rival_name} متقدم إجمالياً ({abs(overall_gap)} نقطة)؛ {user_name} بحاجة لشارة وفروق عالية السقف للحاق به."

    events: List[str] = []
    for p in squad:
        if p.get("risk"):
            events.append(f"{p.get('name')}: {p['risk'].get('label')} — {p['risk'].get('detail')}")
    user_diffs = comp.get("user_diffs") or []
    rival_diffs = comp.get("rival_diffs") or []
    if user_diffs or rival_diffs:
        events.append(f"أبرز الفروق: لك ({', '.join(user_diffs[:3]) or '-'}) مقابل المنافس ({', '.join(rival_diffs[:3]) or '-'}).")
    if not events:
        events.append(f"فارق الجولة الحالية {gw_gap:+d}؛ التركيز على ثبات التشكيلة والشارة.")

    chips_warn = (plan.get("chips_guard") or {}).get("warning")
    chips_note = chips_warn or "احتفظ بالخواص للجولات ذات الجداول المزدوجة أو الحسم."

    return {
        "head_to_head_outlook": outlook,
        "checklist": [
            f"السوق: {tr_txt}",
            f"الأساسي: {gk_start} + {', '.join(starters[:6])}",
            f"أولوية الدكة: {' ← '.join(bench_order[:3]) or '-'}",
        ],
        "events": events[:4],
        "fixtures_plan": [
            f"GW{report.get('next_gw')}: حسم الكابتن حسب موقف {user_name} أمام {rival_name} قبل الموعد النهائي.",
            "المدى المتوسط: مقارنة متوسط الصعوبة (FDR) والـ ep_3gw قبل أي خصم نقاط.",
        ],
        "chips_note": chips_note,
    }


def call_gemini_free(prompt: str) -> Tuple[Dict[str, Any], str, List[str]]:
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY missing")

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
                return parsed, f"gemini:v1beta/{model_name}", tried
        except Exception as exc:
            last_error = RuntimeError(f"v1beta/{model_name}: {exc}")

    raise RuntimeError(f"{last_error} | models={','.join(tried)}")


def call_openai_compatible(
    url: str,
    api_key: str,
    model: str,
    prompt: str,
    label: str,
    extra_headers: Dict[str, str] | None = None,
) -> Dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}"}
    if extra_headers:
        headers.update(extra_headers)
    body = {
        "model": model,
        "temperature": 0.35,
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
            ai_out = call_openai_compatible(
                "https://api.groq.com/openai/v1/chat/completions",
                GROQ_API_KEY,
                "llama-3.3-70b-versatile",
                prompt,
                "groq",
            )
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
    local_sections = build_local_fallback_sections(report)
    valid_ids = {str(p.get("id")) for p in (report.get("squad") or []) if p.get("id") is not None}
    tried_models: List[str] = []

    if not (GEMINI_API_KEY or GROQ_API_KEY or OPENROUTER_API_KEY):
        report["ai_engine"] = {
            "status": "skipped_no_key",
            "team_verdict": report.get("decision", {}).get("headline", ""),
            "next_gw_plan": (report.get("action_plan") or {}).get("order_line", ""),
            "lesson_learned": "أضف GEMINI_API_KEY (أو GROQ_API_KEY) في GitHub Secrets لتفعيل التحليل الذكي.",
            "player_notes": {},
            **local_sections,
        }
        save_json(REPORT_FILE, report)
        return

    try:
        payload = build_compact_payload(report, memory)
        ai_out, used_model, tried_models = call_agent_with_fallbacks(payload)

        if callable(verify_ai_output):
            verified = verify_ai_output(report, ai_out, local_sections)
        else:
            notes = ai_out.get("player_notes") or {}
            verified = {
                "team_verdict": str(ai_out.get("team_verdict") or report.get("decision", {}).get("headline", "")).strip(),
                "head_to_head_outlook": str(ai_out.get("head_to_head_outlook") or local_sections["head_to_head_outlook"]).strip(),
                "next_gw_plan": str(ai_out.get("next_gw_plan") or (report.get("action_plan") or {}).get("order_line", "")).strip(),
                "lesson_learned": str(ai_out.get("lesson_learned") or "").strip(),
                "chips_note": str(ai_out.get("chips_note") or local_sections["chips_note"]).strip(),
                "checklist": ai_out.get("checklist") or local_sections["checklist"],
                "events": ai_out.get("events") or local_sections["events"],
                "fixtures_plan": ai_out.get("fixtures_plan") or local_sections["fixtures_plan"],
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
            "lesson_learned": "ضغط مؤقت على المزودات المجانية (503/429)؛ تم الإبقاء على المقارنة المحلية.",
            "player_notes": {},
            **local_sections,
        }
        save_json(REPORT_FILE, report)


if __name__ == "__main__":
    main()
