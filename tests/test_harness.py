"""Offline tests for harness.py.

These tests never call a model, the network, or the real `pi` CLI. Each test
drives the real protocol path, `taskbridge._session` -> `harness.solve` ->
`taskbridge.run_process`, against an in-memory evaluator WebSocket, with
`harness.PI` pointing at `tests/fake_pi.py`, which prints scripted synthetic
Pi output. The tests check what the evaluator would see: the `done`, `error`,
`log` and `usage` frames, and whether the subprocess is still running.

Linux only (process groups and /proc). Run from the my-harness directory:

    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from typing import Any, Callable
from unittest import mock

TESTS = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))

import harness  # noqa: E402
import taskbridge  # noqa: E402

CLOSE = object()

TASK = {
    "type": "task",
    "protocol": 1,
    "session": "offline-test",
    "instruction": "Write /app/report.md summarizing the beam check.",
    "workdir": "/app",
    "limits": {
        "agent_timeout_sec": None,
        "exec_timeout_sec": 600,
        "max_output_bytes": 100000,
        "max_write_bytes": 10000000,
    },
    "mcp_servers": [],
}


class FakeWebSocket:
    """The evaluator's end of the connection, held in memory."""

    def __init__(self, task: dict[str, Any]):
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        self.incoming.put_nowait(json.dumps(task))
        self.sent: list[dict[str, Any]] = []
        self.on_send: Callable[[dict[str, Any]], None] | None = None

    async def recv(self) -> str:
        return await self.incoming.get()

    def __aiter__(self) -> FakeWebSocket:
        return self

    async def __anext__(self) -> str:
        item = await self.incoming.get()
        if item is CLOSE:
            raise StopAsyncIteration
        return item

    async def send(self, frame: str) -> None:
        message = json.loads(frame)
        self.sent.append(message)
        if self.on_send:
            self.on_send(message)

    def push(self, message: dict[str, Any]) -> None:
        self.incoming.put_nowait(json.dumps(message))

    def of_type(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.sent if m.get("type") == kind]

    def terminal(self) -> list[dict[str, Any]]:
        return [m for m in self.sent if m.get("type") in ("done", "error")]

    def logs(self) -> str:
        return "\n".join(m["text"] for m in self.of_type("log"))


def assistant(*blocks: Any, stop: str = "stop", **extra: Any) -> dict:
    """A Pi `message_end` event for an assistant message.

    String blocks become text blocks; dicts are used as given.
    """
    content = [
        {"type": "text", "text": b} if isinstance(b, str) else b
        for b in blocks
    ]
    return {
        "type": "message_end",
        "message": {
            "role": "assistant",
            "content": content,
            "stopReason": stop,
            "usage": {"input": 10, "output": 5, "cacheRead": 0},
            **extra,
        },
    }


def message(role: str, text: str) -> dict:
    return {
        "type": "message_end",
        "message": {"role": role, "content": [{"type": "text", "text": text}]},
    }


def process_gone(pid: int) -> bool:
    """True once `pid` has exited (no /proc entry, or only a zombie)."""
    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return True
    return stat.rsplit(")", 1)[1].split()[0] == "Z"


@unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux")
class HarnessTestCase(unittest.IsolatedAsyncioTestCase):
    """Runs harness.solve under taskbridge's session handler with a fake Pi."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="harness-test-")
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.script = self.tmp / "script.json"
        self.record_path = self.tmp / "record.json"

        pi = self.tmp / "pi"
        pi.write_text(
            "#!/bin/sh\n"
            f'exec "{sys.executable}" "{TESTS / "fake_pi.py"}" "$@"\n'
        )
        pi.chmod(0o755)

        patches = [
            mock.patch.object(harness, "PI", str(pi)),
            mock.patch.dict(
                os.environ,
                {
                    "HOME": str(self.tmp),
                    "MODEL_NAME": "offline-test-model",
                    # Never contacted: the fake Pi makes no requests.
                    "ANTHROPIC_BASE_URL": "http://127.0.0.1:9",
                    "ANTHROPIC_API_KEY": "unused",
                    "FAKE_PI_SCRIPT": str(self.script),
                    "FAKE_PI_RECORD": str(self.record_path),
                },
            ),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("GOOGLE_GEMINI_BASE_URL", None)

    def record(self) -> dict[str, Any]:
        return json.loads(self.record_path.read_text())

    async def wait_until(
        self, condition: Callable[[], Any], timeout: float = 15
    ) -> None:
        end = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > end:
                self.fail("timed out waiting for the fake Pi")
            await asyncio.sleep(0.05)

    async def run_task(
        self,
        steps: list[dict[str, Any]],
        during: Callable[[FakeWebSocket], Any] | None = None,
        timeout: float = 30,
    ) -> FakeWebSocket:
        """Serves one task end to end and returns the evaluator's view."""
        self.script.write_text(json.dumps(steps))
        ws = FakeWebSocket(TASK)
        session = asyncio.create_task(taskbridge._session(ws, harness.solve))
        if during:
            await during(ws)
        await asyncio.wait_for(session, timeout)
        return ws

    def assert_single_terminal(self, ws: FakeWebSocket, kind: str) -> dict:
        terminal = ws.terminal()
        self.assertEqual(
            [m["type"] for m in terminal], [kind], f"frames: {ws.sent}"
        )
        return terminal[0]


