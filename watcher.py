"""
Job Watcher
-----------
Checks Indeed, LinkedIn and Google Jobs for newly posted Data Analyst /
Business Analyst roles in the USA, filters for 0-3 years of experience and
visa sponsorship, and sends a push notification to your phone via ntfy.

Runs every 15 minutes on GitHub Actions (see .github/workflows/watch.yml).

Local usage:
    python watcher.py                 # normal run
    python watcher.py --dry-run       # print matches, send nothing, save nothing
    python watcher.py --test-notify   # send one test push to your phone
"""

import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

import ai_screen

# =============================================================================
# SETTINGS (edit these)
# =============================================================================

# =============================================================================
# YOUR 5 RESUMES
# Each alert says which resume to use. Folder names match
# ~/Desktop/Resume_1/<name>/Manoj_Resume.pdf
#   search:  terms searched on the job sites for this resume
#   titles:  job titles this resume is built for (regex, case-insensitive)
#   skills:  skills on this resume; matched against the job description
#   title_weight: how much a title match counts versus each matched skill.
#            Specific titles (GIS, Data Quality) count a lot; generic ones
#            (Data Analyst, Business Analyst) less, so the description decides.
# Order matters only to break ties (more specific resumes first).
# =============================================================================

RESUMES = {
    "Geospatial Analyst": {
        "title_weight": 10,
        "search": ["GIS analyst", "geospatial analyst"],
        "titles": [
            r"\bgis\b.*\banalyst\b", r"\bgeospatial\b.*\banalyst\b",
            r"\bremote sensing\b.*\banalyst\b", r"\bspatial data analyst\b",
            r"\bgis specialist\b", r"\bgeospatial specialist\b",
        ],
        "skills": [
            "GIS", "ArcGIS", "QGIS", "PostGIS", "GeoPandas", "Rasterio", "Shapely",
            "GeoJSON", "GeoTIFF", "spatial", "geospatial", "remote sensing",
            "satellite", "imagery", "SAR", "Sentinel", "Landsat", "NDVI",
            "change detection", "DEM", "raster", "Python", "SQL", "PostgreSQL",
        ],
    },
    "Data Quality : Governance": {
        "title_weight": 10,
        "search": ["data quality analyst", "data governance analyst"],
        "titles": [
            r"\bdata quality\b", r"\bdata governance\b", r"\bdata steward",
            r"\bdata integrity analyst\b", r"\bdata management analyst\b",
        ],
        "skills": [
            "data quality", "data governance", "data profiling", "data validation",
            "data lineage", "metadata", "reconciliation", "data integrity",
            "duplicate", "completeness", "ETL", "SQL", "Python", "Pandas",
            "Power BI", "Excel", "Snowflake", "Databricks", "data stewardship",
            "data standards", "audit",
        ],
    },
    "Business Intelligence Analyst": {
        "title_weight": 6,
        "search": ["business intelligence analyst"],
        "titles": [
            r"\bbusiness intelligence\b", r"\bbi analyst\b", r"\bpower bi\b",
            r"\breporting analyst\b", r"\binsights analyst\b",
            r"\bbi developer\b", r"\bdashboard\b",
        ],
        "skills": [
            "Power BI", "DAX", "Power Query", "Tableau", "Tableau Prep", "dashboard",
            "KPI", "data model", "star schema", "data warehouse", "ETL", "SQL",
            "Excel", "Snowflake", "Fabric", "Redshift", "BigQuery", "reporting",
            "visualization", "SQL Server",
        ],
    },
    "Business Analyst": {
        "title_weight": 3,
        "search": ["business analyst"],
        "titles": [
            r"\bbusiness analyst\b", r"\bbusiness operations analyst\b",
            r"\bsales operations analyst\b", r"\bstrategy analyst\b",
        ],
        "skills": [
            "requirements", "stakeholder", "business rules", "process improvement",
            "process documentation", "vendor", "risk assessment", "PowerPoint",
            "Excel", "SQL", "Power BI", "Tableau", "Confluence", "SharePoint",
            "Salesforce", "KPI", "decision support", "business analysis",
            "cross-functional", "recommendations",
        ],
    },
    "Data Analyst": {
        "title_weight": 3,
        "search": ["data analyst"],
        "titles": [
            r"\bdata analyst\b", r"\banalytics analyst\b",
            r"\bdata\s*(and|&)\s*analytics analyst\b", r"\bproduct analyst\b",
            r"\boperations analyst\b",
        ],
        "skills": [
            "SQL", "Python", "Pandas", "NumPy", "Excel", "Power BI", "Tableau",
            "ETL", "data quality", "data validation", "statistical",
            "hypothesis", "dashboard", "Snowflake", "BigQuery", "Databricks",
            "Redshift", "PostgreSQL", "AWS", "Git", "cohort", "segmentation",
        ],
    },
}

