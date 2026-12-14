---
name: market-intel
description: Reads recent tech news and lists which companies are hiring or investing in AI (HOT) and which are laying off (AVOID), so the job search looks at the best companies first. Use for /market-intel, 'which companies are hiring', 'refresh the hot list', or before a job search. Doesn't find jobs or apply.
---

# Market news

Spawn the `market-intel-worker` agent with "Refresh the hot list.", or follow the 3 steps in
`.claude/agents/market-intel-worker.md` yourself. It needs no browser and takes about a minute.

- Input: about 26 news feeds (TechCrunch, GeekWire, CNBC, Crunchbase News and others), last 30 days.
- Output: `data/hot_list.json`, read by the job search automatically. Layoff news wins over hiring news.
- A dead feed is skipped and listed; it never stops the run.

Report the HOT names and the AVOID names with one reason each.
