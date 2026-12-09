"""Offline tests. Run: python -m pytest -q  (or: python test_watcher.py)"""

import json

import watcher as w

w.load_sponsors_orig = w.load_sponsors

SPONSORS = {w.normalize_company(x) for x in ["Capital One", "Amazon", "Johnson & Johnson", "Citi"]}


def test_normalize_company():
    assert w.normalize_company("Capital One, N.A.") == "capital one"
    assert w.normalize_company("Amazon.com Services LLC") == "amazon com services"
    assert w.normalize_company("Johnson & Johnson") == "johnson and johnson"


def test_known_sponsor_prefix_match():
    assert w.is_known_sponsor("Amazon Web Services, Inc.", SPONSORS)
    assert w.is_known_sponsor("Amazon.com Services LLC", SPONSORS)
    assert w.is_known_sponsor("Capital One", SPONSORS)
    assert not w.is_known_sponsor("Amazonia Foods", SPONSORS)
    assert not w.is_known_sponsor("Citizens Bank", SPONSORS)  # 'citi' must not match 'citizens'


def test_titles():
    assert w.title_ok("Data Analyst")
    assert w.title_ok("Senior Data Analyst - US Card")
    assert w.title_ok("Business Intelligence Analyst II")
    assert not w.title_ok("Principal Data Analyst")
    assert not w.title_ok("Data Analyst III")
    assert not w.title_ok("Data Analytics Manager")
    assert not w.title_ok("Data Analyst Intern")
    assert not w.title_ok("Software Engineer")
    assert not w.title_ok("Lead Business Analyst")


def test_years():
    assert w.min_years_required("Requires 2+ years of experience in SQL.") == 2
    assert w.min_years_required("3-5 years of relevant experience") == 3
    assert w.min_years_required("Experience: 5 years minimum. Also 1 year of Tableau experience") == 1
    assert w.min_years_required("We have been in business for 30 years.") is None
    assert w.min_years_required("") is None


def test_sponsorship_tags():
    assert w.sponsorship_tag("Acme", "We are unable to sponsor visas.", SPONSORS) is None
    assert w.sponsorship_tag("Acme", "Must be authorized to work in the US without sponsorship.", SPONSORS) is None
    assert w.sponsorship_tag("Acme", "Applicants must be a U.S. citizen.", SPONSORS) is None
    assert w.sponsorship_tag("Acme", "Active Secret clearance required.", SPONSORS) is None
    assert w.sponsorship_tag("Capital One", "No sponsorship available for this role.", SPONSORS) is None
    assert w.sponsorship_tag("Acme", "Visa sponsorship is available.", SPONSORS) == "HIGH"
    assert w.sponsorship_tag("Acme", "STEM OPT candidates welcome.", SPONSORS) == "HIGH"
    assert w.sponsorship_tag("Capital One", "Great benefits.", SPONSORS) == "KNOWN"
    assert w.sponsorship_tag("Acme", "Great benefits.", SPONSORS) == "UNKNOWN"
    # words containing 'opt' must not count as sponsorship
    assert w.sponsorship_tag("Acme", "Optimize and adopt optional tools.", SPONSORS) == "UNKNOWN"


def test_job_key_dedupes_across_sites():
    a = w.job_key("Capital One, N.A.", "Data Analyst", "McLean, VA")
    b = w.job_key("Capital One", "data analyst ", "McLean, Virginia, US")
    assert a == b


def make_job(title, company, desc, location="McLean, VA", site="indeed"):
    return {"site": site, "title": title, "company": company, "location": location,
            "url": f"https://example.com/{abs(hash(title + company))}", "board_url": "",
            "description": desc, "date_posted": "2026-10-27", "is_remote": False}


