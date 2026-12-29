"""Runs Gate Pass on this PC with a pretend Firebase and test people.

python run_local.py         open the app at http://localhost:8080
python run_local.py test    run the tests

The real database is never touched. Everything is forgotten when it stops.
"""
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))


def start_firebase(mode):
    command = [
        "npx.cmd" if os.name == "nt" else "npx", "--yes", "firebase-tools@16.0.1",
        "emulators:exec", "--project", "demo-gatepass", "--only", "auth,firestore",
        f'"{sys.executable}" run_local.py --inside {mode}',
    ]
    # Node then trusts the same certificates as Windows, which the college network needs.
    return subprocess.call(command, cwd=ROOT, env=dict(os.environ, NODE_OPTIONS="--use-system-ca"))


def inside(mode):
    if mode == "test":
        # Each group has its own empty database, so they can run side by side.
        with open(os.path.join(ROOT, "tests", "test_gatepass.py"), encoding="utf-8") as file:
            groups = re.findall(r"^class (\w+)\(GatePassTest\)", file.read(), re.M)

        def run(group):
            return subprocess.run(
                [sys.executable, "-m", "unittest", f"test_gatepass.{group}"],
                cwd=os.path.join(ROOT, "tests"), capture_output=True, text=True,
                env=dict(os.environ, FIRESTORE_DATABASE_ID=group.lower()))
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(run, groups))
        for group, result in zip(groups, results):
            lines = result.stderr.strip().splitlines()
            print(f"{'PASS' if result.returncode == 0 else 'FAIL'}  {group}: {lines[-3]}")
            if result.returncode:
                print(result.stderr)
        return int(any(result.returncode for result in results))
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    import helpers
    from app import app
    from store import get_store
    from datetime import datetime

    helpers.empty_database()
    helpers.add_staff(get_store())
    for email, *_ in helpers.STAFF:
        helpers.google_token(email)
    port = int(os.getenv("PORT", "8080"))
    print(f"\n  Gate Pass is ready: http://localhost:{port}")
    print("  Press Sign in with Google, then choose one of these people:")
    for email, _, role, _ in helpers.STAFF:
        print(f"    {role:<10} {email}")
    print(f"  Started {datetime.now():%H:%M}. Press Ctrl+C to stop.\n", flush=True)
    app.run(host="127.0.0.1", port=port, threaded=True)
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inside"]:
        sys.exit(inside(sys.argv[2]))
    sys.exit(start_firebase("test" if sys.argv[1:] == ["test"] else "app"))