# Jobs whose description mentions fewer of the best resume's skills than this
# are skipped. Only applied when the description is long enough to judge.
MIN_SKILL_MATCHES = 2

# Searched terms = all resume search terms, without duplicates.
SEARCH_TERMS = list(dict.fromkeys(t for r in RESUMES.values() for t in r["search"]))

LOCATION = "United States"

# Sites to check. Each site runs separately; if one fails or is blocked,
# the error is logged and the others still run.
# Note: zip_recruiter and glassdoor round "hours old" up to 1 day, so a job
# first seen there may be up to ~24 hours old.
SITES = ["indeed", "linkedin", "google", "zip_recruiter", "glassdoor"]

# Look-back window. GitHub often runs the schedule hours late, so each search
# looks back to the last time THAT site+term was searched successfully (saved
# in state.json), plus 1 hour of overlap. Never less than HOURS_OLD_MIN, never
# more than HOURS_OLD_MAX. Already-alerted jobs are skipped.
HOURS_OLD_MIN = 2
HOURS_OLD_MAX = 48
HOURS_OLD_FIRST_TIME = 24   # window for a search never run before

# How many results to pull per search: RESULTS_PER_SEARCH for a short window,
# growing with the window up to the caps (LinkedIn lower: it rate-limits).
RESULTS_PER_SEARCH = 50
RESULTS_MAX = 200
RESULTS_MAX_LINKEDIN = 100

# LinkedIn rate-limits (HTTP 429) when searched back to back. Wait this many
# seconds between LinkedIn searches, and on a 429 wait LINKEDIN_RETRY_WAIT
# seconds and retry that search once.
LINKEDIN_PAUSE_SECONDS = 20
LINKEDIN_RETRY_WAIT = 60

# Each LinkedIn search also opens ~50 job pages for descriptions, so all
# terms every run triggers rate limits. LinkedIn searches only this many terms
# per run: the ones searched least recently (see state.json), so every term
# takes its turn and its next search looks back far enough to cover the gap.
LINKEDIN_TERMS_PER_RUN = 4


def linkedin_terms_this_run(state=None):
    """The LINKEDIN_TERMS_PER_RUN terms searched longest ago on LinkedIn.
    Never-searched terms come first; ties keep SEARCH_TERMS order."""
    last = (state or {}).get("last_searched", {})
    terms = list(SEARCH_TERMS)
    n = min(LINKEDIN_TERMS_PER_RUN, len(terms))
    ranked = sorted(terms, key=lambda t: last.get(f"linkedin|{t}", ""))
    return ranked[:n]