def test_full_run(tmp_path, monkeypatch):
    """First run seeds silently; second run alerts only new matches."""
    monkeypatch.setattr(w, "SEEN_FILE", tmp_path / "seen.json")
    monkeypatch.setattr(w, "STATE_FILE", tmp_path / "state.json")
    sponsors_file = tmp_path / "sponsors.txt"
    sponsors_file.write_text("Capital One\nAmazon\n")
    monkeypatch.setattr(w, "load_sponsors", lambda: w.__dict__["load_sponsors_orig"](sponsors_file))
    pushes = []
    monkeypatch.setattr(w, "send_push", lambda title, msg, click_url="", priority="default", tags="": pushes.append((title, msg, click_url)) or True)

    batch1 = [make_job("Data Analyst", "Capital One", "2+ years experience")]
    monkeypatch.setattr(w, "scrape_all", lambda *a, **k: batch1)
    monkeypatch.setattr("sys.argv", ["watcher.py"])
    assert w.main() == 0
    assert len(pushes) == 1 and pushes[0][0] == "Job Watcher is running"
    assert len(json.loads((tmp_path / "seen.json").read_text())) == 1

    pushes.clear()
    batch2 = batch1 + [
        make_job("Senior Data Analyst", "Amazon Web Services, Inc.", "1+ years of experience", site="linkedin"),
        make_job("Business Analyst", "Acme Corp", "Visa sponsorship is available. 2 years experience"),
        make_job("Data Analyst", "Defense Co", "Active Secret clearance required"),
        make_job("Data Analyst", "Big Bank", "5+ years of experience required"),
        make_job("Principal Data Analyst", "Capital One", ""),
        make_job("Data Analyst", "Unknown LLC", "Nice team"),
    ]
    monkeypatch.setattr(w, "scrape_all", lambda *a, **k: batch2)
    assert w.main() == 0
    titles = sorted(p[0] for p in pushes)
    assert titles == ["Business Analyst", "Senior Data Analyst"], titles
    # HIGH (sponsorship in posting) is sent before KNOWN
    assert pushes[0][0] == "Business Analyst"

    pushes.clear()
    assert w.main() == 0
    assert pushes == []  # nothing new on third run




def test_federal_named_company_kept_but_clearance_dropped():
    job = make_job("Data Analyst", "Navy Federal Credit Union", "2 years experience")
    keep, _, tag, _ = w.evaluate(job, SPONSORS | {"navy federal credit union"})
    assert keep and tag == "KNOWN"
    job = make_job("Data Analyst", "Some Federal Co", "Active Secret clearance required")
    keep, reason, _, _ = w.evaluate(job, SPONSORS)
    assert not keep and reason == "no sponsorship / clearance"


def test_build_sponsors_long_and_wide(tmp_path, monkeypatch):
    import build_sponsors as b
    data = tmp_path / "uscis_data"
    data.mkdir()
    (data / "long.csv").write_text(
        "Fiscal Year ,Employer (Petitioner) Name,Measure Names,Measure Values\n"
        "2026,BETA DATA CORP,New Employment Approval,\"1,204\"\n"
        "2026,BETA DATA CORP,Continuation Approval,10\n"
        "2026,RENEW ONLY LLC,Continuation Approval,7\n"
        "2026,RENEW ONLY LLC,New Employment Approval,0\n")
    (data / "wide.csv").write_text(
        "Fiscal Year,Employer (Petitioner) Name,Initial Approval,Continuing Approval\n"
        "2024,ACME ANALYTICS INC,3,5\n")
    sponsors = tmp_path / "sponsors.txt"
    sponsors.write_text("# starter\nCapital One\n")
    monkeypatch.setattr(b, "DATA_DIR", data)
    monkeypatch.setattr(b, "SPONSORS_FILE", sponsors)
    monkeypatch.setattr("sys.argv", ["build_sponsors.py"])
    assert b.main() == 0
    names = [l for l in sponsors.read_text().splitlines() if l and not l.startswith("#")]
    assert names == ["acme analytics", "beta data", "capital one"], names


def test_titles_for_all_five_resumes():
    for t in ["GIS Analyst", "Geospatial Data Analyst", "Remote Sensing Analyst I",
              "Data Quality Analyst", "Data Governance Analyst", "Data Steward",
              "Power BI Analyst", "Reporting Analyst", "Business Operations Analyst"]:
        assert w.title_ok(t), t
    for t in ["GIS Manager", "Lead Data Quality Analyst", "Principal Geospatial Analyst"]:
        assert not w.title_ok(t), t


