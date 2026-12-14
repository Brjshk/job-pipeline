# Filters and scoring

Code: `scripts/rules.py` (filters, fit) and `scripts/search.py` (match score, priority).

## Filters (a job must pass all)
| Filter | Rule | Where to change it |
|---|---|---|
| Title | Senior, Staff, Principal or Lead in AI, ML or data science; forward-deployed and AI solutions engineers; below manager level | `rules.py`: `_RELEVANT`, `_SENIOR`, `_BAD_TITLE` |
| Location | US remote, or a city in `local_area.cities` (empty list = remote only) | `config.json` |
| Age | posted within `days` | `config.json` |
| Pay | stated, and the top of the range reaches `minimum_salary` or `minimum_hourly` | `config.json` |
| Experience | stated, and within `min_experience` to `max_experience` | `config.json` |
| Blockers | no clearance, US-citizens-only, PhD-required or contract roles | `rules.py`: `_HARD_BLOCKS` |
| New | not seen, tracked or blocklisted before | automatic |

`require_stated: false` keeps postings that omit pay or years.

## Scores
- **Fit (0-100):** share of the posting's skill terms found in the base resume and `resume_facts.json`.
- **Match score (0-100):** pay, location, experience, freshness, role and AI/ML content combined. 80+ with fit 60+ is a top match.
- **Priority:** match score +10 for a HOT company, -15 for an AVOID company. It changes the order only.
- **Weak fit:** fit below `min_fit`, recruiter postings and missing hard skills. Listed separately for the user to decide.

Searching for another profession means editing the title lists, `LEXICON` in `rules.py` and the queries in `sources.py`.
