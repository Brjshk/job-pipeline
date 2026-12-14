# Setup instructions for an AI coding agent

Goal: make this project ready for a real run on this machine. Work from the folder that contains this file and use relative
paths. Do the steps in order; each one has a check. Don't apply to any job during setup.

## 1. Check the tools
Run `python --version` (3.10+), `node --version` (18+), `claude --version`. Google Chrome must be installed. If something is
missing, tell the user what to install and wait. On macOS and Linux only `python3` may exist:
step 2 fixes that with a virtual environment, where the command is `python`.

## 2. Install
```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
python scripts/setup.py init
```
On Windows, the first two lines are `python -m venv .venv` and `.venv\Scripts\activate`.
If each of your commands runs in a new shell, activate the environment in the same command.
Check: `my-info/` contains `profile.json`, `resume.json`, `resume_facts.json`, `config.json`, and
`.claude/settings.local.json` exists. Run `init` again whenever the folder is moved.

## 3. Test the installation
`python scripts/setup.py test`. Check: every line says PASS. It uses a throwaway folder and a fictional candidate. Fix
failures before going on.

## 4. Fill in the user's details
Ask the user for their current resume, then for everything it doesn't answer, in one message. Never guess, and never ask for
a password.

| File | Fill in |
|---|---|
| `my-info/resume.json` | name, contact, jobs, education: copied from the resume, not reworded |
| `my-info/resume_facts.json` | true building blocks for tailoring: 4 openers, 8+ one-line sentences of 10-20 words (each with `tags`), 2 closers, and 5-8 skill rows with 25-40 skills in total. Every item must be supported by the resume or confirmed by the user. Numbers may appear only if they are also in `resume.json` |
| `my-info/profile.json` | contact, work authorization, years per skill, consents, recurring answers. Leave `null` where the user hasn't answered |
| `my-info/config.json` | minimum pay, experience range, posting age, local cities (`[]` = remote only), approval |
| `my-info/email_config.json` | signature |
| `my-info/search_blocklist.json` | companies to skip, such as the current employer |
| `.env` (project folder) | optional: the user adds `OPENAI_API_KEY` themselves for better sentence selection. Don't read this file |

Show the user `resume_facts.json` and `profile.json` and get a clear yes that everything is true. Then delete the `_sample` line
from `profile.json`, `resume.json` and `resume_facts.json`.

## 5. Build the base resume
`python .claude/skills/full-job-search-and-apply/scripts/build_base_resume.py`
Check: look at `my-info/base_resume.pdf` together with the user. Run it again after any change to `resume.json` or
`resume_facts.json`.

## 6. Final check
`python scripts/setup.py check`. Check: the last line is READY. Fix each FIX line as it suggests.

## 7. Connect and hand over
Tell the user to:
1. Run `python scripts/setup.py start`, accept the folder trust question, and run `/mcp`: `playwright` should be connected.
2. Optional: connect Gmail and Google Calendar at claude.ai, Settings, Connectors.
3. Sign in to Google and any job sites once in the browser window that the pipeline opens.
4. Start small: `/full-job-search-and-apply find and apply to 3 jobs`, then read `logs/<date>.md`.

## Problems
| Symptom | Fix |
|---|---|
| `summary too short` or `skills too short` | add more true sentences or skills to `resume_facts.json`, rebuild the base resume |
| `headings ... not found on one page` | shorten the skills rows, rebuild the base resume |
| playwright not connected | run `npx -y @playwright/mcp@0.0.87 --help` once, then restart Claude Code |
| browser profile in use | close the other browser window or session using `data/browser` |
| file upload refused | start Claude Code from this folder |
| search finds nothing | check `my-info/config.json`; widen `days`, pay or experience only with the user's OK |