class RunOnLineTest(unittest.IsolatedAsyncioTestCase):
    """Run.on_line on its own: lines that are not JSON objects."""

    async def test_non_object_lines_are_ignored(self):
        ws = FakeWebSocket(TASK)
        session = taskbridge.Session(ws, TASK)
        run = harness.Run(session, "offline-test-model")

        for line in [
            b"",
            b"Loading extensions...",
            b'{"type": "message_end", "message": {',
            b"[1, 2, 3]",
            b'"a string"',
            b"42",
            b"null",
            b"\xff\xfe\x00 not utf-8",
        ]:
            await run.on_line(line)  # must not raise

        self.assertEqual(run.replies, 0)
        self.assertEqual(session.final_message, "")
        self.assertEqual(ws.sent, [])

        await run.on_line(json.dumps(assistant("Still listening.")).encode())
        self.assertEqual(run.replies, 1)
        self.assertEqual(session.final_message, "Still listening.")


class MalformedOutputTest(HarnessTestCase):

    async def test_malformed_output_does_not_stop_later_events(self):
        ws = await self.run_task([
            {"out": "Pi 1.1.0 starting (not JSON)"},
            {"out": ""},
            {"out": '{"type": "message_end", "message": {"role": '},
            {"out": "[1, 2]"},
            {"out": "null"},
            {"out_b64": "//4AYmFkIHV0Zi04"},  # invalid UTF-8
            # JSON objects with the wrong shapes
            {"event": {"type": "message_end", "message": "not an object"}},
            {"event": {"type": "message_end",
                       "message": {"role": "assistant", "content": "str"}}},
            {"event": {"type": "message_end",
                       "message": {"role": "assistant", "content": [None, 5]}}},
            {"event": {"type": "message_end",
                       "message": {"role": "assistant",
                                   "content": [{"type": "text", "text": None}]}}},
            {"event": {"type": "message_end",
                       "message": {"role": "assistant",
                                   "content": [{"type": "text", "text": "x"}],
                                   "usage": {"input": None}}}},
            {"event": {"type": "tool_execution_start", "toolName": None}},
            {"err": "warning: something odd on stderr"},
            # well-formed events after all of that
            {"event": {"type": "tool_execution_start", "toolName": "write",
                       "args": {"path": "/app/report.md"}}},
            {"event": assistant(
                "Wrote /app/report.md.",
                usage={"input": 100, "output": 7, "cacheRead": 40},
            )},
            {"exit": 0},
        ])

        done = self.assert_single_terminal(ws, "done")
        self.assertEqual(done["final_message"], "Wrote /app/report.md.")
        self.assertIn('pi: write {"path": "/app/report.md"}', ws.logs())
        self.assertIn("warning: something odd on stderr", ws.logs())
        self.assertIn(
            {"type": "usage", "model": "offline-test-model",
             "input_tokens": 140, "output_tokens": 7,
             "cache_read_tokens": 40},
            ws.of_type("usage"),
        )


class NoAssistantResponseTest(HarnessTestCase):

    async def test_exit_without_assistant_reply_reports_error(self):
        ws = await self.run_task([
            {"event": message("user", "USER PROMPT TEXT")},
            {"event": message("toolResult", "TOOL RESULT TEXT")},
            {"err": "fatal: could not load the model"},
            {"exit": 3},
        ])

        error = self.assert_single_terminal(ws, "error")
        self.assertIn("pi exited with 3", error["message"])
        self.assertIn("could not load the model", error["message"])
        self.assertNotIn("USER PROMPT TEXT", json.dumps(ws.sent))
        self.assertNotIn("TOOL RESULT TEXT", json.dumps(ws.sent))

    async def test_silent_exit_reports_error(self):
        ws = await self.run_task([{"exit": 0}])

        error = self.assert_single_terminal(ws, "error")
        self.assertIn("pi exited with 0 before the model answered",
                      error["message"])

    async def test_only_model_errors_reports_error(self):
        # Every model call failed, so the model never answered. The task
        # should end with `error` (not started), not a placeholder `done`.
        ws = await self.run_task([
            {"event": assistant(stop="error",
                                errorMessage="400 invalid request")},
            {"exit": 1},
        ])

        error = self.assert_single_terminal(ws, "error")
        self.assertIn("before the model answered", error["message"])
        self.assertIn("model error: 400 invalid request", ws.logs())