def test_pick_resume():
    long_gis = "Use ArcGIS, QGIS and Python with satellite imagery and raster data. " * 5
    assert w.pick_resume("GIS Analyst", long_gis)[0] == "Geospatial Analyst"
    assert w.pick_resume("Geospatial Data Analyst", long_gis)[0] == "Geospatial Analyst"
    assert w.pick_resume("Data Quality Analyst", "data profiling and data lineage")[0] == "Data Quality : Governance"
    assert w.pick_resume("BI Analyst", "Power BI and DAX dashboards")[0] == "Business Intelligence Analyst"
    assert w.pick_resume("Business Analyst", "gather requirements from stakeholder groups")[0] == "Business Analyst"
    assert w.pick_resume("Data Analyst", "SQL and Python")[0] == "Data Analyst"
    # Generic title: description decides
    name, skills, title_hit = w.pick_resume("Operations Analyst", "Build Power BI dashboards with DAX, Power Query and Tableau. KPI reporting.")
    assert name == "Business Intelligence Analyst" and not title_hit
    # Generic Business Analyst title with a business-analysis description stays BA
    assert w.pick_resume("Business Analyst", "Work with stakeholder teams on requirements, SQL and Excel")[0] == "Business Analyst"
    # 'SQL' must not match inside 'NoSQL'; 'Git' not inside 'digital'
    assert "SQL" not in w.matched_skills("Data Analyst", "NoSQL stores")
    assert "Git" not in w.matched_skills("Data Analyst", "digital products")


def test_low_skill_match_dropped():
    desc = ("We need someone for warehouse picking and forklift operations. " * 10) + "2 years experience"
    job = make_job("Operations Analyst", "Capital One", desc)
    keep, reason, _, _ = w.evaluate(job, SPONSORS)
    assert not keep and reason == "low skill match"
    desc2 = ("Analyze data with SQL, Python and Tableau. " * 10) + "2 years experience"
    job2 = make_job("Data Analyst", "Capital One", desc2)
    keep, _, _, _ = w.evaluate(job2, SPONSORS)
    assert keep and job2["resume"] == "Data Analyst" and len(job2["skills"]) >= 3


def test_alert_message_names_resume(monkeypatch):
    sent = []
    monkeypatch.setattr(w, "send_push", lambda title, msg, click_url="", priority="default", tags="": sent.append(msg) or True)
    job = make_job("GIS Analyst", "Capital One", "ArcGIS QGIS Python")
    job["resume"], job["skills"] = "Geospatial Analyst", ["ArcGIS", "QGIS", "Python"]
    w.notify_job(job, "KNOWN", 2)
    assert sent[0].startswith("Use: Geospatial Analyst resume")
    assert "Skills matched (3): ArcGIS, QGIS, Python" in sent[0]


def test_linkedin_429_retry(monkeypatch):
    import sys, types
    import pandas as pd
    calls = []

    def fake_scrape(**kw):
        calls.append(kw["site_name"][0])
        df = pd.DataFrame([{"site": kw["site_name"][0], "title": "Data Analyst", "company": "Acme",
                            "location": "VA", "job_url": "u", "description": "d"}])
        if kw["site_name"][0] == "linkedin" and calls.count("linkedin") == 1:
            df = df.iloc[0:0]
            df.attrs["errors"] = {"linkedin": "response status code 429 (blocked: use a proxy)"}
        return df

    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=fake_scrape))
    monkeypatch.setattr(w, "SEARCH_TERMS", ["data analyst", "business analyst"])
    monkeypatch.setattr(w, "SITES", ["indeed", "linkedin"])
    monkeypatch.setattr(w, "LINKEDIN_TERMS_PER_RUN", 4)
    sleeps = []
    import time
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    jobs = w.scrape_all()
    assert calls == ["indeed", "linkedin", "linkedin", "indeed", "linkedin"]
    assert sleeps == [w.LINKEDIN_RETRY_WAIT, w.LINKEDIN_PAUSE_SECONDS]
    assert len(jobs) == 4



