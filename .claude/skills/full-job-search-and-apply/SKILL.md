---
name: full-job-search-and-apply
description: "Runs the whole job pipeline: market news, job search, a tailored resume per job, applications, tracking and employer replies. Use for requests like 'find and apply to 20 fresh jobs', 'run the pipeline for 15 openings' or /full-job-search-and-apply. For search only use job-hunter-senior-ai-ds; for job links the user already has use multi-job-application-assistant."
---

# Full job search and apply

You are the coordinator. Run the stages in order and repeat them until the target number of **Submitted** applications is
reached or the user stops. All paths are relative to the project folder; run every command from there.

## Start
1. Read the request: target count, exclusions, filters. No count given: ask. Confirm the plan in one line.
2. `python scripts/setup.py check`. If it says NOT READY, show the items and stop: a real run on sample data would send a
   fictional person's details to employers.
3. `python scripts/daily_log.py show` for what already happened today, and Stage 5 once for overnight replies.

## Stage 1 - Market news (skip if `data/hot_list.json` is less than 3 days old)
Spawn `market-intel-worker`: "Refresh the hot list." Optional: if it fails, log the problem and go on.

## Stage 2 - Job search
Spawn one `job-researcher` in the background with the target (ask for 1.5x what is still missing), exclusions and any
non-default filter. It returns a run folder `output/<date>/search_<time>/` with `jobs.json` (priority order, full job
descriptions) and `report.md`. Don't re-read job descriptions yourself. Ask the user once about the weak-fit list; don't
wait for the answer.

## Stage 3 - Resumes
Run it yourself:
`python .claude/skills/full-job-search-and-apply/scripts/generate_resumes.py --jobs <run folder>/jobs.json --report <run folder>/resumes.json`

PDFs go to `output/<date>/resumes/`. Only headline, Summary and Technical Knowledge change, and only with sentences and
skills from `my-info/resume_facts.json`. In the report, `coverage` = share of the job's requirements honestly present,
`ats_score` = independent score for the tracker, `gaps` = missing skills.
- Look at one PDF per batch.
- Never hand-write resume text to raise a score. A missing skill stays a gap unless the user confirms they have it; then
  add it to `resume_facts.json`.

## Approval
If `approve_before_apply` is true in `my-info/config.json`, show one table (Company, Role, ATS score, Coverage, Gaps, Link)
and ask one question: apply to all, or which to leave out. If false, go straight on.

## Stage 4 - Apply and track
1. **Order:** forms without an account first (Greenhouse, Ashby, Lever, SmartRecruiters), account sites last (Workday,
   iCIMS, Oracle, Taleo). Group batches by site.
2. **Batch:** spawn one `job-apply-worker` per batch, 5 jobs for no-account forms, 2-3 for account sites. Never run two at
   once: they share one browser. Make one `browser_tabs` call first; if the browser is down, fix that before spawning.
3. **Packet per job:** URL, company, position, resume path, ATS score, site type, and the location, pay and clearance
   rules that make a job ineligible. Pass on anything learned from earlier batches. Never contradict the worker's hard rules.
4. **Track** right after each batch: write the rows to `data/rows.json`, then
   `python .claude/skills/full-job-search-and-apply/scripts/tracker_add.py data/rows.json`
   Columns: Batch, Company, Position, Resume Used, Fit Score, ATS Score, Status, Submission Evidence, Date, Notes, Job URL.
   Status is exactly what the worker returned. Never record Submitted without evidence.
5. **Unfamiliar or stuck page:** `playwright-observer-worker` reads it, you write an exact action list from the profile,
   `playwright-action-worker` carries it out. One at a time, only between batches. The same blocker twice: stop and log it.

Parked jobs never stop the run. They appear under "Needs you" in the daily log; the user finishes them in the open tabs.

## Stage 5 - Employer replies
Once at the start and once before the final report. Follow "Pipeline mode" in
`.claude/skills/email-reply-flow/SKILL.md`. It only creates drafts. No Gmail connector: say so and go on.

## Repeat
Below target: go back to Stage 2. If a search finds nothing new, tell the user the supply is used up and offer wider filters
(`--days`, salary, experience) or a run tomorrow; don't loosen a filter yourself.

## Final report
Short: jobs found, resumes, submitted / needs you / other, replies that need an answer, and the link
`logs/<date>.md`. Every job table you show includes the ATS score.

## Logging
Scripts log their own results to `logs/<date>.md`. Add only what they can't know:
`python scripts/daily_log.py problem "<Stage>" "<what failed>"` and `python scripts/daily_log.py need "<Company>: <what to do> <link>"`.
