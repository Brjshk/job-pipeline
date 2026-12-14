"""Set up, check, test and start the job pipeline. Run from the project folder.

  python scripts/setup.py init            create my-info/ from the samples and this machine's local settings
  python scripts/setup.py check           is everything ready for a real run? exit 0 = yes
  python scripts/setup.py test [--live]   run every test in a throwaway folder; --live also calls public job and news sites
  python scripts/setup.py start           open Claude Code with only this folder's skills, agents, settings and memory

init never overwrites a file you already have.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import workspace as W  # noqa: E402

ROOT = W.ROOT
SAMPLES = os.path.join(ROOT, "my-info", "samples")
SKILLS = os.path.join(ROOT, ".claude", "skills")
RESUME = os.path.join(SKILLS, "full-job-search-and-apply", "scripts")
SEARCH = os.path.join(SKILLS, "job-hunter-senior-ai-ds", "scripts")
EMAIL = os.path.join(SKILLS, "email-reply-flow")
FILES = {f: f for f in ("config.json", "profile.json", "resume.json", "resume_facts.json", "search_blocklist.json", "email_config.json")}
JD = ("Acme is hiring a Staff Machine Learning Engineer to build LLM agents. Requirements: Python, LangGraph, MCP, "
      "Amazon Web Services, Kubernetes, LLM evaluation, Salesforce and 8+ years of experience. ")


def init(home=None, quiet=False):
    home = home or W.HOME
    memory = os.path.join(home, "data", "memory")
    for d in (os.path.join(home, "my-info"), os.path.join(home, "output"), os.path.join(home, "logs"), memory):
        os.makedirs(d, exist_ok=True)
    made = []
    for src, dst in FILES.items():
        dst = os.path.join(home, "my-info", dst)
        if not os.path.exists(dst):
            shutil.copyfile(os.path.join(SAMPLES, src), dst)
            made.append(dst)
    env = os.path.join(home, ".env")
    if not os.path.exists(env):
        shutil.copyfile(os.path.join(ROOT, ".env.example"), env)
        made.append(env)
    index = os.path.join(memory, "MEMORY.md")
    if not os.path.exists(index):
        with open(index, "w", encoding="utf-8") as f:
            f.write("# Memory Index\n")
        made.append(index)
    if home == ROOT:  # memory needs an absolute path, so it is written per machine and never committed
        path = os.path.join(ROOT, ".claude", "settings.local.json")
        local = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                local = json.load(f)
        want = memory.replace("\\", "/")
        if local.get("autoMemoryDirectory") != want:
            local["autoMemoryDirectory"] = want
            with open(path, "w", encoding="utf-8") as f:
                json.dump(local, f, indent=2)
            made.append(path)
    if not quiet:
        for m in made:
            print("wrote", os.path.relpath(m, home))


def start():
    """User-level skills, agents, CLAUDE.md and settings on this machine stay out of the session."""
    exe = shutil.which("claude") or os.path.expanduser(os.path.join("~", ".local", "bin", "claude.exe" if os.name == "nt" else "claude"))
    if not os.path.exists(exe):
        print("Claude Code not found: https://code.claude.com/docs/en/setup")
        return 1
    env = dict(os.environ)  # the skills call "python": make sure it is the one that has the packages
    env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
    return subprocess.call([exe, "--setting-sources", "project,local", *sys.argv[2:]], cwd=ROOT, env=env)


def py(args, env=None, cwd=None, timeout=600):
    cmd = [sys.executable, "-B", "-X", "utf8", *args]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 1, "", f"no result after {timeout}s")


def make_resume(env, out):
    """One offline resume from the workspace's own files; returns (ok, output)."""
    os.makedirs(out, exist_ok=True)
    jobs = os.path.join(out, "jobs.json")
    with open(jobs, "w", encoding="utf-8") as f:
        json.dump([{"company": "Acme", "title": "Staff Machine Learning Engineer", "jd": JD, "url": "https://example.com/1"}], f)
    p = py([os.path.join(RESUME, "generate_resumes.py"), "--jobs", jobs, "--out", out, "--offline"], env)
    return p.returncode == 0 and "1/1 resumes built" in p.stdout, (p.stdout + p.stderr).strip()