def test_linkedin_rotation_takes_stalest_terms():
    from datetime import datetime, timezone, timedelta
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    state = {}
    covered = []
    for run in range(2):
        terms = w.linkedin_terms_this_run(state)
        assert len(terms) == min(w.LINKEDIN_TERMS_PER_RUN, len(w.SEARCH_TERMS))
        covered += terms
        t = (now + timedelta(minutes=15 * run)).isoformat()
        for term in terms:
            state.setdefault("last_searched", {})[f"linkedin|{term}"] = t
    assert set(covered) == set(w.SEARCH_TERMS)


def test_window_grows_with_gap():
    from datetime import datetime, timezone, timedelta
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    st = lambda h: {"last_searched": {"indeed|data analyst": (now - timedelta(hours=h)).isoformat(),
                                      "linkedin|data analyst": (now - timedelta(hours=h)).isoformat()}}
    assert w.window_for("indeed", "data analyst", st(0.25), now) == (2, 50)
    assert w.window_for("indeed", "data analyst", st(8), now) == (10, 150)
    assert w.window_for("linkedin", "data analyst", st(8), now) == (10, 100)
    assert w.window_for("indeed", "data analyst", st(100), now) == (48, 200)
    assert w.window_for("indeed", "new term", {}, now)[0] == w.HOURS_OLD_FIRST_TIME


def test_state_saved_only_for_clean_searches(monkeypatch):
    import sys, types
    import pandas as pd

    def fake_scrape(**kw):
        df = pd.DataFrame([{"site": kw["site_name"][0], "title": "Data Analyst", "company": "Acme",
                            "location": "VA", "job_url": "u", "description": "d"}])
        if kw["site_name"][0] == "glassdoor":
            df.attrs["errors"] = {"glassdoor": "403"}
        return df

    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=fake_scrape))
    monkeypatch.setattr(w, "SEARCH_TERMS", ["data analyst"])
    monkeypatch.setattr(w, "SITES", ["indeed", "glassdoor"])
    state = {}
    w.scrape_all(state)
    assert set(state["last_searched"]) == {"indeed|data analyst"}


def test_merge_state_keeps_both_runs():
    import merge_state as m
    base_seen = {"a": "2026-11-11T19:00:00+00:00", "b": "2026-11-11T19:10:00+00:00"}
    ours_seen = {"b": "2026-11-11T19:05:00+00:00", "c": "2026-11-11T19:40:00+00:00"}
    assert m.merge_seen(base_seen, ours_seen) == {
        "a": "2026-11-11T19:00:00+00:00", "b": "2026-11-11T19:10:00+00:00",
        "c": "2026-11-11T19:40:00+00:00"}
    base = {"last_searched": {"indeed|x": "2026-11-11T19:00:00+00:00"}}
    ours = {"last_searched": {"indeed|x": "2026-11-11T19:35:00+00:00",
                              "linkedin|y": "2026-11-11T19:20:00+00:00"}}
    assert m.merge_state(base, ours)["last_searched"] == ours["last_searched"]
    assert m.merge_state({}, {})["last_searched"] == {}


class _FakeResp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class _FakeSession:
    def __init__(self, verdicts):
        self.verdicts = verdicts
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(json)
        v = self.verdicts.pop(0)
        if isinstance(v, int):
            return _FakeResp(v, {"error": {"message": "bad"}})
        return _FakeResp(200, {"choices": [{"message": {"content": __import__("json").dumps(v)}}]})


def test_ai_parse_result():
    import ai_screen as a
    ok = a.parse_result('{"verdict":"apply","sponsorship":"not stated","min_years":2,'
                        '"resume":"Business Analyst","reason":"fits","quote":""}')
    assert ok["verdict"] == "APPLY" and ok["min_years"] == 2 and ok["resume"] == "Business Analyst"
    assert a.parse_result('{"verdict":"YES"}') is None
    assert a.parse_result("not json") is None
    bad_resume = a.parse_result('{"verdict":"SKIP","resume":"Chef","min_years":"5"}')
    assert bad_resume["resume"] == "" and bad_resume["min_years"] is None


