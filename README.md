# Job Watcher

Sends a push notification to your phone within about 15 to 30 minutes of a new
**Data Analyst / Business Analyst** job being posted in the USA, filtered for
0 to 3 years of experience and visa sponsorship. Runs free on GitHub Actions,
so your laptop can be off.

## How it works

| Step | What happens |
|---|---|
| 1 | Every 15 minutes GitHub runs `watcher.py` |
| 2 | It pulls jobs posted since the last search (at least 2 hours, at most 48) from Indeed, LinkedIn, Google Jobs, ZipRecruiter and Glassdoor |
| 3 | Keeps analyst titles; drops Principal, Lead, Manager, Intern, III/IV, clearance |
| 4 | Drops jobs asking for more than 3 years of experience |
| 5 | Drops postings that say "no sponsorship", "US citizen only", "clearance required" |
| 6 | Keeps postings that mention sponsorship (HIGH) or come from a known H-1B sponsor in `sponsors.txt` (KNOWN) |
| 7 | Skips anything already alerted (`seen.json`), even if the same job appears on two sites |
| 8 | Sends a push to your phone via the free ntfy app; tapping it opens the job |

The very first run does not alert. It saves current jobs and sends one
"Job Watcher is running" message, so your phone is not flooded.

## Resume matching

Each alert says which of the 5 resumes to use, for example:

```
Use: Geospatial Analyst resume
Capital One
McLean, VA
Known H-1B sponsor | 2+ yrs exp
Skills matched (6): GIS, ArcGIS, Python, SQL, spatial, imagery
via linkedin
```

| Resume | Searched as | Title examples |
|---|---|---|
| Data Analyst | data analyst | Data Analyst, Product Analyst, Operations Analyst |
| Business Analyst | business analyst | Business Analyst, Business Operations Analyst |
| Business Intelligence Analyst | business intelligence analyst | BI Analyst, Power BI Analyst, Reporting Analyst |
| Data Quality : Governance | data quality analyst, data governance analyst | Data Quality Analyst, Data Steward |
| Geospatial Analyst | GIS analyst, geospatial analyst | GIS Analyst, Remote Sensing Analyst |

The resume is chosen by title match plus how many of that resume's skills
appear in the description. Jobs whose description matches fewer than
`MIN_SKILL_MATCHES` (2) skills are skipped. Edit `RESUMES` at the top of
`watcher.py` to change searches, titles or skills.

## Setup checklist (about 15 minutes)

### A. Phone app

1. Install **ntfy** on your phone (App Store or Google Play, free).
2. Pick a secret topic name nobody can guess, for example `manoj-jobs-7f3k9q2x`.
   Anyone who knows the topic name can read it, so do not use something simple.
3. In the app, tap **+**, enter the topic name, server `ntfy.sh`, and subscribe.

### B. GitHub repo

1. Go to https://github.com/new
2. Name it `job-watcher`. Choose **Public**.
   Public repos get unlimited free Actions minutes. A private repo running every
   15 minutes would use more than the 2,000 free minutes per month.
   Your topic name stays private because it is stored as a secret, not in code.
3. Upload all files from this folder, including the hidden `.github` folder
   (drag the whole folder contents into "uploading an existing file", or use git):

   ```bash
   cd job-watcher
   git init
   git add .
   git commit -m "Job watcher"
   git branch -M main
   git remote add origin https://github.com/YOUR_USERNAME/job-watcher.git
   git push -u origin main
   ```

### C. Secret

1. In the repo: **Settings > Secrets and variables > Actions > New repository secret**
2. Name: `NTFY_TOPIC`  Value: your topic name from step A2.

### D. Allow the workflow to save progress

1. **Settings > Actions > General > Workflow permissions**
2. Select **Read and write permissions**, then Save.

### E. Test

1. **Actions** tab > if asked, click "I understand my workflows, go ahead and enable them".
2. Click **Job Watcher** > **Run workflow** > mode `test` > Run.
   Your phone should get "Job Watcher test" within a minute.
3. Run again with mode `dry` and open the log. You should see results per site
   and a list of matches. Nothing is sent in dry mode.
4. Run again with mode `normal`. You get "Job Watcher is running".
   From now on it runs by itself every 15 minutes.

## Sponsor list (automatic)

The workflow **Update Sponsors** downloads the official USCIS H-1B Employer
Data Hub export and rebuilds `sponsors.txt` on the 1st of every month.
Run it once by hand after setup: **Actions > Update Sponsors > Run workflow**.
The log shows how many sponsors were written.

Manual alternative: download CSVs from
https://www.uscis.gov/tools/reports-and-studies/h-1b-employer-data-hub into a
`uscis_data` folder, run `python build_sponsors.py`, then commit `sponsors.txt`.

