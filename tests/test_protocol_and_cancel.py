"""End-to-end WebSocket protocol + mock SSE server + cancellation grace tests."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import websockets

HARNESS_ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _MockOpenAIState:
    def __init__(self, slow_mode: bool = False) -> None:
        self.slow_mode = slow_mode
        self.calls = 0


def _make_handler(state: _MockOpenAIState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:  # noqa: ANN002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            state.calls += 1
            turn_n = state.calls

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def send_chunk(obj: dict) -> None:
                data = ("data: " + json.dumps(obj) + "\n\n").encode("utf-8")
                self.wfile.write(data)
                self.wfile.flush()

            if state.slow_mode:
                send_chunk({
                    "id": "c1",
                    "choices": [{"index": 0, "delta": {"content": "Partial progress before cancel..."}, "finish_reason": None}],
                })
                # Sleep slowly while streaming until client closes or timeout hits
                for _ in range(40):
                    try:
                        time.sleep(0.25)
                        send_chunk({
                            "id": "c1",
                            "choices": [{"index": 0, "delta": {"content": "."}, "finish_reason": None}],
                        })
                    except Exception:
                        return
                return

            if turn_n == 1:
                # Worker requests bash exec
                send_chunk({
                    "id": "c1",
                    "choices": [{
                        "index": 0,
                        "delta": {
                            "tool_calls": [{
                                "index": 0,
                                "id": "call_bash_1",
                                "type": "function",
                                "function": {"name": "bash", "arguments": json.dumps({"command": "echo OK_RESULT"})},
                            }],
                        },
                        "finish_reason": None,
                    }],
                })
                send_chunk({
                    "id": "c1",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 18, "prompt_tokens_details": {"cached_tokens": 40}},
                })
            elif turn_n == 2:
                # Worker completes with final summary -> triggers L1/L2 (L2 below since PE=l1 or enabled)
                send_chunk({
                    "id": "c2",
                    "choices": [{"index": 0, "delta": {"content": "Completed engineering analysis OK."}, "finish_reason": None}],
                })
                send_chunk({
                    "id": "c2",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 200, "completion_tokens": 24, "prompt_tokens_details": {"cached_tokens": 100}},
                })
            else:
                # PE Reviewer approves with PASS
                send_chunk({
                    "id": "c3",
                    "choices": [{"index": 0, "delta": {"content": "PASS\nAll deliverables verified."}, "finish_reason": None}],
                })
                send_chunk({
                    "id": "c3",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 150, "completion_tokens": 10},
                })
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    return Handler


class TestProtocolAndCancel(unittest.TestCase):
    def _wait_port(self, port: int, timeout: float = 10.0) -> None:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                    return
            except OSError:
                time.sleep(0.1)
        raise TimeoutError(f"serve.py failed to listen on {port}")

    def test_end_to_end_task_and_cancel_grace(self) -> None:
        async def _run_happy() -> tuple[dict, list[dict]]:
            mock_state = _MockOpenAIState(slow_mode=False)
            mock_port = _free_port()
            srv = ThreadingHTTPServer(("127.0.0.1", mock_port), _make_handler(mock_state))
            threading.Thread(target=srv.serve_forever, daemon=True).start()

            ws_port = _free_port()
            env = dict(os.environ)
            env.update({
                "PORT": str(ws_port),
                "MODEL_NAME": "google-cloud/gemini-4-neon",
                "MODEL_BASE_URL": f"http://127.0.0.1:{mock_port}/v1",
                "MODEL_API_KEY": "test-key",
                "PLE_ENABLE_MANIFEST": "0",
                "PLE_ENABLE_SANDBOX": "0",
                "PLE_ENABLE_PE_GATE": "1",
            })
            proc = subprocess.Popen(
                [sys.executable, str(HARNESS_ROOT / "serve.py")],
                cwd=str(HARNESS_ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                self._wait_port(ws_port)
                events: list[dict] = []
                done_msg: dict = {}
                async with websockets.connect(f"ws://127.0.0.1:{ws_port}", max_size=16 * 1024 * 1024) as ws:
                    await ws.send(json.dumps({
                        "type": "task",
                        "protocol": 1,
                        "session": "sess1",
                        "instruction": "Verify output OK.",
                        "workdir": "/tmp",
                        "limits": {"agent_timeout_sec": 3600, "exec_timeout_sec": 600, "max_output_bytes": 100000, "max_write_bytes": 10000000},
                        "mcp_servers": [],
                    }))
                    while True:
                        raw = await asyncio.wait_for(ws.recv(), timeout=15.0)
                        msg = json.loads(raw)
                        events.append(msg)
                        mtype = msg.get("type")
                        if mtype == "exec":
                            out = "{}" if "_SNAPSHOT" in msg.get("command", "") else "OK_RESULT\n"
                            await ws.send(json.dumps({
                                "type": "result",
                                "id": msg["id"],
                                "ok": True,
                                "exit_code": 0,
                                "output": out,
                                "truncated": False,
                                "timed_out": False,
                            }))
                        elif mtype in ("done", "error"):
                            done_msg = msg
                            break
                return done_msg, events
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()
                srv.shutdown()
                srv.server_close()

        done_msg, events = asyncio.run(_run_happy())
        self.assertEqual(done_msg.get("type"), "done")
        self.assertIn("Completed engineering analysis OK.", done_msg.get("final_message", ""))
        usages = [e for e in events if e.get("type") == "usage"]
        self.assertGreaterEqual(len(usages), 2)
        self.assertTrue(all(u["model"] == "google-cloud/gemini-4-neon" for u in usages))
        logs = [e.get("text", "") for e in events if e.get("type") == "log"]
        self.assertTrue(any("[TELEM] start " in l for l in logs))
        self.assertTrue(any("[TELEM] end reason=completed" in l for l in logs))

    def test_cancel_returns_single_done_within_grace(self) -> None:
        async def _run_cancel() -> tuple[list[dict], float]:
            mock_state = _MockOpenAIState(slow_mode=True)
            mock_port = _free_port()
            srv = ThreadingHTTPServer(("127.0.0.1", mock_port), _make_handler(mock_state))
            threading.Thread(target=srv.serve_forever, daemon=True).start()

            ws_port = _free_port()
            env = dict(os.environ)
            env.update({
                "PORT": str(ws_port),
                "MODEL_NAME": "google-cloud/gemini-4-neon",
                "MODEL_BASE_URL": f"http://127.0.0.1:{mock_port}/v1",
                "MODEL_API_KEY": "test-key",
                "PLE_ENABLE_MANIFEST": "0",
                "PLE_ENABLE_SANDBOX": "0",
            })
            proc = subprocess.Popen(
                [sys.executable, str(HARNESS_ROOT / "serve.py")],
                cwd=str(HARNESS_ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                self._wait_port(ws_port)
                done_frames: list[dict] = []
                async with websockets.connect(f"ws://127.0.0.1:{ws_port}", max_size=16 * 1024 * 1024) as ws:
                    await ws.send(json.dumps({
                        "type": "task",
                        "protocol": 1,
                        "session": "cancel1",
                        "instruction": "Slow task",
                        "workdir": "/tmp",
                        "limits": {"agent_timeout_sec": 600, "exec_timeout_sec": 600, "max_output_bytes": 100000, "max_write_bytes": 10000000},
                        "mcp_servers": [],
                    }))
                    await asyncio.sleep(0.8)
                    t_cancel = time.monotonic()
                    await ws.send(json.dumps({"type": "cancel"}))
                    while True:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=6.0)
                        except websockets.ConnectionClosed:
                            break
                        msg = json.loads(raw)
                        if msg.get("type") == "done":
                            done_frames.append(msg)
                            break
                    elapsed = time.monotonic() - t_cancel
                return done_frames, elapsed
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()
                srv.shutdown()
                srv.server_close()

        done_frames, elapsed = asyncio.run(_run_cancel())
        self.assertEqual(len(done_frames), 1)
        self.assertLess(elapsed, 4.5)
        self.assertIn("Partial progress before cancel", done_frames[0].get("final_message", ""))


if __name__ == "__main__":
    unittest.main()