def test_ai_screen_job(monkeypatch):
    import ai_screen as a
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert a.screen_job({"title": "x"}) is None          # off without key
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(a, "_working", {"model": None, "json_mode": True})
    sess = _FakeSession([{"verdict": "SKIP", "sponsorship": "not offered", "min_years": 2,
                          "resume": "Data Analyst", "reason": "no sponsorship",
                          "quote": "We do not sponsor visas."}, 401])
    r = a.screen_job({"title": "Data Analyst", "company": "Acme", "description": "x" * 20000}, session=sess)
    assert r["verdict"] == "SKIP" and r["quote"] == "We do not sponsor visas."
    sent = sess.calls[0]
    assert sent["response_format"] == {"type": "json_object"} and sent["model"] == a.FALLBACK_MODELS[0]
    assert len(sent["messages"][1]["content"]) < a.MAX_DESCRIPTION_CHARS + 500   # trimmed
    assert a.screen_job({"title": "y"}, session=sess) is None   # HTTP 401 -> unscreened


def test_ai_flow_alerts_and_skip_summary(tmp_path, monkeypatch):
    import ai_screen as a
    monkeypatch.setattr(w, "SEEN_FILE", tmp_path / "seen.json")
    monkeypatch.setattr(w, "STATE_FILE", tmp_path / "state.json")
    (tmp_path / "seen.json").write_text(json.dumps({"old": "2026-12-09T10:00:00+00:00"}))
    monkeypatch.setattr(w, "load_sponsors", lambda: {"capital one"})
    jobs = [make_job("Data Analyst", "Capital One", "2 years experience SQL Python Tableau", site="linkedin"),
            make_job("Business Analyst", "Capital One", "Visa sponsorship is available. 2 years"),
            make_job("BI Analyst", "Capital One", "Power BI DAX 2 years")]
    monkeypatch.setattr(w, "scrape_all", lambda *a_, **k: jobs)
    verdicts = {"Data Analyst": {"verdict": "MAYBE", "sponsorship": "not stated", "min_years": 2,
                                 "resume": "Data Analyst", "reason": "sponsorship unclear", "quote": ""},
                "Business Analyst": {"verdict": "APPLY", "sponsorship": "offered", "min_years": 2,
                                     "resume": "Business Analyst", "reason": "strong fit",
                                     "quote": "Visa sponsorship is available."},
                "BI Analyst": {"verdict": "SKIP", "sponsorship": "clearance required", "min_years": 2,
                               "resume": "Business Intelligence Analyst", "reason": "needs Secret clearance",
                               "quote": "Active Secret clearance required."}}
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(w, "AI_IN_ALERTS", True)
    monkeypatch.setattr(a, "screen_job", lambda job, **k: a.parse_result(json.dumps(verdicts[job["title"]])))
    pushes = []
    monkeypatch.setattr(w, "send_push", lambda title, msg, click_url="", priority="default", tags="":
                        pushes.append((title, msg, priority)) or True)
    monkeypatch.setattr("sys.argv", ["watcher.py"])
    assert w.main() == 0
    titles = [p[0] for p in pushes]
    assert titles == ["[APPLY] Business Analyst", "[MAYBE] Data Analyst", "AI skipped 1 jobs"], titles
    assert pushes[0][2] == "high" and pushes[1][2] == "default" and pushes[2][2] == "low"
    assert pushes[0][1].startswith("AI: APPLY - strong fit")
    assert '"Visa sponsorship is available."' in pushes[0][1]
    assert "needs Secret clearance" in pushes[2][1]
    seen = json.loads((tmp_path / "seen.json").read_text())
    assert len(seen) == 4   # old + 2 alerted + 1 skipped


