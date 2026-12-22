"""The laptop app's offline tests: fake microphone, speakers, Gradium and Claude. No keys, no credits, no sound.

    python tests/run_all.py           all of them (about 8 minutes)
    python tests/run_all.py --quick   two of them (about 3 minutes)

Each test prints "ALL OK" at the end when it passes. Logs go to tests/logs/.
test_keys also asks the real Gradium and Anthropic services to refuse two fake keys (no credits are used)."""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "interview-twin-live", "interview_twin_live.py")
LOGS = os.path.join(HERE, "logs")

ALL = [
    ("live, default", ["test_live3.py", APP]),
    ("live, half-duplex laptop", ["test_live3.py", APP, "--half-duplex"]),
    ("live, fast silence prediction", ["test_live3.py", APP, "--fast-vad"]),
    ("live, half-duplex with the real sound check", ["test_live3.py", APP, "--half-duplex", "--real-check"]),
    ("sound check only", ["test_soundcheck_only.py", APP]),
    ("key prompt", ["test_keys.py", os.path.dirname(APP)]),
]
QUICK = {"live, default", "live, half-duplex with the real sound check"}


def main():
    quick = "--quick" in sys.argv
    os.makedirs(LOGS, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    failed = 0
    for name, args in ALL:
        if quick and name not in QUICK:
            continue
        log = os.path.join(LOGS, name.replace(",", "").replace(" ", "_") + ".log")
        start = time.time()
        with open(log, "w", encoding="utf-8") as out:
            try:
                rc = subprocess.run([sys.executable, "-B", "-u"] + args, cwd=HERE, stdout=out,
                                    stderr=subprocess.STDOUT, env=env, timeout=900).returncode
            except subprocess.TimeoutExpired:
                rc = "timed out after 900 s"
        with open(log, encoding="utf-8", errors="replace") as f:
            lines = f.read().strip().splitlines() or [""]
        ok = rc == 0 and lines[-1].strip() == "ALL OK"
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}  ({time.time() - start:.0f} s)", flush=True)
        if not ok:
            print(f"      exit {rc}; last lines of {os.path.relpath(log, os.path.dirname(HERE))}:")
            for line in lines[-12:]:
                print("      " + line[:200])
    print("\nALL TESTS PASSED" if not failed else f"\n{failed} TEST(S) FAILED")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
