---
name: multi-job-application-assistant
description: "Applies to job links the user gives (Greenhouse, Ashby, Lever, Workday, LinkedIn, company sites): makes a tailored resume per job, fills and submits the forms, and tracks the results. Use when the user shares one or more job links or asks for help applying to a specific job. To also find the jobs, use full-job-search-and-apply."
---

# Apply to given job links

Run from the project folder. This is the apply half of `full-job-search-and-apply` for links the user already has.

1. `python scripts/setup.py check`. NOT READY: show the items and stop.
2. **Read each job** with `browser_navigate` and one `browser_evaluate` on the description container. Save all of them to
   `data/jobs.json` as `[{"company", "title", "jd": "<full text>", "url"}]`. Drop closed jobs and jobs that need a security
   clearance or a work status the profile doesn't have; tell the user why.
3. Continue with **Stage 3** (resumes from `data/jobs.json`), **Approval** and **Stage 4** (apply, track) in
   `.claude/skills/full-job-search-and-apply/SKILL.md`.
4. End with one table: Company, Role, ATS score, Status, What you need to do.

## References (read only when needed)
- `references/application-sites.md`: what to expect from each application site, and the fix for known problems.
- `form_maps/`: field maps for Greenhouse, Ashby and Workday, and the form helpers loaded into every page.

After a run, move proven entries from `data/form_learnings.jsonl` into the matching map.