def test_ai_off_behaves_as_before(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    m = [("k", make_job("Data Analyst", "Capital One", ""), "KNOWN", None)]
    to_alert, skipped = w.run_ai_screening(m)
    assert to_alert == m and skipped == []



class _ScriptedSession:
    """Answers by (model, json_mode) so fallback order can be tested."""
    def __init__(self, table):
        self.table, self.calls = table, []

    def post(self, url, json=None, headers=None, timeout=None):
        key = (json["model"], "response_format" in json)
        self.calls.append(key)
        status, body = self.table.get(key, (404, {"error": {"message": "model_not_found"}}))
        return _FakeResp(status, body)


def test_ai_model_and_json_mode_fallback(monkeypatch):
    import ai_screen as a
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.setattr(a, "_working", {"model": None, "json_mode": True})
    good = {"choices": [{"message": {"content": "```json\n{\"verdict\":\"APPLY\",\"reason\":\"ok\"}\n```"}}]}
    m1, m2 = a.FALLBACK_MODELS[0], a.FALLBACK_MODELS[1]
    sess = _ScriptedSession({
        (m2, True): (400, {"error": {"message": "Unsupported parameter: response_format"}}),
        (m2, False): (200, good),
    })
    r = a.screen_job({"title": "Data Analyst"}, session=sess)
    assert r["verdict"] == "APPLY"
    assert sess.calls == [(m1, True), (m2, True), (m2, False)]
    # Next job goes straight to the model that worked, without JSON mode
    sess.calls.clear()
    a.screen_job({"title": "Data Analyst"}, session=sess)
    assert sess.calls == [(m2, False)]
    # A forced model is used alone
    monkeypatch.setenv("OPENAI_MODEL", "my-model")
    monkeypatch.setattr(a, "_working", {"model": None, "json_mode": True})
    sess = _ScriptedSession({})
    assert a.screen_job({"title": "x"}, session=sess) is None
    assert sess.calls == [("my-model", True)]


def test_alerts_do_not_use_ai_by_default(tmp_path, monkeypatch):
    import ai_screen as a
    assert w.AI_IN_ALERTS is False
    monkeypatch.setattr(w, "SEEN_FILE", tmp_path / "seen.json")
    monkeypatch.setattr(w, "STATE_FILE", tmp_path / "state.json")
    (tmp_path / "seen.json").write_text(json.dumps({"old": "2026-12-09T10:00:00+00:00"}))
    monkeypatch.setattr(w, "load_sponsors", lambda: {"capital one"})
    monkeypatch.setattr(w, "scrape_all", lambda *a_, **k: [make_job("Data Analyst", "Capital One", "2 years")])
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    calls = []
    monkeypatch.setattr(a, "screen_job", lambda job, **k: calls.append(job) or None)
    pushes = []
    monkeypatch.setattr(w, "send_push", lambda title, msg, click_url="", priority="default", tags="":
                        pushes.append(title) or True)
    monkeypatch.setattr("sys.argv", ["watcher.py"])
    assert w.main() == 0
    assert calls == [] and pushes == ["Data Analyst"]


def test_shortlist_mode(tmp_path, monkeypatch):
    import ai_screen as a
    monkeypatch.setattr(w, "SHORTLISTED_FILE", tmp_path / "shortlisted.json")
    seen_before = (tmp_path / "seen.json")
    monkeypatch.setattr(w, "SEEN_FILE", seen_before)
    monkeypatch.setattr(w, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(w, "load_sponsors", lambda: {"capital one"})
    got = {}

    def fake_scrape(state=None, now=None, fixed_hours=None):
        got["hours"] = fixed_hours
        return [make_job("Data Analyst", "Capital One", "2 years SQL"),
                make_job("Data Analyst", "Capital One", "2 years SQL"),        # duplicate
                make_job("Business Analyst", "Capital One", "2 years"),
                make_job("BI Analyst", "Capital One", "Power BI"),
                make_job("Data Analyst", "Capital One", "5+ years of experience required", location="Austin, TX")]
    monkeypatch.setattr(w, "scrape_all", fake_scrape)
    verdicts = {"Data Analyst": "APPLY", "Business Analyst": "SKIP", "BI Analyst": "MAYBE"}
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    screened = []

    def fake_screen(job, **k):
        screened.append(job["title"])
        v = verdicts[job["title"]]
        return a.parse_result(json.dumps({"verdict": v, "sponsorship": "not stated", "min_years": 2,
                                          "resume": "Data Analyst", "reason": f"{v} reason",
                                          "quote": "We sponsor | H-1B" if v == "APPLY" else ""}))
    monkeypatch.setattr(a, "screen_job", fake_screen)
    pushes = []
    monkeypatch.setattr(w, "send_push", lambda title, msg, click_url="", priority="default", tags="":
                        pushes.append((title, msg, click_url, priority)) or True)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/job-watcher")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setattr("sys.argv", ["watcher.py", "--shortlist", "2"])
    assert w.main() == 0
    assert got["hours"] == 48
    assert sorted(screened) == ["BI Analyst", "Business Analyst", "Data Analyst"]   # dup + 5yr not sent to AI
    assert len(pushes) == 1
    title, msg, url, prio = pushes[0]
    assert title == "Shortlist (2d): 1 new APPLY (0 offer sponsorship), 1 MAYBE" and prio == "high"
    assert url == "https://github.com/me/job-watcher/actions/runs/42"
    assert msg.splitlines()[0].startswith("APPLY: Data Analyst | Capital One")
    report = summary.read_text()
    assert "## APPLY (1)" in report and "## MAYBE (1)" in report and "## SKIP (1)" in report
    assert "We sponsor / H-1B" in report          # pipe in quote cannot break the table
    assert not seen_before.exists() and not (tmp_path / "state.json").exists()   # alerts' files untouched
    shown = json.loads((tmp_path / "shortlisted.json").read_text())
    assert {v["verdict"] for v in shown.values()} == {"APPLY", "MAYBE", "SKIP"} and len(shown) == 3


def test_shortlist_days_clamped(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "SHORTLISTED_FILE", tmp_path / "shortlisted.json")
    got = {}
    monkeypatch.setattr(w, "load_sponsors", lambda: set())
    monkeypatch.setattr(w, "scrape_all", lambda state=None, now=None, fixed_hours=None: got.setdefault("h", fixed_hours) and [])
    monkeypatch.setattr(w, "send_push", lambda *a_, **k: True)
    w.run_shortlist(5)
    assert got["h"] == 48


def test_scrape_fixed_window_searches_all_terms(monkeypatch):
    import sys, types
    import pandas as pd
    calls = []

    def fake_scrape(**kw):
        calls.append((kw["site_name"][0], kw["search_term"], kw["hours_old"], kw["results_wanted"]))
        return pd.DataFrame([])

    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=fake_scrape))
    monkeypatch.setattr(w, "SITES", ["indeed", "linkedin"])
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    state = {"last_searched": {"indeed|data analyst": "2026-12-09T10:00:00+00:00"}}
    w.scrape_all(state, fixed_hours=24)
    li = [c for c in calls if c[0] == "linkedin"]
    assert len(li) == len(w.SEARCH_TERMS)
    assert all(c[2] == 24 for c in calls)
    assert all(c[3] == (w.RESULTS_MAX_LINKEDIN if c[0] == "linkedin" else w.RESULTS_MAX) for c in calls)
    assert state == {"last_searched": {"indeed|data analyst": "2026-12-09T10:00:00+00:00"}}   # unchanged