## Shortlist: AI-checked list when you want to apply

Actions > Job Watcher > Run workflow > mode `shortlist`, days `1` or `2`.
It searches every term on every site over that window, applies the keyword
filters, lets the AI read the remaining postings, and sends one push:
"Shortlist (1d): X APPLY, Y MAYBE". Tap it for the full table with links,
resume, sponsorship sentence and reason (the run's Summary page).
It ignores which jobs were already alerted and saves nothing. A run takes
about 15 to 30 minutes and uses a few cents of OpenAI credit
(`MAX_AI_SCREENS_SHORTLIST` caps it at 120 jobs).

The automatic 15 minute alerts do not use the AI (`AI_IN_ALERTS = False`),
so they cost nothing.

## AI screening (OpenAI)

After the keyword filters, `ai_screen.py` sends each matching job's
description to a small OpenAI model, which marks it:

| Verdict | Meaning | Phone |
|---|---|---|
| APPLY | No rule broken, fits your skills | High priority alert, title starts `[APPLY]` |
| MAYBE | Sponsorship not stated or description missing | Normal alert, `[MAYBE]` |
| SKIP | No sponsorship, clearance, 4+ years, senior/lead, or not an analyst role | One quiet "AI skipped N jobs" summary |

Alerts show the AI's reason and the exact sponsorship sentence it found.

Setup: add a repository secret `OPENAI_API_KEY` (an API key from
https://platform.openai.com/api-keys; API billing is separate from ChatGPT
Plus). Without the secret, screening is off and alerts work as before.
The script tries `gpt-6-luna`, then `gpt-5-nano`, then `gpt-4o-mini`. To force a
model, add a repository **variable** `OPENAI_MODEL`. At most
`MAX_AI_SCREENS_PER_RUN` (40) jobs are screened per run.

## Reliable 15 minute runs (cron-job.org)

GitHub's own schedule often runs hours late. The watcher covers gaps by
looking back to its last search (`state.json`), but for fast alerts use a free
external timer to start the workflow every 15 minutes:

1. Create a fine-grained token: https://github.com/settings/personal-access-tokens/new
   - Repository access: Only select repositories > `job-watcher`
   - Permissions > Repository > Actions: Read and write
2. Sign up at https://cron-job.org and create a cron job:
   - URL: `https://api.github.com/repos/manojabanakar/job-watcher/actions/workflows/watch.yml/dispatches`
   - Schedule: every 15 minutes
   - Advanced > Request method: `POST`
   - Headers: `Accept: application/vnd.github+json`, `Authorization: Bearer <token>`, `X-GitHub-Api-Version: 2022-11-28`
   - Request body: `{"ref":"main","inputs":{"mode":"normal"}}`
3. Test run: cron-job.org should show HTTP 204, and Actions shows a new run.

## Settings you may want to change (top of `watcher.py`)

| Setting | Default | Meaning |
|---|---|---|
| `RESUMES` | 5 resumes | Searches, titles and skills per resume |
| `MIN_SKILL_MATCHES` | 2 | Skip jobs matching fewer of your skills |
| `SITES` | indeed, linkedin, google, zip_recruiter, glassdoor | Where to search. Blocked sites are logged and skipped |
| `COMPANY_EXCLUDE` | empty | Company name regexes to skip |
| `MAX_YEARS_EXPERIENCE` | 3 | Drop jobs asking for more |
| `ALERT_UNKNOWN_SPONSOR` | False | True = also alert when company is not a known sponsor and the posting says nothing either way |
| `TITLE_INCLUDE` / `TITLE_EXCLUDE` | see file | Title filters |
| `MAX_ALERTS_PER_RUN` | 10 | Extra matches go into one summary push |

## Things to know

| Topic | Detail |
|---|---|
| Speed | GitHub can start scheduled runs a few minutes late. Expect alerts 15 to 30 minutes after posting |
| LinkedIn | Often blocks cloud servers. If logs show LinkedIn errors every run, set `FETCH_LINKEDIN_DESCRIPTION = False` or remove `linkedin` from `SITES`. Indeed is the most reliable |
| Sponsorship | KNOWN means the company has sponsored before, not a promise for this job. Confirm with the recruiter |
| Pausing | **Actions > Job Watcher > ... > Disable workflow** |
| GitHub auto-disable | GitHub disables scheduled workflows after 60 days with no repo activity. Saving `seen.json` counts as activity |

## Local commands

```bash
pip install -r requirements.txt
python watcher.py --dry-run                 # see matches, send nothing
NTFY_TOPIC=your-topic python watcher.py --test-notify
python -m pytest -q                          # run tests
```
