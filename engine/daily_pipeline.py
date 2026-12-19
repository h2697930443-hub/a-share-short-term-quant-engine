#!/usr/bin/env python3
"""每日管道的 Python 入口（交易日 15:35 自动执行全链路采集、评估、模仿学习校准、备份与自检）。"""
import os, subprocess, sys, datetime

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENG = os.path.join(BASE, "engine")
LOG = os.path.join(BASE, "data", "daily_pipeline.log")
ENV = {
    **os.environ,
    "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
    "https_proxy": "http://127.0.0.1:PORT",
    "http_proxy": "http://127.0.0.1:PORT",
}

STEPS = [
    ("fetch_m1.py", [], "fetch_m1"),
    ("sync_daily_qfq.py", [], "sync_daily_qfq"),
    ("orderbook_capture.py", ["--tag", "close_snap"], "orderbook"),
    ("pool_archive.py", [], "pool"),
    ("daily_run.py", [], "daily_run"),
    ("rotate_cache.py", [], "rotate"),
    ("evaluate.py", [], "evaluate"),
    ("vs_brother.py", [], "vs_brother"),
    ("essay_verify.py", [], "essay_verify"),
    ("nextday_forecast.py", [], "nextday_forecast"),
    ("shadow_pick.py", [], "shadow_pick"),
    ("weekly_retro.py", [], "weekly_retro"),
    ("imitation_learner.py", [], "imitation"),
    ("today_plan.py", [], "today_plan"),
    ("regime_label.py", [], "regime"),
    ("paper_report.py", [], "paper"),
    ("guards.py", [], "guards"),
    ("check_integrity.py", [], "integrity"),
    ("link_health.py", [], "link"),
    ("ops_status.py", [], "ops"),
]


CRITICAL_DATA = {"fetch_m1", "sync_daily_qfq"}
DEPENDENT_STEPS = {"daily_run", "evaluate", "vs_brother", "essay_verify", "nextday_forecast", "shadow_pick", "weekly_retro", "imitation", "today_plan", "regime", "paper"}


def main():
    with open(LOG, "a") as lg:
        lg.write(f"===== {datetime.datetime.now():%F %T} (py entry v2) =====\n")
    fails = []
    crit_failed = False
    for script, args, label in STEPS:
        if crit_failed and label in DEPENDENT_STEPS:
            with open(LOG, "a") as lg:
                lg.write(f"{label} SKIPPED (upstream data sync failed)\n")
            fails.append(f"{label}(skipped)")
            continue
        r = subprocess.run([sys.executable, script] + args, cwd=ENG, env=ENV, capture_output=True, text=True)
        with open(LOG, "a") as lg:
            lg.write(r.stdout)
            if r.stderr:
                lg.write(r.stderr)
            lg.write(f"{label} {'OK' if r.returncode==0 else 'FAIL'}\n")
        if r.returncode != 0:
            fails.append(label)
            if label in CRITICAL_DATA:
                crit_failed = True

    day = datetime.date.today().isoformat()
    for script, args, label in (("biaoge_fetch.py", [day], "biaoge"),):
        r = subprocess.run([sys.executable, script] + args, cwd=ENG, env=ENV, capture_output=True, text=True)
        with open(LOG, "a") as lg:
            lg.write(r.stdout)
            lg.write(f"{label} {'OK' if r.returncode==0 else 'FAIL'}\n")
        if r.returncode != 0:
            fails.append(label)

    print("fails:", fails if fails else "none")
    if crit_failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
