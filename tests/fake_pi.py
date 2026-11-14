"""A stand-in for the `pi` CLI used by the offline tests.

It never contacts a model. `--list-models` prints nothing (the model is
"unknown"). Any other invocation records its argv, stdin and pid to
`$FAKE_PI_RECORD`, then plays the steps in the JSON file `$FAKE_PI_SCRIPT`:

    {"out": "text"}           write a raw line to stdout
    {"out_b64": "..."}        write raw bytes (plus a newline) to stdout
    {"event": {...}}          write a JSON event line to stdout
    {"err": "text"}           write a line to stderr
    {"ignore_sigterm": true}  ignore SIGTERM from here on
    {"spawn_child": true}     start a sleeping child in the same process group
    {"sleep": seconds}
    {"exit": code}
"""

import base64
import json
import os
import signal
import subprocess
import sys
import time


def main() -> int:
    if "--list-models" in sys.argv:
        return 0

    record = {
        "argv": sys.argv[1:],
        "stdin": sys.stdin.read(),
        "pid": os.getpid(),
    }

    def save() -> None:
        path = os.environ["FAKE_PI_RECORD"]
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        os.replace(path + ".tmp", path)

    with open(os.environ["FAKE_PI_SCRIPT"], encoding="utf-8") as fh:
        steps = json.load(fh)

    save()
    out = sys.stdout.buffer
    for step in steps:
        if "out" in step:
            out.write(step["out"].encode() + b"\n")
            out.flush()
        elif "out_b64" in step:
            out.write(base64.b64decode(step["out_b64"]) + b"\n")
            out.flush()
        elif "event" in step:
            out.write(json.dumps(step["event"]).encode() + b"\n")
            out.flush()
        elif "err" in step:
            sys.stderr.write(step["err"] + "\n")
            sys.stderr.flush()
        elif step.get("ignore_sigterm"):
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        elif step.get("spawn_child"):
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(300)"]
            )
            record["child_pid"] = child.pid
            save()
        elif "sleep" in step:
            time.sleep(step["sleep"])
        elif "exit" in step:
            return step["exit"]
    return 0


if __name__ == "__main__":
    sys.exit(main())