def check():
    bad = []

    def need(ok, label, fix=""):
        print(("ok    " if ok else "FIX   ") + label + ("" if ok or not fix else f" -> {fix}"))
        if not ok:
            bad.append(label)

    need(sys.version_info >= (3, 10), f"Python {sys.version.split()[0]}", "install Python 3.10 or newer")
    for mod in ("openpyxl", "pymupdf", "openai", "playwright"):
        need(importlib.util.find_spec(mod) is not None, f"Python package {mod}", "pip install -r requirements.txt")
    need(bool(shutil.which("python")), "the command python works", "activate the virtual environment, see README.md")
    need(bool(shutil.which("npx")), "Node.js (npx) for the Playwright browser", "install Node.js 18 or newer")
    data = {}
    need(os.path.exists(W.ENV), ".env", "run: python scripts/setup.py init")
    for rel in FILES.values():
        path = os.path.join(W.INFO, rel)
        if not os.path.exists(path):
            need(False, f"my-info/{rel}", "run: python scripts/setup.py init")
        elif rel.endswith(".json"):
            try:
                with open(path, encoding="utf-8") as f:
                    data[rel] = json.load(f)
            except ValueError as e:
                need(False, f"{rel} is valid JSON", str(e))
    for rel in ("profile.json", "resume.json", "resume_facts.json"):
        if rel in data:
            need(not data[rel].get("_sample"), f"{rel} holds your own details", "replace the sample values, then delete _sample")
    contact = (data.get("profile.json") or {}).get("contact", {})
    blank = [k for k in ("first_name", "last_name", "email", "phone", "city", "state", "country") if not contact.get(k)]
    need(not blank, "profile.json contact details", f"fill in {', '.join(blank)}")
    need(not re.search(r'"[^"]*(password|passwd|secret)[^"]*"\s*:\s*"[^"]+"', json.dumps(data.get("profile.json", {})), re.I),
         "no password stored in profile.json", "remove it; you sign in yourself")
    if not os.path.exists(W.BASE_PDF):
        need(False, "base_resume.pdf", "run: python .claude/skills/full-job-search-and-apply/scripts/build_base_resume.py")
    elif not bad:
        newest = max(os.path.getmtime(W.RESUME_JSON), os.path.getmtime(W.FACTS))
        need(os.path.getmtime(W.BASE_PDF) >= newest, "base_resume.pdf is up to date", "run build_base_resume.py again")
        with tempfile.TemporaryDirectory() as d:
            ok, out = make_resume({**os.environ, "JOB_PIPELINE_QUIET": "1"}, d)
        need(ok, "a tailored resume can be built", out[-600:])
    local = os.path.join(ROOT, ".claude", "settings.local.json")
    here = ""
    if os.path.exists(local):
        with open(local, encoding="utf-8") as f:
            here = json.load(f).get("autoMemoryDirectory", "")
    need(os.path.normcase(os.path.normpath(here)) == os.path.normcase(os.path.join(W.DATA, "memory")), "Claude's memory is kept in data/memory", "run: python scripts/setup.py init")
    print("\n" + ("READY" if not bad else f"NOT READY: {len(bad)} item(s) to fix"))
    return 1 if bad else 0