class FinalMessageTest(HarnessTestCase):

    async def test_latest_nonempty_assistant_text_is_final_message(self):
        ws = await self.run_task([
            {"event": assistant("First look: reading the inputs.")},
            {"event": {"type": "tool_execution_start", "toolName": "bash",
                       "args": {"command": "ls"}}},
            {"event": message("toolResult", "TOOL RESULT TEXT")},
            {"event": assistant(
                "\n  Wrote /app/report.md.",
                {"type": "toolCall", "name": "read", "arguments": {}},
                "Peak load: 12.5 kN.  \n",
            )},
            {"event": message("user", "LATER USER TEXT")},
            # later assistant messages without usable text
            {"event": assistant({"type": "thinking", "thinking": "hmm"})},
            {"event": assistant("   \n\t ")},
            {"event": assistant()},
            {"event": assistant(stop="error", errorMessage="overloaded")},
            {"exit": 0},
        ])

        done = self.assert_single_terminal(ws, "done")
        self.assertEqual(
            done["final_message"],
            "Wrote /app/report.md.\nPeak load: 12.5 kN.",
        )
        self.assertEqual(self.record()["stdin"], TASK["instruction"])

    async def test_final_message_kept_when_pi_exits_nonzero(self):
        ws = await self.run_task([
            {"event": assistant("Wrote /app/report.md.")},
            {"err": "pi crashed while shutting down"},
            {"exit": 1},
        ])

        done = self.assert_single_terminal(ws, "done")
        self.assertEqual(done["final_message"], "Wrote /app/report.md.")


class CancellationTest(HarnessTestCase):
    """The evaluator sends `cancel` and closes the socket 10 s later.

    docs/protocol.md section 4: on `cancel`, stop work and send `done` with
    the best summary so far within those 10 seconds.
    """

    async def cancel_during(self, steps, ready):
        times: dict[str, Any] = {}

        def on_send(msg):
            if msg.get("type") in ("done", "error"):
                times["terminal"] = time.monotonic()
                times["pi_gone"] = process_gone(self.record()["pid"])

        async def during(ws):
            ws.on_send = on_send
            await self.wait_until(lambda: ready(ws))
            times["cancel"] = time.monotonic()
            ws.push({"type": "cancel", "reason": "timeout"})

        ws = await self.run_task(steps, during)
        return ws, times

    async def test_cancel_stops_pi_and_sends_latest_answer(self):
        ws, times = await self.cancel_during(
            [
                {"event": assistant("Draft: wrote /app/report.md.")},
                {"spawn_child": True},
                {"sleep": 300},
            ],
            ready=lambda ws: ws.of_type("usage")
            and "child_pid" in self.record(),
        )

        done = self.assert_single_terminal(ws, "done")
        self.assertEqual(done["final_message"], "Draft: wrote /app/report.md.")
        self.assertLess(times["terminal"] - times["cancel"], 10)
        self.assertTrue(times["pi_gone"], "pi still ran when done was sent")
        child = self.record()["child_pid"]
        await self.wait_until(lambda: process_gone(child), timeout=5)

    async def test_cancel_before_any_answer_still_sends_done(self):
        ws, times = await self.cancel_during(
            [{"sleep": 300}],
            ready=lambda ws: self.record_path.exists(),
        )

        done = self.assert_single_terminal(ws, "done")
        self.assertEqual(done["final_message"], "(stopped: time is up)")
        self.assertLess(times["terminal"] - times["cancel"], 10)
        self.assertTrue(times["pi_gone"], "pi still ran when done was sent")

    async def test_cancel_kills_pi_that_ignores_sigterm(self):
        ws, times = await self.cancel_during(
            [
                {"ignore_sigterm": True},
                {"event": assistant("Draft: wrote /app/report.md.")},
                {"sleep": 300},
            ],
            ready=lambda ws: ws.of_type("usage"),
        )

        done = self.assert_single_terminal(ws, "done")
        self.assertEqual(done["final_message"], "Draft: wrote /app/report.md.")
        self.assertLess(times["terminal"] - times["cancel"], 10)
        self.assertTrue(times["pi_gone"], "pi still ran when done was sent")


if __name__ == "__main__":
    unittest.main()
