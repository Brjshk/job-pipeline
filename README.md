# Job Pipeline

A Claude Code project that finds fresh jobs, tailors a truthful resume for each one, applies and tracks the results.
Sorting and answering employer mail is a separate command, `/email-reply-flow`. Everything it reads and writes stays in this folder.

![Architecture](docs/architecture.png)

## Set up

You need [Claude Code](https://code.claude.com/docs/en/setup), Python 3.10+, Node.js 18+ and Google Chrome. The Gmail
connector (claude.ai, Settings, Connectors) is optional: it adds duplicate checks and employer replies.

**With an AI agent:** open this folder in Claude Code and say *"Follow AGENT_SETUP.md"*.

**By hand** (macOS, Linux):
```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
python scripts/setup.py init
```
On Windows, the first two lines are `python -m venv .venv` and `.venv\Scripts\activate`.

Fill in the files in `my-info/`, then:
```
python .claude/skills/full-job-search-and-apply/scripts/build_base_resume.py
python scripts/setup.py check
```
`.env` is optional: add an `OPENAI_API_KEY` for better sentence selection in resumes. Without it, selection runs offline.

## Run

In a new terminal, activate the virtual environment first (`source .venv/bin/activate`).
```
python scripts/setup.py start
```
Then type, for example, `/full-job-search-and-apply find and apply to 10 jobs`.

`start` opens Claude Code with only this folder's skills, agents, settings and memory.

| Command | Use |
|---|---|
| `/full-job-search-and-apply` | the whole pipeline |
| `/job-hunter-senior-ai-ds` | search only |
| `/multi-job-application-assistant` | apply to links you already have |
| `/market-intel` | which companies are hiring or cutting jobs |
| `/email-reply-flow` | answer email |

## Folders

| Folder | What is in it |
|---|---|
| `logs/` | **Start here.** One short page per day: results, what needs you, problems |
| `output/<date>/` | Jobs found, resumes and the application tracker for that day |
| `my-info/` | Your profile, resume, approved facts and settings |
| `data/` | History, memory and browser sign-ins. No need to open it |
| `.claude/` | Skills, agents and settings |
| `scripts/` | Setup and the daily log |

## Good to know

- **You approve each batch** before anything is sent. Set `approve_before_apply` to `false` in `my-info/config.json` to skip that.
- **Some steps stay with you:** CAPTCHAs, passwords, codes, and questions about who is applying. They are listed under
  "Needs you" in the daily log, with the browser tab left open.
- **Resumes never contain invented text.** Only sentences and skills from `my-info/resume_facts.json` are used.
- **The pipeline only drafts email replies.** `/email-reply-flow` sends one after you approve it.
- **Private files are excluded from git:** `.env`, `my-info/`, `output/`, `logs/`, `data/`. Don't send `data/` to anyone; it holds
  your browser sign-ins.
- **Scope:** US jobs in AI, ML and data science, Senior and above. Salary, location and experience are in
  `my-info/config.json`; other professions need changes described in
  `.claude/skills/job-hunter-senior-ai-ds/references/filters-and-scoring.md`.
- Some job sites limit automated use. Check their terms before you run this.
- `python scripts/setup.py test` checks the installation without applying to anything.