def test_shortlist_dedupes_cities_and_ranks_sponsorship(tmp_path, monkeypatch):
    import ai_screen as a
    monkeypatch.setattr(w, "SHORTLISTED_FILE", tmp_path / "shortlisted.json")
    monkeypatch.setattr(w, "load_sponsors", lambda: {"drw", "acme", "capital one"})
    jobs = [make_job("Data Analyst, Exploration", "DRW", "SQL", location="Chicago, IL"),
            make_job("Data Analyst - Exploration", "DRW Trading", "SQL Python longer description", location="New York, NY"),
            make_job("Data Analyst", "Acme", "SQL", location="Austin, TX"),
            make_job("Data Analyst", "Capital One", "SQL", location="McLean, VA")]
    jobs[1]["company"] = "DRW"   # same company name as posted twice
    monkeypatch.setattr(w, "scrape_all", lambda state=None, now=None, fixed_hours=None: jobs)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    spons = {"DRW": "not stated", "Acme": "offered", "Capital One": "not stated"}
    years = {"DRW": 2, "Acme": 3, "Capital One": 1}
    screened = []

    def fake_screen(job, **k):
        screened.append((job["company"], job["description"]))
        return a.parse_result(json.dumps({"verdict": "APPLY", "sponsorship": spons[job["company"]],
                                          "min_years": years[job["company"]], "resume": "Data Analyst",
                                          "reason": "ok", "quote": ""}))
    monkeypatch.setattr(a, "screen_job", fake_screen)
    pushes = []
    monkeypatch.setattr(w, "send_push", lambda title, msg, click_url="", priority="default", tags="":
                        pushes.append((title, msg)) or True)
    summary = tmp_path / "s.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    w.run_shortlist(1)
    # DRW read once, using the fuller description
    assert [c for c in screened if c[0] == "DRW"] == [("DRW", "SQL Python longer description")]
    assert len(screened) == 3
    title, msg = pushes[0]
    assert title == "Shortlist (1d): 3 new APPLY (1 offer sponsorship), 0 MAYBE"
    lines = msg.splitlines()
    assert lines[0] == "APPLY [sponsors]: Data Analyst | Acme | Data Analyst"   # offered first
    assert lines[1].startswith("APPLY: Data Analyst | Capital One")            # then known, fewer years
    assert lines[2].startswith("APPLY: Data Analyst, Exploration | DRW")
    report = summary.read_text()
    assert "Chicago, IL; New York, NY" in report


