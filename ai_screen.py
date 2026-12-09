"""
AI screening for Job Watcher.

After the keyword filters in watcher.py pass a job, this module asks an
OpenAI model to read the full job description and judge it the way a careful
person would: sponsorship wording, minimum years, clearance, seniority, and
whether the work is really analysis. It returns a verdict:

    APPLY  - good fit, alert with high priority
    MAYBE  - unclear (for example sponsorship not stated), normal alert
    SKIP   - not a fit, listed in one quiet summary push instead of an alert

Needs the OPENAI_API_KEY environment variable (a GitHub secret). Without it,
screening is skipped and the watcher behaves exactly as before.
Optional OPENAI_MODEL overrides the model (GitHub variable).
"""

import json
import os

import requests

OPENAI_URL = "https://api.openai.com/v1/chat/completions"

# Small, cheap models, tried in order until one works (OpenAI retires model
# names over time). Set the OPENAI_MODEL GitHub variable to force one.
FALLBACK_MODELS = ["gpt-6-luna", "gpt-5-nano", "gpt-4o-mini"]

# Filled in at run time: the first model that worked, and whether it accepts
# JSON mode. Avoids retrying failed models for every job in a run.
_working = {"model": None, "json_mode": True}

# Long descriptions are cut to keep cost low; requirements are almost always
# inside the first part of a posting.
MAX_DESCRIPTION_CHARS = 8000

RESUME_NAMES = [
    "Data Analyst",
    "Business Analyst",
    "Business Intelligence Analyst",
    "Data Quality : Governance",
    "Geospatial Analyst",
]

SYSTEM_PROMPT = """You screen job postings for one candidate. Be strict and factual. Base every judgment only on the posting text.

Candidate:
- International candidate who NEEDS H-1B visa sponsorship.
- Data Analyst with 2+ years of experience (since July 2024) and an MS in Computer Science.
- Target roles: Data Analyst, Business Analyst, Business Intelligence Analyst, Data Quality / Data Governance Analyst, Geospatial / GIS Analyst.
- Skills: SQL, Python, Pandas, Power BI, DAX, Tableau, Excel, ETL, data quality, data governance, data validation, GeoPandas, ArcGIS, QGIS, Snowflake, Redshift.
- Resumes available: "Data Analyst", "Business Analyst", "Business Intelligence Analyst", "Data Quality : Governance", "Geospatial Analyst".

Rules:
1. Sponsorship. SKIP if the posting says there is no visa sponsorship, US citizens only, green card holders only, candidates must be authorized to work without sponsorship now or in the future, or it requires any security clearance, public trust, or the ability to obtain one. If the posting says nothing about sponsorship, set sponsorship to "not stated" (this alone is not a reason to SKIP).
2. Experience. Use the MINIMUM required years. 0 to 3 years is fine. SKIP if the minimum required is 4 or more years. "Senior" titles are fine when they ask for about 2 to 3 years.
3. SKIP Principal, Staff, Lead, Manager, Director, and internship roles.
4. SKIP if the core work is clearly data engineering, data science or machine learning, or software development rather than analysis.
5. Verdict: APPLY when no rule is broken and sponsorship is offered or not stated and the role fits his skills. MAYBE when the description is missing or too short to judge, or the fit is uncertain. SKIP when any rule above is broken.

Answer with JSON only, using exactly these keys:
{"verdict": "APPLY" | "MAYBE" | "SKIP",
 "sponsorship": "offered" | "not offered" | "not stated" | "clearance required",
 "min_years": number or null,
 "resume": one of the five resume names above,
 "reason": "one short line",
 "quote": "the exact sentence from the posting about sponsorship, citizenship or clearance, or empty string"}"""


def enabled() -> bool:
    return bool(os.environ.get("OPENAI_API_KEY", "").strip())


def candidate_models() -> list:
    forced = os.environ.get("OPENAI_MODEL", "").strip()
    if forced:
        return [forced]
    if _working["model"]:
        return [_working["model"]]
    return list(FALLBACK_MODELS)


def model_name() -> str:
    return _working["model"] or ", ".join(candidate_models())


def build_user_message(job: dict) -> str:
    desc = (job.get("description") or "").strip()
    if not desc:
        desc = "(No description was available for this posting.)"
    return (
        f"Title: {job.get('title', '')}\n"
        f"Company: {job.get('company', '')}\n"
        f"Location: {job.get('location', '')}\n\n"
        f"Job description:\n{desc[:MAX_DESCRIPTION_CHARS]}"
    )


def parse_result(text: str):
    """Validate the model's JSON. Returns a clean dict, or None if unusable."""
    if isinstance(text, str):
        text = text.strip()
        if text.startswith("```"):            # model wrapped JSON in a code fence
            text = text.strip("`")
            text = text[text.find("{"):] if "{" in text else text
        if "{" in text and "}" in text:
            text = text[text.find("{"): text.rfind("}") + 1]
    try:
        data = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    verdict = str(data.get("verdict", "")).strip().upper()
    if verdict not in {"APPLY", "MAYBE", "SKIP"}:
        return None
    resume = str(data.get("resume", "")).strip()
    if resume not in RESUME_NAMES:
        resume = ""
    min_years = data.get("min_years")
    if not isinstance(min_years, (int, float)) or isinstance(min_years, bool):
        min_years = None
    return {
        "verdict": verdict,
        "sponsorship": str(data.get("sponsorship", "")).strip()[:40],
        "min_years": int(min_years) if min_years is not None else None,
        "resume": resume,
        "reason": str(data.get("reason", "")).strip()[:200],
        "quote": str(data.get("quote", "")).strip()[:300],
    }


def screen_job(job: dict, session=None, timeout: int = 60):
    """Returns the parsed verdict dict, or None if screening is off or failed
    (the caller then treats the job as unscreened and alerts as before)."""
    if not enabled():
        return None
    http = session or requests
    headers = {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY'].strip()}",
               "Content-Type": "application/json"}
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_user_message(job)},
    ]
    for model in candidate_models():
        for json_mode in ([True, False] if _working["json_mode"] else [False]):
            payload = {"model": model, "messages": messages}
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            try:
                resp = http.post(OPENAI_URL, json=payload, headers=headers, timeout=timeout)
            except requests.RequestException as exc:
                print(f"    AI screen failed: {exc}")
                return None
            if resp.status_code == 200:
                break
            body = (resp.text or "")[:300]
            # Show the reason (bad key, no billing, model name) but never the key.
            print(f"    AI screen: {model} returned HTTP {resp.status_code} {body}")
            if resp.status_code in (401, 403, 429):
                return None          # key, billing or rate problem: no point retrying
            if json_mode and "response_format" in body:
                continue             # model rejects JSON mode: retry without it
            break                    # other error: try the next model
        else:
            continue
        if resp.status_code != 200:
            continue
        try:
            content = resp.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            print("    AI screen failed: unexpected response shape")
            return None
        _working["model"], _working["json_mode"] = model, json_mode
        result = parse_result(content)
        if result is None:
            print(f"    AI screen failed: could not read verdict from {content[:200]!r}")
        return result
    print("    AI screen failed: no model worked; set the OPENAI_MODEL variable")
    return None