def test(live):
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="job-pipeline-test-", ignore_cleanup_errors=True) as home:
        env = {**os.environ, "JOB_PIPELINE_HOME": home, "OPENAI_API_KEY": "", "TMP": home, "TEMP": home, "TMPDIR": home}
        init(home, quiet=True)
        results = []

        def done(name, ok, out=""):
            results.append(ok)
            print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n{out[-1500:]}"), flush=True)

        p = py([os.path.join(RESUME, "build_base_resume.py")], env)
        done("base resume from resume.json", p.returncode == 0, p.stdout + p.stderr)

        suites = {"resume truthfulness": (RESUME, "test_resumes.py"), "search rules": (SEARCH, "test_rules.py"),
                  "search sources": (SEARCH, "test_sources.py"), "search priorities": (SEARCH, "test_researcher.py"),
                  "search throttling": (SEARCH, "test_workday_tenants.py"),
                  "email tone and judge": (os.path.join(EMAIL, "tests"), "test_flow.py"),
                  "email triage": (os.path.join(EMAIL, "tests"), "test_pipeline_link.py")}
        # the rules tests assert the default local area, so they run without a config.json
        bare = os.path.join(home, "bare")
        os.makedirs(bare)
        bare_env = {**env, "JOB_PIPELINE_HOME": bare}

        def suite(item):
            name, (folder, f) = item
            return name, py([f], bare_env if folder == SEARCH else env, folder, 120)

        with ThreadPoolExecutor(os.cpu_count() or 4) as ex:
            for name, p in ex.map(suite, suites.items()):
                done(name, p.returncode == 0, p.stdout + p.stderr)

        out = os.path.join(home, "output", "2026-01-05", "resumes")
        ok, text = make_resume(env, out)
        done("tailored resume, end to end", ok and "Salesforce" in text, text)  # Salesforce must be reported as a gap

        rows = os.path.join(home, "rows.json")
        with open(rows, "w", encoding="utf-8") as f:
            json.dump([{"Batch": 1, "Company": "Acme", "Position": "Staff Machine Learning Engineer", "ATS Score": 80,
                        "Status": "Submitted", "Date": "2026-01-05", "Job URL": "https://example.com/1"}], f)
        p = py([os.path.join(RESUME, "tracker_add.py"), rows, "2026-01-05"], env)
        done("application tracker", p.returncode == 0 and "'Submitted': 1" in p.stdout, p.stdout + p.stderr)

        p = py([os.path.join(SEARCH, "prep_search.py")], env)
        done("duplicate check reads the tracker", "1 company|title pairs" in p.stdout and "1 resumes" in p.stdout, p.stdout + p.stderr)

        mail = os.path.join(home, "mail.json")
        with open(mail, "w", encoding="utf-8") as f:
            json.dump([{"id": "1", "threadId": "1", "from": "Ann Lee <ann.lee@acme.com>",
                        "subject": "Interview for Staff Machine Learning Engineer", "snippet": "Could you share your availability?"}], f)
        p = py([os.path.join(EMAIL, "scripts", "pipeline_link.py"), "triage", mail], env)
        done("employer reply matched to the application", "DRAFT_REPLY" in p.stdout and "company+role" in p.stdout, p.stdout + p.stderr)

        py([os.path.join(HERE, "daily_log.py"), "need", "Contoso: solve the CAPTCHA https://example.com/2"], env)
        p = py([os.path.join(HERE, "daily_log.py"), "show", "2026-01-05"], env)
        q = py([os.path.join(HERE, "daily_log.py"), "show"], env)
        done("daily log page", "| Acme | Staff Machine Learning Engineer | 80 | Submitted |" in p.stdout and "**1** |" in p.stdout
             and "Contoso: solve" in q.stdout and "Resumes: 1 of 1 built" in q.stdout, p.stdout + q.stdout + q.stderr)

        stray = [f for f in os.listdir(home) if f not in (".env", "my-info", "output", "logs", "data", "bare", "rows.json", "mail.json")
                 and not f.startswith("tmp")]
        done("nothing written outside the four folders", not stray, str(stray))

        if live:
            def news():
                q = py([os.path.join(SKILLS, "market-intel", "scripts", "news.py"), "fetch"], env)
                return "live news feeds", q.returncode == 0 and "relevant headlines" in q.stdout, q.stdout + q.stderr

            def search():
                run = os.path.join(home, "output", "live")
                q = py([os.path.join(SEARCH, "search.py"), "run", "--target", "2", "--minutes", "2", "--sources", "ats,remote", "--out", run], env)
                return "live job search", q.returncode == 0 and os.path.exists(os.path.join(run, "results.json")), q.stdout + q.stderr

            with ThreadPoolExecutor(2) as ex:
                for name, ok, text in ex.map(lambda f: f(), (news, search)):
                    done(name, ok, text)
                    print("      " + " | ".join(text.strip().splitlines()[:2])[:240])
    print(f"\n{sum(results)}/{len(results)} passed in {time.time() - t0:.0f}s")
    return 0 if all(results) else 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "init":
        init()
        print("Next: fill in my-info/, then run: python scripts/setup.py check")
    elif cmd == "start":
        sys.exit(start())
    elif cmd == "check":
        sys.exit(check())
    elif cmd == "test":
        sys.exit(test("--live" in sys.argv))
    else:
        print(__doc__)
        sys.exit(2)