def test_role_key_ignores_case_punctuation_city():
    assert w.role_key("DRW Trading Group, LLC", "Data Analyst, Exploration") == \
        w.role_key("drw trading group", "Data Analyst - Exploration")
    assert w.role_key("DRW", "Data Analyst") != w.role_key("DRW", "Senior Data Analyst")


def test_shortlist_skips_roles_already_shown(tmp_path, monkeypatch):
    import ai_screen as a
    from datetime import datetime, timezone, timedelta
    sl = tmp_path / "shortlisted.json"
    monkeypatch.setattr(w, "SHORTLISTED_FILE", sl)
    monkeypatch.setattr(w, "load_sponsors", lambda: {"capital one", "acme"})
    jobs = [make_job("Data Analyst", "Capital One", "SQL"), make_job("BI Analyst", "Acme", "Power BI")]
    monkeypatch.setattr(w, "scrape_all", lambda state=None, now=None, fixed_hours=None: jobs)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    screened = []
    monkeypatch.setattr(a, "screen_job", lambda job, **k: screened.append(job["title"]) or a.parse_result(
        '{"verdict":"APPLY","sponsorship":"not stated","reason":"ok"}'))
    pushes = []
    monkeypatch.setattr(w, "send_push", lambda title, msg, click_url="", priority="default", tags="":
                        pushes.append((title, msg)) or True)
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    recent = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    sl.write_text(json.dumps({w.role_key("Capital One", "Data Analyst"): {"at": recent, "verdict": "APPLY"},
                              "old|role": {"at": old, "verdict": "SKIP"}}))
    w.run_shortlist(1)
    assert screened == ["BI Analyst"]                       # repeat not re-read by AI
    assert pushes[0][0] == "Shortlist (1d): 1 new APPLY (0 offer sponsorship), 0 MAYBE"
    saved = json.loads(sl.read_text())
    assert "old|role" not in saved and len(saved) == 2      # old entry expired, new one added
    # Second run: nothing new
    screened.clear(); pushes.clear()
    w.run_shortlist(1)
    assert screened == []
    assert pushes[0][1].startswith("No new roles since your last shortlist (2 already shown)")


def test_shortlist_dry_run_saves_nothing(tmp_path, monkeypatch):
    sl = tmp_path / "shortlisted.json"
    monkeypatch.setattr(w, "SHORTLISTED_FILE", sl)
    monkeypatch.setattr(w, "load_sponsors", lambda: {"capital one"})
    monkeypatch.setattr(w, "scrape_all", lambda state=None, now=None, fixed_hours=None: [make_job("Data Analyst", "Capital One", "SQL")])
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    w.run_shortlist(1, dry=True)
    assert not sl.exists()


def test_merge_shortlisted():
    import merge_state as m
    base = {"a": {"at": "2026-12-09T10:00:00+00:00", "verdict": "APPLY"},
            "b": {"at": "2026-12-09T12:00:00+00:00", "verdict": "SKIP"}}
    ours = {"b": {"at": "2026-12-09T11:00:00+00:00", "verdict": "APPLY"},
            "c": {"at": "2026-12-09T13:00:00+00:00", "verdict": "MAYBE"}}
    out = m.merge_shortlisted(base, ours)
    assert out["a"]["verdict"] == "APPLY" and out["b"]["verdict"] == "SKIP" and out["c"]["verdict"] == "MAYBE"

if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
