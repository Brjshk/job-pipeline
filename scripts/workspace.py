"""Every path the pipeline uses. All of them are inside this project folder.

JOB_PIPELINE_HOME moves the private folders (my-info, output, logs, data) elsewhere; only the tests use it.
"""
import json
import os
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = os.path.abspath(os.environ.get("JOB_PIPELINE_HOME") or ROOT)


def _p(*parts):
    return os.path.join(HOME, *parts)


INFO, OUTPUT, LOGS, DATA = _p("my-info"), _p("output"), _p("logs"), _p("data")
CONFIG, PROFILE, FACTS = _p("my-info", "config.json"), _p("my-info", "profile.json"), _p("my-info", "resume_facts.json")
RESUME_JSON, BASE_PDF = _p("my-info", "resume.json"), _p("my-info", "base_resume.pdf")
BLOCKLIST, ENV = _p("my-info", "search_blocklist.json"), _p(".env")
EMAIL, EMAIL_CONFIG = _p("data", "email"), _p("my-info", "email_config.json")


def load_env():
    """Put .env values into the environment; a value that is already set there wins."""
    if os.path.exists(ENV):
        with open(ENV, encoding="utf-8") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep and not key.startswith("#") and value.strip() and not os.environ.get(key.strip()):
                    os.environ[key.strip()] = value.strip().strip("'\"")


def day_dir(day=None):
    """output/<date>/ - everything produced on one day."""
    path = _p("output", str(day or date.today()))
    os.makedirs(path, exist_ok=True)
    return path


def config():
    if not os.path.exists(CONFIG):
        return {}
    with open(CONFIG, encoding="utf-8") as f:
        return json.load(f)


def log(stage, text, **data):
    """One line in today's log page. A logging problem never stops the stage that called it."""
    if os.environ.get("JOB_PIPELINE_QUIET"):  # setup checks are not part of the day's work
        return
    try:
        import daily_log
        daily_log.add(stage, text, **data)
    except Exception as e:
        print(f"warning: daily log not updated ({e})", file=sys.stderr)
