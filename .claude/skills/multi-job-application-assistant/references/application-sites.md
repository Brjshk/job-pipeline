# Application sites

| Site | Account | Batch | Notes |
|---|---|---|---|
| Greenhouse, Ashby | no | 5 | field maps in `form_maps/` |
| Lever, SmartRecruiters, Workable, Rippling | no | 5 | often a CAPTCHA at the end: park |
| Dice, LinkedIn Easy Apply | signed in | 4-5 | pre-filled resume and answers are often wrong |
| Workday | yes, per company | 2-3 | field map in `form_maps/`; many dropdowns |
| iCIMS, Oracle, Taleo, SuccessFactors | yes | 2-3 | the user signs in first |

## Every site
- Upload this job's resume yourself. Sites silently attach the last one used. Check the file name afterwards.
- Check every pre-filled answer, especially years of experience, email and phone country.
- Go to the application site directly instead of through a company wrapper page.
- Read pages with `browser_evaluate`. Snapshots of LinkedIn and Workday pages are very large: scope them to the open form.
- If a click is blocked by a sticky footer, scroll the field to the centre first.
- 403 without a challenge: retry once from a new tab, then mark Blocked - Technical.
- A clear confirmation page is enough evidence. Search Gmail once only when it is unclear.

## Known problems
| Site | Problem | Fix |
|---|---|---|
| Greenhouse | first name doubles, old resume attached, phone country blank | `window.__ats.ghCheck(...)` before Submit |
| Greenhouse | company page can't be read | `job-boards.greenhouse.io/embed/job_app?for=<slug>&token=<gh_jid>`; get the slug from the iframe `src` |
| Ashby | dropdown shows text but isn't selected | click the option in the list, don't press Enter |
| Ashby | wrapper page | `jobs.ashbyhq.com/<slug>/<ashby_jid>/application` |
| Workday | "illegal characters" in job descriptions | replace `[ ]` with `( )` |
| Workday | dates ignore normal typing | click the date section, then press one key per digit |
| Workday | a past job is missing after autofill | compare with `my-info/resume.json`, add it back |
| LinkedIn | external Apply opens slowly | wait up to 10 seconds for the new tab |
| LinkedIn Easy Apply | years of experience pre-filled wrongly | correct every field from the profile |
| Any | upload dialog closes but no file is attached | retry once, then Blocked - Technical |