def window_for(site: str, term: str, state: dict, now: datetime):
    """(hours_old, results_wanted) for one search."""
    stamp = (state or {}).get("last_searched", {}).get(f"{site}|{term}")
    if stamp:
        try:
            gap = (now - datetime.fromisoformat(stamp)).total_seconds() / 3600
            hours = int(gap) + 2   # round up + 1 hour overlap
        except ValueError:
            hours = HOURS_OLD_FIRST_TIME
    else:
        hours = HOURS_OLD_FIRST_TIME
    hours = max(HOURS_OLD_MIN, min(HOURS_OLD_MAX, hours))
    cap = RESULTS_MAX_LINKEDIN if site == "linkedin" else RESULTS_MAX
    results = min(cap, RESULTS_PER_SEARCH * max(1, -(-hours // 4)))
    return hours, results

# Fetch full LinkedIn descriptions (needed for sponsorship/experience checks).
# Slower and more likely to be rate limited. Set False if LinkedIn keeps failing.
FETCH_LINKEDIN_DESCRIPTION = True

# Title must match at least one resume's title patterns (see RESUMES).
TITLE_INCLUDE = [p for r in RESUMES.values() for p in r["titles"]]

# Title must NOT match any of these. "Senior" is allowed on purpose; the
# experience check below decides if a Senior role is within reach.
TITLE_EXCLUDE = [
    r"\bprincipal\b",
    r"\bstaff\b",
    r"\blead\b",
    r"\bmanager\b",
    r"\bdirector\b",
    r"\bhead of\b",
    r"\bvice president\b",
    r"\bvp\b",
    r"\bchief\b",
    r"\barchitect\b",
    r"\bintern(ship)?\b",
    r"\bIII\b",
    r"\bIV\b",
    r"\bclearance\b",
    r"\bTS/SCI\b",
]

# Company names matching these are dropped. Empty by default: companies with
# "Federal" or "Defense" in the name (e.g. Navy Federal Credit Union) can
# still sponsor. Roles that need citizenship or clearance are already dropped
# by NO_SPONSORSHIP_PATTERNS and TITLE_EXCLUDE. Add regexes here to skip
# specific companies, e.g. r"\bacme federal\b".
COMPANY_EXCLUDE = []

# Skip jobs whose lowest stated experience requirement is above this.
MAX_YEARS_EXPERIENCE = 3

# Description phrases that mean "no sponsorship" or "not for you". Job is dropped.
NO_SPONSORSHIP_PATTERNS = [
    r"no (visa )?sponsorship",
    r"not (be )?(able|eligible|in a position) to (provide |offer )?sponsor",
    r"(will|can|does|do) not (provide |offer )?(visa )?sponsor",
    r"unable to (provide |offer )?(visa )?sponsor",
    r"sponsorship (is )?not (available|provided|offered)",
    r"without (the need for )?(current or future |now or in the future )?(visa |employer )?sponsorship",
    r"not (currently )?(offering|providing) (visa )?sponsorship",
    r"must be (a )?u\.?s\.? citizen",
    r"u\.?s\.? citizenship (is )?required",
    r"only u\.?s\.? citizens",
    r"green card holders? only",
    r"(active|current|secret|top secret|ts/sci|public trust) (security )?clearance",
    r"security clearance (is )?required",
    r"ability to obtain (a )?(security )?clearance",
]

# Description phrases that mean sponsorship is offered. Job is tagged HIGH.
SPONSORSHIP_POSITIVE_PATTERNS = [
    r"visa sponsorship (is )?available",
    r"sponsorship (is )?available",
    r"(will|can|able to) sponsor",
    r"h-?1b (visa )?(sponsorship|transfer)",
    r"open to sponsor",
    r"\bstem opt\b",
    r"\bf-?1 (opt|visa)\b",
    r"\bopt (candidates|students|eligible)\b",
]

# If True, also alert on jobs from companies NOT in sponsors.txt when the
# posting says nothing about sponsorship (tagged "Unknown"). More alerts,
# more noise. Recommended: False after you build the full sponsors.txt.
ALERT_UNKNOWN_SPONSOR = False

# Push notification limits per run (avoids a flood on busy runs).
MAX_ALERTS_PER_RUN = 10

# AI screening (ai_screen.py) reads each matching job's description and marks
# it APPLY / MAYBE / SKIP. Needs the OPENAI_API_KEY secret; without it every
# match is alerted unscreened, as before. Capped per run to bound cost; jobs
# over the cap are alerted unscreened.
MAX_AI_SCREENS_PER_RUN = 40

# Use AI on the automatic 15-minute alerts? Off to save OpenAI credit: the
# automatic runs use keyword filters only, and AI is used only when you start
# a Shortlist run by hand (mode "shortlist").
AI_IN_ALERTS = False

# Shortlist mode: how many matching jobs the AI may read in one run (cost cap,
# roughly a few cents per 100 jobs) and how many to list in the phone push.
MAX_AI_SCREENS_SHORTLIST = 120
SHORTLIST_PUSH_LINES = 15

# Forget alerted jobs after this many days (keeps seen.json small).
SEEN_RETENTION_DAYS = 21

# =============================================================================
# FILES
# =============================================================================

ROOT = Path(__file__).resolve().parent
SEEN_FILE = ROOT / "seen.json"
STATE_FILE = ROOT / "state.json"
# Roles already shown in a Shortlist, so the next Shortlist lists only new
# ones and does not pay the AI to read them again.
SHORTLISTED_FILE = ROOT / "shortlisted.json"
SHORTLISTED_RETENTION_DAYS = 14
SPONSORS_FILE = ROOT / "sponsors.txt"

NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()

# =============================================================================
# HELPERS
# =============================================================================

COMPANY_SUFFIXES = {
    "inc", "incorporated", "llc", "llp", "lp", "ltd", "limited", "corp",
    "corporation", "co", "company", "plc", "group", "holdings", "holding",
    "na", "usa", "us", "the", "pc", "pllc", "sa", "ag", "gmbh",
}


def normalize_company(name: str) -> str:
    """'Capital One, N.A.' -> 'capital one'; 'Amazon.com Services LLC' -> 'amazon com services'."""
    if not name:
        return ""
    text = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode()
    text = text.lower().replace("&", " and ")
    text = re.sub(r"(?<=\b[a-z])\.(?=[a-z]\b)", "", text)  # 'n.a.' -> 'na', 'u.s.' -> 'us'
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    words = text.split()
    # Strip legal suffixes only from the END ('U.S. Bank' keeps 'us'),
    # and a leading 'the'.
    while words and (words[-1] in COMPANY_SUFFIXES or words[-1] == "and"):
        words.pop()
    if words and words[0] == "the":
        words.pop(0)
    return " ".join(words)


def load_sponsors(path: Path = SPONSORS_FILE) -> set:
    sponsors = set()
    if not path.exists():
        return sponsors
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        norm = normalize_company(line)
        if norm:
            sponsors.add(norm)
    return sponsors


def is_known_sponsor(company: str, sponsors: set) -> bool:
    """Exact match, or sponsor name matches the start of the company name on
    a word boundary ('amazon' matches 'amazon web services', not 'amazonia')."""
    norm = normalize_company(company)
    if not norm:
        return False
    if norm in sponsors:
        return True
    words = norm.split()
    for i in range(len(words) - 1, 0, -1):
        if " ".join(words[:i]) in sponsors:
            return True
    return False


def any_match(patterns, text: str) -> bool:
    return any(re.search(p, text, flags=re.IGNORECASE) for p in patterns)


YEARS_RE = re.compile(
    r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|—|to)\s*(\d{1,2})\s*\+?\s*)?years?",
    re.IGNORECASE,
)


def min_years_required(description: str):
    """Lowest 'X years' mentioned near the word 'experience'. None if not stated."""
    if not description:
        return None
    found = []
    for m in YEARS_RE.finditer(description):
        window = description[max(0, m.start() - 80): m.end() + 80].lower()
        if "experience" not in window and "exp." not in window:
            continue
        low = int(m.group(1))
        if 0 <= low <= 20:
            found.append(low)
    return min(found) if found else None


def title_ok(title: str) -> bool:
    if not title:
        return False
    return any_match(TITLE_INCLUDE, title) and not any_match(TITLE_EXCLUDE, title)


def sponsorship_tag(company: str, description: str, sponsors: set):
    """Returns 'HIGH', 'KNOWN', 'UNKNOWN', or None (drop: says no sponsorship)."""
    text = description or ""
    if any_match(NO_SPONSORSHIP_PATTERNS, text):
        return None
    if any_match(SPONSORSHIP_POSITIVE_PATTERNS, text):
        return "HIGH"
    if is_known_sponsor(company, sponsors):
        return "KNOWN"
    return "UNKNOWN"


def job_key(company: str, title: str, location: str) -> str:
    """Same job on Indeed and LinkedIn should only alert once."""
    city = (location or "").split(",")[0].strip().lower()
    raw = f"{normalize_company(company)}|{(title or '').strip().lower()}|{city}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def clean(value) -> str:
    """Pandas NaN / None -> ''."""
    if value is None:
        return ""
    try:
        if value != value:  # NaN
            return ""
    except Exception:
        pass
    return str(value).strip()


def header_safe(text: str) -> str:
    """HTTP headers must be ASCII."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()[:250]


# =============================================================================
# STATE
# =============================================================================

def load_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        print("WARNING: state.json unreadable, starting fresh")
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")


def load_shortlisted() -> dict:
    """{role_key: {"at": iso time, "verdict": ...}} within the retention window."""
    if not SHORTLISTED_FILE.exists():
        return {}
    try:
        data = json.loads(SHORTLISTED_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        print("WARNING: shortlisted.json unreadable, starting fresh")
        return {}
    cutoff = datetime.now(timezone.utc) - timedelta(days=SHORTLISTED_RETENTION_DAYS)
    kept = {}
    for key, entry in data.items():
        try:
            if datetime.fromisoformat(entry["at"]) >= cutoff:
                kept[key] = entry
        except (KeyError, TypeError, ValueError):
            continue
    return kept


def save_shortlisted(data: dict) -> None:
    SHORTLISTED_FILE.write_text(json.dumps(data, indent=0, sort_keys=True), encoding="utf-8")


def load_seen() -> dict:
    if not SEEN_FILE.exists():
        return {}
    try:
        return json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        print("WARNING: seen.json unreadable, starting fresh")
        return {}


def save_seen(seen: dict) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=SEEN_RETENTION_DAYS)
    kept = {}
    for key, stamp in seen.items():
        try:
            if datetime.fromisoformat(stamp) >= cutoff:
                kept[key] = stamp
        except ValueError:
            continue
    SEEN_FILE.write_text(json.dumps(kept, indent=0, sort_keys=True), encoding="utf-8")


# =============================================================================
# SCRAPING
# =============================================================================

def scrape_all(state=None, now=None, fixed_hours=None):
    """Returns list of job dicts. Each site runs separately so one failure
    does not stop the others. With fixed_hours (Shortlist mode) every term is
    searched on every site over that window, and state.json is not changed."""
    from jobspy import scrape_jobs  # imported here so tests run without it

    import time

    def run(kwargs):
        df = scrape_jobs(**kwargs)
        return df, (df.attrs.get("errors") or {})

    jobs = []
    linkedin_calls = 0
    state = state if state is not None else {}
    now = now or datetime.now(timezone.utc)
    last = state.setdefault("last_searched", {})
    if fixed_hours:
        last = {}                     # do not touch saved search times
        li_terms = set(SEARCH_TERMS)  # one-off run: search everything
    else:
        li_terms = set(linkedin_terms_this_run(state))
    print(f"  LinkedIn terms this run: {sorted(li_terms)}")
    for term in SEARCH_TERMS:
        for site in SITES:
            if site == "linkedin" and term not in li_terms:
                continue
            if fixed_hours:
                hours = fixed_hours
                results = RESULTS_MAX_LINKEDIN if site == "linkedin" else RESULTS_MAX
            else:
                hours, results = window_for(site, term, state, now)
            kwargs = dict(
                site_name=[site],
                search_term=term,
                location=LOCATION,
                results_wanted=results,
                hours_old=hours,
                country_indeed="USA",
                verbose=0,
            )
            if site == "google":
                kwargs["google_search_term"] = f"{term} jobs near United States since yesterday"
            if site == "linkedin" and FETCH_LINKEDIN_DESCRIPTION:
                kwargs["fetch_description"] = True
            if site == "linkedin":
                if linkedin_calls:
                    time.sleep(LINKEDIN_PAUSE_SECONDS)
                linkedin_calls += 1
            try:
                df, errors = run(kwargs)
                if site == "linkedin" and "429" in str(errors):
                    print(f"  [linkedin] '{term}': rate limited ({len(df)} results), "
                          f"retrying in {LINKEDIN_RETRY_WAIT}s")
                    time.sleep(LINKEDIN_RETRY_WAIT)
                    df2, errors2 = run(kwargs)
                    if len(df2) >= len(df):
                        df, errors = df2, errors2
            except Exception as exc:  # noqa: BLE001
                print(f"  [{site}] '{term}': FAILED ({type(exc).__name__}: {exc})")
                continue
            if errors:
                print(f"  [{site}] '{term}': error {errors}")
            print(f"  [{site}] '{term}': {len(df)} results (last {hours}h)")
            if not errors:
                last[f"{site}|{term}"] = now.isoformat(timespec="seconds")
            for row in df.to_dict(orient="records"):
                jobs.append({
                    "site": clean(row.get("site")) or site,
                    "title": clean(row.get("title")),
                    "company": clean(row.get("company")),
                    "location": clean(row.get("location")),
                    "url": clean(row.get("job_url_direct")) or clean(row.get("job_url")),
                    "board_url": clean(row.get("job_url")),
                    "description": clean(row.get("description")),
                    "date_posted": clean(row.get("date_posted")),
                    "is_remote": bool(row.get("is_remote")) if clean(row.get("is_remote")) else False,
                })
    return jobs


# =============================================================================
# RESUME PICKING
# =============================================================================

def _skill_pattern(skill: str) -> str:
    return r"(?<![a-z0-9])" + re.escape(skill.lower()) + r"(?![a-z0-9])"


_SKILL_RE = {
    name: [(sk, re.compile(_skill_pattern(sk), re.IGNORECASE)) for sk in r["skills"]]
    for name, r in RESUMES.items()
}


def matched_skills(resume: str, description: str) -> list:
    text = description or ""
    return [sk for sk, rx in _SKILL_RE[resume] if rx.search(text)]


def pick_resume(title: str, description: str):
    """Best resume for a job. Score = title_weight if the title matches that
    resume, plus 1 per resume skill found in the description. Ties go to the
    resume listed first in RESUMES. Returns (name, matched_skills, title_matched)."""
    best = None
    for name, r in RESUMES.items():
        title_hit = any_match(r["titles"], title or "")
        skills = matched_skills(name, description)
        score = (r.get("title_weight", 5) if title_hit else 0) + len(skills)
        if best is None or score > best[0]:
            best = (score, name, skills, title_hit)
    _, name, skills, title_hit = best
    return name, skills, title_hit


# =============================================================================
# FILTERING
# =============================================================================

def evaluate(job: dict, sponsors: set):
    """Returns (keep: bool, reason: str, tag: str|None, years: int|None).
    Also stores the chosen resume in job["resume"] and job["skills"]."""
    if not title_ok(job["title"]):
        return False, "title", None, None
    if not job["company"]:
        return False, "no company", None, None
    if any_match(COMPANY_EXCLUDE, job["company"]):
        return False, "company excluded", None, None
    years = min_years_required(job["description"])
    if years is not None and years > MAX_YEARS_EXPERIENCE:
        return False, f"{years}+ yrs", None, years
    tag = sponsorship_tag(job["company"], job["description"], sponsors)
    if tag is None:
        return False, "no sponsorship / clearance", None, years
    if tag == "UNKNOWN" and not ALERT_UNKNOWN_SPONSOR:
        return False, "sponsor unknown", tag, years
    resume, skills, _ = pick_resume(job["title"], job["description"])
    job["resume"], job["skills"] = resume, skills
    if len(job["description"]) >= 300 and len(skills) < MIN_SKILL_MATCHES:
        return False, "low skill match", tag, years
    return True, "match", tag, years


# =============================================================================
# NOTIFY
# =============================================================================

TAG_LABEL = {
    "HIGH": "Posting mentions sponsorship",
    "KNOWN": "Known H-1B sponsor",
    "UNKNOWN": "Sponsorship unknown",
}


def send_push(title: str, message: str, click_url: str = "", priority: str = "default",
              tags: str = "briefcase") -> bool:
    if not NTFY_TOPIC:
        print("  (NTFY_TOPIC not set, skipping push)")
        return False
    headers = {"Title": header_safe(title), "Priority": priority, "Tags": tags}
    if click_url:
        headers["Click"] = header_safe(click_url)
    try:
        resp = requests.post(f"{NTFY_SERVER}/{NTFY_TOPIC}",
                             data=message.encode("utf-8"), headers=headers, timeout=20)
        if resp.status_code >= 300:
            print(f"  push failed: HTTP {resp.status_code} {resp.text[:200]}")
            return False
        return True
    except requests.RequestException as exc:
        print(f"  push failed: {exc}")
        return False


AI_PRIORITY = {"APPLY": "high", "MAYBE": "default"}


def notify_job(job: dict, tag: str, years) -> bool:
    ai = job.get("ai")
    if ai and ai.get("min_years") is not None:
        years = ai["min_years"]
    exp = f"{years}+ yrs exp" if years is not None else "exp not stated"
    remote = " | Remote" if job.get("is_remote") else ""
    skills = job.get("skills") or []
    skill_line = (f"Skills matched ({len(skills)}): {', '.join(skills[:6])}"
                  if skills else "Skills: description not available")
    lines = []
    if ai:
        lines.append(f"AI: {ai['verdict']} - {ai['reason']}")
    lines += [
        f"Use: {job.get('resume', 'Data Analyst')} resume",
        job["company"],
        f"{job['location'] or 'Location not listed'}{remote}",
        f"{TAG_LABEL.get(tag, tag)} | {exp}",
    ]
    if ai:
        lines.append(f"Sponsorship in posting: {ai['sponsorship'] or 'not stated'}")
        if ai.get("quote"):
            lines.append(f'"{ai["quote"]}"')
    lines += [skill_line, f"via {job['site']}"]
    if ai:
        priority = AI_PRIORITY.get(ai["verdict"], "default")
    else:
        priority = "high" if tag == "HIGH" else "default"
    title = f"[{ai['verdict']}] {job['title']}" if ai else job["title"]
    return send_push(title, "\n".join(lines), job["url"], priority=priority)


def run_ai_screening(matches, limit=None):
    """Adds job["ai"] to each match (when screening works). Returns
    (to_alert, skipped) lists of (key, job, tag, years)."""
    limit = MAX_AI_SCREENS_PER_RUN if limit is None else limit
    if not ai_screen.enabled():
        print("AI screening: off (no OPENAI_API_KEY)")
        return matches, []
    print(f"AI screening with {ai_screen.model_name()} "
          f"(up to {limit} jobs this run)")
    to_alert, skipped = [], []
    for i, m in enumerate(matches):
        _, job, _, _ = m
        result = ai_screen.screen_job(job) if i < limit else None
        if result:
            job["ai"] = result
            if result["resume"]:
                job["resume"] = result["resume"]
            print(f"    AI {result['verdict']}: {job['title']} | {job['company']} | "
                  f"{result['sponsorship']} | {result['reason']}")
        (skipped if result and result["verdict"] == "SKIP" else to_alert).append(m)
    # APPLY first, then MAYBE, then unscreened
    rank = {"APPLY": 0, "MAYBE": 1}
    to_alert.sort(key=lambda m: rank.get((m[1].get("ai") or {}).get("verdict"), 2))
    return to_alert, skipped


# =============================================================================
# SHORTLIST (run by hand when you want to apply)
# =============================================================================

def run_url() -> str:
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repo, run_id = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_RUN_ID")
    return f"{server}/{repo}/actions/runs/{run_id}" if repo and run_id else ""


def md_cell(text) -> str:
    return str(text or "").replace("|", "/").replace("\n", " ").strip()


def locations_text(job: dict, show: int = 3) -> str:
    locs = job.get("locations") or ([job["location"]] if job.get("location") else [])
    if not locs:
        return "Not listed"
    extra = len(locs) - show
    return "; ".join(locs[:show]) + (f" (+{extra} more)" if extra > 0 else "")


def shortlist_report(groups: dict, days: int, scanned: int, screened: int,
                     repeats: int = 0) -> str:
    lines = [f"# Job shortlist: last {days} day{'s' if days > 1 else ''}", "",
             f"Scanned {scanned} postings. {screened} unique roles passed the keyword "
             f"filters and were read by the AI. Within each group, roles that offer "
             f"sponsorship come first.", ""]
    if repeats:
        lines += [f"{repeats} roles already shown in an earlier shortlist "
                  f"(last {SHORTLISTED_RETENTION_DAYS} days) were left out.", ""]
    for verdict in ["APPLY", "MAYBE", "UNSCREENED", "SKIP"]:
        rows = groups.get(verdict) or []
        if not rows:
            continue
        lines += [f"## {verdict} ({len(rows)})", "",
                  "| # | Job | Company | Location | Resume | Sponsorship | Min yrs | Why |",
                  "|---|---|---|---|---|---|---|---|"]
        for n, job in enumerate(rows, 1):
            ai = job.get("ai") or {}
            yrs = ai.get("min_years")
            lines.append(
                f"| {n} | [{md_cell(job['title'])}]({job['url']}) | {md_cell(job['company'])} | "
                f"{md_cell(locations_text(job))} | {md_cell(job.get('resume'))} | "
                f"{md_cell(ai.get('sponsorship', 'not checked'))} | "
                f"{'' if yrs is None else yrs} | {md_cell(ai.get('reason', ''))} |")
            if ai.get("quote"):
                lines.append(f"| | | | | | | | _\"{md_cell(ai['quote'])}\"_ |")
        lines.append("")
    return "\n".join(lines)


def role_key(company: str, title: str) -> str:
    """Company + title, ignoring city, case and punctuation."""
    t = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
    return f"{normalize_company(company)}|{t}"


def sponsorship_offered(job: dict) -> bool:
    ai = job.get("ai") or {}
    return ai.get("sponsorship", "").lower() == "offered" or job.get("tag") == "HIGH"


def shortlist_rank(job: dict):
    """Within a verdict: sponsorship offered first, then not stated, then
    the rest; known sponsors before unknown; then lower minimum years."""
    ai = job.get("ai") or {}
    spons = ai.get("sponsorship", "").lower()
    if sponsorship_offered(job):
        s = 0
    elif spons in ("not stated", ""):
        s = 1
    else:
        s = 2
    tag_rank = {"HIGH": 0, "KNOWN": 1}.get(job.get("tag"), 2)
    yrs = ai.get("min_years")
    return (s, tag_rank, 99 if yrs is None else yrs)


def run_shortlist(days: int, dry: bool = False) -> int:
    """Search the last `days` days, keyword-filter, AI-screen, and send one
    ranked list. Roles shown in an earlier Shortlist (shortlisted.json) are
    left out; the automatic alerts' seen.json is not used or changed."""
    days = max(1, min(2, int(days)))
    hours = 24 * days
    sponsors = load_sponsors()
    print(f"Shortlist: last {days} day(s) | sponsors loaded: {len(sponsors)}")
    jobs = scrape_all({}, fixed_hours=hours)
    print(f"Scraped {len(jobs)} postings")

    # One entry per company + title: the same job posted in several cities is
    # read by the AI once (saves credit) and listed once with all its cities.
    by_role, reasons = {}, {}
    for job in jobs:
        keep, reason, tag, years = evaluate(job, sponsors)
        reasons[reason] = reasons.get(reason, 0) + 1
        if not keep:
            continue
        rkey = role_key(job["company"], job["title"])
        if rkey not in by_role:
            job["locations"] = [job["location"]] if job["location"] else []
            by_role[rkey] = (rkey, job, tag, years)
            continue
        _, kept, ktag, kyears = by_role[rkey]
        if job["location"] and job["location"] not in kept["locations"]:
            kept["locations"].append(job["location"])
        if len(job["description"]) > len(kept["description"]):
            # keep the fuller description (better AI read) and its link
            for field in ("description", "url", "site", "skills", "resume"):
                if field in job:
                    kept[field] = job[field]
        if tag == "HIGH":
            by_role[rkey] = (rkey, kept, tag, kyears)
    shown = load_shortlisted()
    matches = [m for k, m in by_role.items() if k not in shown]
    repeats = len(by_role) - len(matches)
    print("Filter results: " + ", ".join(f"{k}={v}" for k, v in sorted(reasons.items())))
    print(f"Matches for AI: {len(matches)} new ({repeats} already shown in earlier shortlists)")

    to_alert, skipped = run_ai_screening(matches, limit=MAX_AI_SCREENS_SHORTLIST)
    groups = {"APPLY": [], "MAYBE": [], "UNSCREENED": [], "SKIP": []}
    for _, job, tag, _ in to_alert + skipped:
        job["tag"] = tag
        groups[(job.get("ai") or {}).get("verdict", "UNSCREENED")].append(job)
    for verdict in groups:
        groups[verdict].sort(key=shortlist_rank)

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for _, job, _, _ in to_alert + skipped:
        verdict = (job.get("ai") or {}).get("verdict")
        if verdict:   # unscreened (over the AI cap) roles get checked next time
            shown[role_key(job["company"], job["title"])] = {"at": now_iso, "verdict": verdict}

    report = shortlist_report(groups, days, len(jobs), len(matches), repeats)
    print(report)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(report + "\n")

    counts = {k: len(v) for k, v in groups.items()}
    offered = sum(1 for j in groups["APPLY"] if sponsorship_offered(j))
    title = (f"Shortlist ({days}d): {counts['APPLY']} new APPLY "
             f"({offered} offer sponsorship), {counts['MAYBE']} MAYBE")
    body = [f"APPLY{' [sponsors]' if sponsorship_offered(j) else ''}: "
            f"{j['title']} | {j['company']} | {j.get('resume')}"
            for j in groups["APPLY"][:SHORTLIST_PUSH_LINES]]
    room = SHORTLIST_PUSH_LINES - len(body)
    body += [f"MAYBE: {j['title']} | {j['company']}" for j in groups["MAYBE"][:max(0, room)]]
    if counts["UNSCREENED"]:
        body.append(f"{counts['UNSCREENED']} not checked by AI (see full list)")
    if not matches:
        body = [f"No new roles since your last shortlist ({repeats} already shown)."]
    else:
        body.append("Tap for the full list with links.")
    if dry:
        print("Dry run: shortlist push not sent, nothing saved.")
    else:
        save_shortlisted(shown)
        send_push(title, "\n".join(body), run_url(), priority="high", tags="memo")
    return 0


# =============================================================================
# MAIN
# =============================================================================

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="print matches only")
    parser.add_argument("--test-notify", action="store_true", help="send one test push")
    parser.add_argument("--shortlist", type=int, metavar="DAYS",
                        help="AI-checked list of matches from the last 1 or 2 days")
    args = parser.parse_args()

    if args.shortlist:
        return run_shortlist(args.shortlist, dry=args.dry_run)

    if args.test_notify:
        ok = send_push("Job Watcher test", "If you see this, alerts are working.",
                       priority="high", tags="white_check_mark")
        print("Test push sent." if ok else "Test push FAILED.")
        return 0 if ok else 1

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    sponsors = load_sponsors()
    seen = load_seen()
    first_run = len(seen) == 0
    print(f"Run at {now} | sponsors loaded: {len(sponsors)} | seen: {len(seen)}")

    state = load_state()
    jobs = scrape_all(state)
    print(f"Scraped {len(jobs)} postings")

    reasons = {}
    matches = []
    keys_this_run = set()
    for job in jobs:
        key = job_key(job["company"], job["title"], job["location"])
        if key in seen or key in keys_this_run:
            continue
        keep, reason, tag, years = evaluate(job, sponsors)
        reasons[reason] = reasons.get(reason, 0) + 1
        if keep:
            keys_this_run.add(key)
            matches.append((key, job, tag, years))

    print("Filter results: " + ", ".join(f"{k}={v}" for k, v in sorted(reasons.items())))
    print(f"New matches: {len(matches)}")
    # HIGH first, then KNOWN, then UNKNOWN
    order = {"HIGH": 0, "KNOWN": 1, "UNKNOWN": 2}
    matches.sort(key=lambda m: order.get(m[2], 9))
    for _, job, tag, years in matches:
        print(f"  [{tag}] {job['title']} | {job['company']} | {job['location']} | "
              f"yrs={years} | resume={job.get('resume')} | "
              f"skills={len(job.get('skills') or [])} | {job['url']}")

    if args.dry_run:
        if matches and AI_IN_ALERTS and ai_screen.enabled():
            to_alert, skipped = run_ai_screening(matches)
            print(f"AI result: {len(to_alert)} to alert, {len(skipped)} skipped")
        print("Dry run: nothing sent, nothing saved.")
        return 0

    if first_run:
        # Do not flood the phone on the very first run: mark current jobs as
        # seen and send one "started" message.
        for key, *_ in matches:
            seen[key] = now
        send_push("Job Watcher is running",
                  f"Watching {', '.join(SEARCH_TERMS)} on {', '.join(SITES)}. "
                  f"{len(matches)} current matches saved; you will be alerted on new ones.",
                  tags="rocket")
        save_seen(seen)
        save_state(state)
        return 0

    if AI_IN_ALERTS:
        matches, skipped = run_ai_screening(matches)
    else:
        skipped = []

    sent = 0
    for key, job, tag, years in matches:
        if sent >= MAX_ALERTS_PER_RUN:
            break
        if notify_job(job, tag, years):
            sent += 1
        seen[key] = now  # mark seen even if push failed, to avoid repeats

    extra = len(matches) - sent
    if extra > 0:
        for key, *_ in matches[sent:]:
            seen[key] = now
        lines = [f"- {j['title']} | {j['company']} | {j.get('resume')}"
                 for _, j, _, _ in matches[sent:sent + 15]]
        send_push(f"+{extra} more new analyst jobs", "\n".join(lines), tags="clipboard")

    if skipped:
        for key, *_ in skipped:
            seen[key] = now
        lines = [f"- {j['title']} | {j['company']}: {j['ai']['reason']}"
                 for _, j, _, _ in skipped[:20]]
        if len(skipped) > 20:
            lines.append(f"... and {len(skipped) - 20} more")
        send_push(f"AI skipped {len(skipped)} jobs", "\n".join(lines),
                  priority="low", tags="wastebasket")

    save_seen(seen)
    save_state(state)
    print(f"Sent {sent} alerts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
