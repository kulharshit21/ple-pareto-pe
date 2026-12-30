"""Tests for multi-provider kwargs, SSE delta merging, Responses API, 400 remedy, and compaction."""

from __future__ import annotations

import asyncio
import json
import sys
import types
import unittest
from pathlib import Path

HARNESS_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HARNESS_ROOT))

import harness  # noqa: E402


class _FakeSession:
    def __init__(self, instruction: str = "Test task", workdir: str = "/tmp", time_sec: float | None = 3600.0) -> None:
        self.instruction = instruction
        self.workdir = workdir
        self.limits = {"agent_timeout_sec": time_sec, "exec_timeout_sec": 600, "max_output_bytes": 100000, "max_write_bytes": 10000000}
        self.mcp_servers = []
        self.final_message = ""
        self._rem = time_sec
        self.logs: list[str] = []
        self.usages: list[tuple[str, int, int, int]] = []

    def time_left(self) -> float | None:
        return self._rem

    async def log(self, text: str) -> None:
        self.logs.append(text)

    async def usage(self, model: str, input_tokens: int = 0, output_tokens: int = 0, cache_read_tokens: int = 0) -> None:
        self.usages.append((model, input_tokens, output_tokens, cache_read_tokens))


class _BadRequestError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class _FakeStreamAPIError(harness.openai.APIError):
    def __init__(self, message: str) -> None:
        Exception.__init__(self, message)
        self.message = message
        self.body = None
        self.code = None
        self.param = None
        self.type = None


class TestLLMAndCompaction(unittest.TestCase):
    def test_model_parameter_constraints(self) -> None:
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "usr"}]

        # Gemini 4: omit reasoning_effort on DEFAULT so Stage 2 runs native xhigh (no HTTP 400 risk);
        # honor explicit overrides ('medium'/'high'), <= 65536 tokens, never thinkingBudget.
        g_kw = harness.build_chat_kwargs("google-cloud/gemini-4-neon", msgs, None, enable_cache=True)
        self.assertNotIn("reasoning_effort", g_kw)
        self.assertEqual(g_kw["max_completion_tokens"], 65536)
        self.assertNotIn("thinkingBudget", g_kw)
        self.assertNotIn("temperature", g_kw)
        g_ovr = harness.build_chat_kwargs(
            "google-cloud/gemini-4-hydrogen", msgs, None, enable_cache=True, effort_override="medium"
        )
        self.assertEqual(g_ovr["reasoning_effort"], "medium")
        g3_kw = harness.build_chat_kwargs("google-cloud/gemini-3.8-flash", msgs, None, enable_cache=True)
        self.assertEqual(g3_kw["reasoning_effort"], "high")

        # Claude Opus 5.5: max_tokens=32000, no temperature/top_p/top_k/budget_tokens, cache breakpoints set
        c_kw = harness.build_chat_kwargs(
            "google-cloud/claude-opus-5-5",
            msgs,
            harness.BASE_TOOLS,
            enable_cache=True,
        )
        self.assertEqual(c_kw["max_tokens"], 32000)
        self.assertEqual(c_kw["reasoning_effort"], "max")
        self.assertEqual(c_kw["tool_choice"], "auto")
        for forbidden in ("temperature", "top_p", "top_k", "budget_tokens", "thinking"):
            self.assertNotIn(forbidden, c_kw)
        self.assertEqual(c_kw["messages"][0]["content"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(c_kw["messages"][1]["content"][0]["cache_control"], {"type": "ephemeral"})

        # Cache disabled check & vision capability gating
        nc_kw = harness.build_chat_kwargs("google-cloud/claude-opus-5-5", msgs, None, enable_cache=False)
        self.assertIsInstance(nc_kw["messages"][0]["content"], str)
        self.assertFalse(harness.is_vision_capable("openai-compatible/qwen3-8b-awq"))
        self.assertTrue(harness.is_vision_capable("openai-compatible/qwen/qwen3-vl-8b"))
        self.assertTrue(harness.is_vision_capable("openai-compatible/nvidia/nemotron-3.5-super-vl-120b-a12b"))

    def test_sse_delta_accumulator_thinking_and_gemini_extra(self) -> None:
        acc = harness._DeltaAccumulator()
        c1 = types.SimpleNamespace(
            usage=None,
            choices=[types.SimpleNamespace(
                finish_reason=None,
                delta=types.SimpleNamespace(
                    content="Check ",
                    reasoning_content="step 1",
                    model_extra={
                        "extra_content": {"google": {"thought_signature": "sig_g"}},
                        "thinking_blocks": [{"index": 0, "type": "thinking", "thinking": "abc", "signature": "sig_c"}],
                    },
                    tool_calls=[types.SimpleNamespace(
                        index=0,
                        id="tc_1",
                        model_extra={"extra_content": {"sig": "tc_sig"}},
                        function=types.SimpleNamespace(name="ba", arguments='{"com', model_extra={"thought": "x"}),
                    )],
                ),
            )],
        )
        c2 = types.SimpleNamespace(
            usage=types.SimpleNamespace(prompt_tokens=90, completion_tokens=15, prompt_tokens_details=types.SimpleNamespace(cached_tokens=30)),
            choices=[types.SimpleNamespace(
                finish_reason="tool_calls",
                delta=types.SimpleNamespace(
                    content="done",
                    reasoning_content="",
                    model_extra={},
                    tool_calls=[types.SimpleNamespace(
                        index=0,
                        id=None,
                        model_extra={},
                        function=types.SimpleNamespace(name="sh", arguments='mand":"ls"}', model_extra={}),
                    )],
                ),
            )],
        )
        acc.feed(c1)
        acc.feed(c2)
        rep = acc.build()
        msg = rep.to_assistant_message()
        self.assertEqual(msg["content"], "Check done")
        self.assertEqual(msg["tool_calls"][0]["function"]["name"], "bash")
        self.assertEqual(msg["tool_calls"][0]["function"]["arguments"], '{"command":"ls"}')
        self.assertEqual(msg["tool_calls"][0]["extra_content"], {"sig": "tc_sig"})
        self.assertNotIn("extra_fields", msg["tool_calls"][0]["function"])
        self.assertEqual(msg["thinking_blocks"][0]["signature"], "sig_c")
        self.assertEqual(rep.cache_read_tokens, 30)

        # Gemini-3 / Gemini-4 SSE parallel tool_calls: index=None with distinct call IDs and tc[0] thought_signature
        acc_g = harness._DeltaAccumulator()
        g_ch0 = types.SimpleNamespace(
            usage=None,
            choices=[types.SimpleNamespace(
                finish_reason=None,
                delta=types.SimpleNamespace(
                    content=None,
                    reasoning_content="",
                    model_extra={},
                    tool_calls=[types.SimpleNamespace(
                        index=None,
                        id="call_g1",
                        model_extra={"extra_content": {"google": {"thought_signature": "sig_g4"}}},
                        function=types.SimpleNamespace(name="read_file", arguments='{"path":"a.txt"}', model_extra={}),
                    )],
                ),
            )],
        )
        g_ch1 = types.SimpleNamespace(
            usage=types.SimpleNamespace(prompt_tokens=120, completion_tokens=20),
            choices=[types.SimpleNamespace(
                finish_reason="tool_calls",
                delta=types.SimpleNamespace(
                    content=None,
                    reasoning_content="",
                    model_extra={},
                    tool_calls=[types.SimpleNamespace(
                        index=None,
                        id="call_g2",
                        model_extra={},
                        function=types.SimpleNamespace(name="bash", arguments='{"command":"ls"}', model_extra={}),
                    )],
                ),
            )],
        )
        acc_g.feed(g_ch0)
        acc_g.feed(g_ch1)
        g_msg = acc_g.build().to_assistant_message()
        self.assertEqual(len(g_msg["tool_calls"]), 2)
        self.assertEqual(g_msg["tool_calls"][0]["id"], "call_g1")
        self.assertEqual(g_msg["tool_calls"][0]["function"]["name"], "read_file")
        self.assertEqual(g_msg["tool_calls"][0]["extra_content"], {"google": {"thought_signature": "sig_g4"}})
        self.assertEqual(g_msg["tool_calls"][1]["id"], "call_g2")
        self.assertEqual(g_msg["tool_calls"][1]["function"]["name"], "bash")
        self.assertEqual(g_msg["tool_calls"][1]["function"]["arguments"], '{"command":"ls"}')

        # Standard OpenAI adapters sending two distinct calls in one chunk OR switching id on index=0
        acc_idx0 = harness._DeltaAccumulator()
        acc_idx0.feed(types.SimpleNamespace(
            usage=None,
            choices=[types.SimpleNamespace(
                finish_reason=None,
                delta=types.SimpleNamespace(
                    content=None,
                    reasoning_content="",
                    model_extra={},
                    tool_calls=[
                        types.SimpleNamespace(index=0, id="c_a", model_extra={}, function=types.SimpleNamespace(name="read_file", arguments='{"path":"x"}', model_extra={})),
                        types.SimpleNamespace(index=0, id="c_b", model_extra={}, function=types.SimpleNamespace(name="bash", arguments='{"command":"id"}', model_extra={})),
                    ],
                ),
            )],
        ))
        idx0_calls = acc_idx0.build().tool_calls
        self.assertEqual([c["function"]["name"] for c in idx0_calls], ["read_file", "bash"])

    def test_signed_thinking_blocks_filter(self) -> None:
        filtered = harness.signed_thinking_blocks([
            {"type": "thinking", "thinking": "unsigned"},
            {"type": "thinking", "thinking": "signed", "signature": "sig123"},
        ])
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["signature"], "sig123")

    def test_compaction_preserves_tool_pairs_and_excludes_b64_tokens(self) -> None:
        img_msg = {
            "role": "user",
            "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + ("A" * 2_000_000)}}],
        }
        tok = harness.estimate_message_tokens(img_msg)
        self.assertLess(tok, 2000)

        msgs = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "u"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "1", "content": "r1"},
            {"role": "assistant", "content": "mid"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "2", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "2", "content": "r2"},
            {"role": "assistant", "content": "tail"},
        ]
        cut = harness.find_safe_compact_cut(msgs, keep_recent=3)
        # Keep_recent=3 -> target=5 which is assistant(tool_calls id='2'), safe non-orphan cut
        self.assertNotEqual(msgs[cut].get("role"), "tool")

    def test_remedy_image_rejection_and_responses_fallback(self) -> None:
        async def _run() -> None:
            sess = _FakeSession()
            cfg = harness.HarnessConfig(
                model="openai/gpt-5",
                base_url="http://mock/v1",
                api_key="k",
                enable_manifest=False,
                enable_ledger=True,
                enable_vision=True,
                enable_sandbox=False,
                enable_pe_mode="0",
                enable_cache=True,
                max_pe_reviews=1,
                max_l1_retries=2,
                pe_max_turns=4,
                tool_result_chars=30000,
                keep_recent_results=12,
                max_images=3,
                finish_margin_sec=180,
                pe_cutoff_sec=600,
            )

            async def _resp_stream():
                yield types.SimpleNamespace(type="response.output_text.delta", delta="Via responses ")
                yield types.SimpleNamespace(type="response.output_item.added", item=types.SimpleNamespace(type="function_call", id="fc_9", call_id="call_9", name="bash"))
                yield types.SimpleNamespace(type="response.function_call_arguments.delta", item_id="fc_9", delta='{"command":"pwd"}')
                yield types.SimpleNamespace(type="response.completed", response=types.SimpleNamespace(usage=types.SimpleNamespace(input_tokens=50, output_tokens=12)))

            async def _resp_create(**kwargs):
                return _resp_stream()

            calls = {"n": 0}

            async def _chat_create(**kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise _BadRequestError(400, "image_url not supported by endpoint")
                raise _BadRequestError(400, "Please use the Responses API instead of chat completions")

            fake_client = types.SimpleNamespace(
                chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_chat_create)),
                responses=types.SimpleNamespace(create=_resp_create),
                close=lambda: asyncio.sleep(0),
            )
            agent = harness.EngineeringAgent(sess, cfg, client=fake_client)
            agent.ledger.handle({"action": "record", "parameter": "Voltage", "value": "480", "unit": "V"})

            msgs = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": [{"type": "text", "text": "see img"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA==", "detail": "high"}}]},
            ]
            rep = await agent.complete(msgs, tools=None, role_label="worker")
            self.assertTrue(agent.vision_runtime_disabled)
            self.assertTrue(agent.use_responses_api)
            self.assertEqual(rep.content, "Via responses ")
            self.assertEqual(rep.tool_calls[0]["id"], "call_9")
            self.assertEqual(rep.tool_calls[0]["function"]["arguments"], '{"command":"pwd"}')

            # Streamed APIError with status_code=None (e.g. NIM multimodal disabled) still triggers remedy()
            self.assertFalse(harness.is_vision_capable("nvidia/nemotron-3-ultra-550b-a55b"))
            stream_calls = {"n": 0}

            async def _stream_ok(**kwargs):
                stream_calls["n"] += 1
                if stream_calls["n"] == 1:
                    raise _FakeStreamAPIError(
                        "Received multimodal data but multimodal processing is not enabled",
                    )

                async def _ok_chunks():
                    yield types.SimpleNamespace(
                        usage=types.SimpleNamespace(prompt_tokens=10, completion_tokens=2),
                        choices=[types.SimpleNamespace(finish_reason="stop", delta=types.SimpleNamespace(content="recovered", reasoning_content="", model_extra={}, tool_calls=[]))],
                    )

                return _ok_chunks()

            stream_agent = harness.EngineeringAgent(
                sess,
                harness.HarnessConfig(**{**cfg.__dict__, "model": "nvidia/custom-stream-text"}),
                client=types.SimpleNamespace(
                    chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_stream_ok)),
                    responses=types.SimpleNamespace(create=_resp_create),
                    close=lambda: asyncio.sleep(0),
                ),
            )
            stream_agent.use_responses_api = False
            smsgs = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": [{"type": "text", "text": "see"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]},
            ]
            srep = await stream_agent.complete(smsgs, tools=None, role_label="worker")
            self.assertTrue(stream_agent.vision_runtime_disabled)
            self.assertEqual(srep.content, "recovered")

            # 422 content-safety image screening strips attached images & completes cleanly
            calls_422 = {"n": 0}

            async def _chat_422(**kwargs):
                calls_422["n"] += 1
                if calls_422["n"] == 1:
                    raise _BadRequestError(422, "input rejected by content safety screening")

                async def _ok_chunks():
                    yield types.SimpleNamespace(
                        usage=types.SimpleNamespace(prompt_tokens=12, completion_tokens=3),
                        choices=[types.SimpleNamespace(finish_reason="stop", delta=types.SimpleNamespace(content="safe_ok", reasoning_content="", model_extra={}, tool_calls=[]))],
                    )

                return _ok_chunks()

            safety_agent = harness.EngineeringAgent(
                sess,
                harness.HarnessConfig(**{**cfg.__dict__, "model": "qwen/qwen4-35b-a3b"}),
                client=types.SimpleNamespace(
                    chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_chat_422)),
                    responses=types.SimpleNamespace(create=_resp_create),
                    close=lambda: asyncio.sleep(0),
                ),
            )
            safety_agent.use_responses_api = False
            s422_msgs = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": [{"type": "text", "text": "inspect"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]},
            ]
            rep422 = await safety_agent.complete(s422_msgs, tools=None, role_label="worker")
            self.assertTrue(safety_agent.vision_runtime_disabled)
            self.assertEqual(rep422.content, "safe_ok")

            # Compact preserves ledger dump & honors exact last_real_tokens tracker
            long_msgs = list(msgs) + [
                {"role": "assistant", "content": "turn1"},
                {"role": "user", "content": "u1"},
                {"role": "assistant", "content": "turn2"},
                {"role": "user", "content": "u2"},
                {"role": "assistant", "content": "turn3"},
                {"role": "user", "content": "u3"},
            ]
            agent.last_real_tokens = 185_000
            agent.last_real_msg_idx = 4
            self.assertGreaterEqual(agent.current_context_tokens(long_msgs), 185_000)
            agent.cfg.keep_recent_results = 2
            self.assertTrue(await agent.compact(long_msgs, force=False))
            self.assertEqual(agent.last_real_tokens, 0)
            self.assertTrue(any("Voltage = 480 V" in str(m.get("content")) for m in long_msgs))

            # Context-optimization audit checks:
            # 1) format_dropped_for_summary omits reasoning_content/thinking_blocks/base64 image payloads
            from tools.ledger import ObservationStore, mask_observations_batch

            dense_summary_in = harness.format_dropped_for_summary([
                {
                    "role": "assistant",
                    "reasoning_content": "SECRET_LONG_THOUGHT_DUMP",
                    "thinking_blocks": [{"thinking": "SECRET_BLOCK", "signature": "s"}],
                    "content": "Checked feeder F-1",
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Drawing attached"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,VERY_LONG_B64"}},
                    ],
                },
            ])
            self.assertIn("Checked feeder F-1", dense_summary_in)
            self.assertNotIn("SECRET_LONG_THOUGHT_DUMP", dense_summary_in)
            self.assertNotIn("VERY_LONG_B64", dense_summary_in)

            # 2) ObservationStore + batched masking + Gotcha #4 debug shield + obs:// retrieval
            big_txt = "LINE_HEADER\n" + ("measurement=123.4 kW; clause=NEC 220.40\n" * 60) + "FINAL_TOTAL=7404"
            mask_msgs = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "usr"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "function": {"name": "bash", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": big_txt},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "c2", "function": {"name": "manage_facts", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c2", "content": "F-001 recorded " + ("x" * 1500)},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "c3", "function": {"name": "bash", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c3", "content": '{"ok": false, "error": "trace"} ' + ("err\n" * 400)},
                {"role": "assistant", "content": "recent1"},
                {"role": "tool", "tool_call_id": "r1", "content": '{"exit_code": 1, "output": "Traceback (most recent call last):\\nValueError"}'},
                {"role": "assistant", "content": "recent2"},
                {"role": "user", "content": "recent3"},
            ]
            store = ObservationStore()
            # MS-014 invariant: default min_batch_freed_chars=8000 refuses <8k micro-masks to protect KV cache.
            res_skip = mask_observations_batch(mask_msgs, store, keep_recent_results=4)
            self.assertEqual(res_skip["masked"], 0)
            self.assertGreater(res_skip["eligible_chars"], 2000)
            self.assertIn("LINE_HEADER", mask_msgs[3]["content"])

            # With min_batch_freed_chars=0 + recent error in last 3 tool messages, debug_shield activates and shields c3 error!
            res_dbg = mask_observations_batch(mask_msgs, store, keep_recent_results=4, min_batch_freed_chars=0)
            self.assertTrue(res_dbg["debug_shield"])
            self.assertEqual(res_dbg["masked"], 1)  # c1 masked, c2 (manage_facts) skipped, c3 (error) shielded
            self.assertIn("[Obs:obs_0001", mask_msgs[3]["content"])
            self.assertIn("F-001 recorded", mask_msgs[5]["content"])
            self.assertIn('"ok": false', mask_msgs[7]["content"])

            # Retrieve obs_0001 directly via read_file
            agent.obs_store = store
            got_obs, _ = await agent.run_tool("read_file", '{"path":"obs://obs_0001","offset":1,"limit":5}')
            self.assertIn("LINE_HEADER", got_obs)

            # Once 3 consecutive recent tool turns succeed without error, older error output CAN be masked
            mask_msgs[9]["content"] = '{"exit_code": 0, "output": "all green"}'
            mask_msgs.extend([
                {"role": "assistant", "content": None, "tool_calls": [{"id": "r2", "function": {"name": "bash", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "r2", "content": '{"exit_code": 0, "output": "verified 1"}'},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "r3", "function": {"name": "bash", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "r3", "content": '{"exit_code": 0, "output": "verified 2"}'},
            ])
            res_clean = mask_observations_batch(mask_msgs, store, keep_recent_results=4, min_batch_freed_chars=0)
            self.assertFalse(res_clean["debug_shield"])
            self.assertEqual(res_clean["masked"], 1)
            self.assertIn("[Obs:obs_0002", mask_msgs[7]["content"])

            # 3) MS-014: current_context_tokens must trust calibrated API prompt_tokens over stale reasoning_content
            agent.last_real_tokens = 32_000
            agent.last_real_msg_idx = 2
            cal_msgs = [
                {"role": "system", "content": "s"},
                {"role": "assistant", "content": "ok", "reasoning_content": "R" * 160_000},
                {"role": "user", "content": "next step"},
            ]
            est_cal = agent.current_context_tokens(cal_msgs)
            self.assertLess(est_cal, 32_200)
            self.assertGreaterEqual(est_cal, 32_000)
            agent.last_real_tokens = 0
            est_heur = agent.current_context_tokens(cal_msgs)
            self.assertLess(est_heur, 10_000)

            # Batch masking fires once cumulative reclaimable chars reach default 8000-char gate
            batch_msgs = [
                {"role": "system", "content": "s"},
                {"role": "user", "content": "u"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "b1", "function": {"name": "bash", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "b1", "content": "A" * 5000},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "b2", "function": {"name": "bash", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "b2", "content": "B" * 5000},
                {"role": "assistant", "content": "tail1"},
                {"role": "user", "content": "tail2"},
                {"role": "assistant", "content": "tail3"},
                {"role": "user", "content": "tail4"},
            ]
            res_batch = mask_observations_batch(batch_msgs, store, keep_recent_results=4)
            self.assertEqual(res_batch["masked"], 2)
            self.assertGreaterEqual(res_batch["freed_chars"], 8000)

            # 4) RateLimit 429 transient backoff is independent of remedy() retries and spans full RETRY_WAITS
            sleeps: list[float] = []
            orig_sleep = asyncio.sleep

            async def _fake_sleep(sec: float) -> None:
                sleeps.append(sec)

            class _RateErr(Exception):
                def __init__(self, ra: str) -> None:
                    self.status_code = 429
                    self.response = types.SimpleNamespace(headers={"Retry-After": ra})
                    super().__init__("429 rate limited")

            rl_calls = {"n": 0}

            async def _rl_stream():
                yield types.SimpleNamespace(type="response.output_text.delta", delta="Recovered OK")
                yield types.SimpleNamespace(type="response.completed", response=types.SimpleNamespace(usage=types.SimpleNamespace(input_tokens=10, output_tokens=3)))

            async def _rl_create(**kwargs):
                rl_calls["n"] += 1
                if rl_calls["n"] <= 6:
                    raise _RateErr("7")
                return _rl_stream()

            agent.client = types.SimpleNamespace(responses=types.SimpleNamespace(create=_rl_create), close=lambda: orig_sleep(0))
            agent.use_responses_api = True
            asyncio.sleep = _fake_sleep  # type: ignore[assignment]
            try:
                rep_rl = await agent.complete([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], tools=None)
            finally:
                asyncio.sleep = orig_sleep
            self.assertEqual(rep_rl.content, "Recovered OK")
            self.assertEqual(len(sleeps), 6)
            self.assertGreaterEqual(sleeps[0], 8.0)

            # 5) Image-count cap hysteresis (<=6) + streamed per-prompt limit backoff keeps vision alive
            from tools.vision import PendingImage

            cap_agent = harness.EngineeringAgent(
                sess,
                harness.HarnessConfig(**{**cfg.__dict__, "model": "minimaxai/minimax-m3.1-flash", "max_images": 3}),
                client=fake_client,
            )
            self.assertFalse(cap_agent.vision_runtime_disabled)
            burst_imgs = [PendingImage(label=f"[img {i}]", mime="image/png", b64="AA==", width=10, height=10, raw_bytes=2) for i in range(9)]
            cap_msgs: list[dict] = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
            cap_agent._append_images_hysteresis(cap_msgs, burst_imgs)
            live_after_burst = sum(
                1 for m in cap_msgs if isinstance(m.get("content"), list) for p in m["content"] if isinstance(p, dict) and p.get("type") == "image_url"
            )
            self.assertLessEqual(live_after_burst, 6)
            self.assertEqual(live_after_burst, 3)

            img_cap_calls = {"n": 0}

            async def _chat_img_cap(**kwargs):
                img_cap_calls["n"] += 1
                if img_cap_calls["n"] == 1:
                    raise _FakeStreamAPIError("At most 8 image(s) may be provided in one prompt")

                async def _ok_chunks():
                    yield types.SimpleNamespace(
                        usage=types.SimpleNamespace(prompt_tokens=15, completion_tokens=4),
                        choices=[types.SimpleNamespace(finish_reason="stop", delta=types.SimpleNamespace(content="img_cap_ok", reasoning_content="", model_extra={}, tool_calls=[]))],
                    )

                return _ok_chunks()

            cap_agent.use_responses_api = False
            cap_agent.client = types.SimpleNamespace(
                chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_chat_img_cap)),
                responses=types.SimpleNamespace(create=_resp_create),
                close=lambda: orig_sleep(0),
            )
            many_msgs = [
                {"role": "system", "content": "s"},
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,AA=="}} for _ in range(5)]},
            ]
            rep_cap = await cap_agent.complete(many_msgs, tools=None, role_label="worker")
            self.assertEqual(rep_cap.content, "img_cap_ok")
            self.assertFalse(cap_agent.vision_runtime_disabled)
            self.assertIsNotNone(cap_agent.provider_image_cap)
            self.assertLessEqual(cap_agent.provider_image_cap, 4)

            # 6) Persistent 503 safety-screening outage falls back cleanly to text-only mode
            calls_503 = {"n": 0}

            async def _chat_503_safety(**kwargs):
                calls_503["n"] += 1
                if calls_503["n"] <= 2:
                    raise _BadRequestError(503, "content safety screening is temporarily unavailable")

                async def _ok_chunks():
                    yield types.SimpleNamespace(
                        usage=types.SimpleNamespace(prompt_tokens=14, completion_tokens=3),
                        choices=[types.SimpleNamespace(finish_reason="stop", delta=types.SimpleNamespace(content="text_fallback_ok", reasoning_content="", model_extra={}, tool_calls=[]))],
                    )

                return _ok_chunks()

            s503_agent = harness.EngineeringAgent(
                sess,
                harness.HarnessConfig(**{**cfg.__dict__, "model": "minimaxai/minimax-m3.1-flash", "max_images": 3}),
                client=types.SimpleNamespace(
                    chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_chat_503_safety)),
                    responses=types.SimpleNamespace(create=_resp_create),
                    close=lambda: orig_sleep(0),
                ),
            )
            s503_agent.use_responses_api = False
            s503_msgs = [
                {"role": "system", "content": "s"},
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]},
            ]
            asyncio.sleep = _fake_sleep  # type: ignore[assignment]
            try:
                rep_503 = await s503_agent.complete(s503_msgs, tools=None, role_label="worker")
            finally:
                asyncio.sleep = orig_sleep
            self.assertEqual(rep_503.content, "text_fallback_ok")
            self.assertTrue(s503_agent.vision_runtime_disabled)
            self.assertEqual(calls_503["n"], 3)

        asyncio.run(_run())


    def test_token_budget_accumulation_and_stop(self) -> None:
        async def _run() -> None:
            sess = _FakeSession()
            cfg = harness.HarnessConfig(
                model="google-cloud/gemini-4-neon",
                base_url="http://localhost",
                api_key="k",
                enable_manifest=False,
                enable_ledger=False,
                enable_vision=False,
                enable_sandbox=False,
                enable_pe_mode="0",
                enable_cache=True,
                enable_obs_mask=False,
                max_pe_reviews=0,
                max_l1_retries=0,
                max_worker_turns=10,
                pe_max_turns=1,
                tool_result_chars=1000,
                keep_recent_results=2,
                max_images=2,
                finish_margin_sec=10,
                pe_cutoff_sec=10,
            )
            calls = {"n": 0}

            async def _chat_tok(**kwargs):
                calls["n"] += 1

                async def _chunks():
                    yield types.SimpleNamespace(
                        usage=types.SimpleNamespace(prompt_tokens=600, completion_tokens=100),
                        choices=[
                            types.SimpleNamespace(
                                finish_reason="tool_calls",
                                delta=types.SimpleNamespace(
                                    content="",
                                    reasoning_content="",
                                    model_extra={},
                                    tool_calls=[
                                        types.SimpleNamespace(
                                            index=0,
                                            id=f"tc_{calls['n']}",
                                            model_extra={},
                                            function=types.SimpleNamespace(
                                                name="bash",
                                                arguments='{"command":"echo ok"}',
                                                model_extra={},
                                            ),
                                        )
                                    ],
                                ),
                            )
                        ],
                    )

                return _chunks()

            ag = harness.EngineeringAgent(
                sess,
                cfg,
                client=types.SimpleNamespace(
                    chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_chat_tok)),
                    responses=types.SimpleNamespace(create=_chat_tok),
                    close=lambda: asyncio.sleep(0),
                ),
            )
            ag.max_total_tokens = 1500
            msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
            await ag.complete(msgs, tools=None, role_label="worker")
            self.assertEqual(ag.cum_total_tokens, 700)
            await ag.complete(msgs, tools=None, role_label="worker")
            self.assertEqual(ag.cum_total_tokens, 1400)
            self.assertGreaterEqual(ag.cum_total_tokens, int(ag.max_total_tokens * 0.85))
            await ag.complete(msgs, tools=None, role_label="worker")
            self.assertGreaterEqual(ag.cum_total_tokens, ag.max_total_tokens)

        asyncio.run(_run())


    def test_wave31_finish_reason_safe_args_merge_and_gemini_no_responses(self) -> None:
        # 1) Duplicate streamed function names don't double-concat ("bashbash")
        acc = harness._DeltaAccumulator()
        for idx_i, arg in enumerate(('{"com', 'mand":"ok"}')):
            acc.feed(types.SimpleNamespace(
                usage=None,
                choices=[types.SimpleNamespace(
                    finish_reason=("tool_calls" if idx_i == 1 else None),
                    delta=types.SimpleNamespace(
                        content=None,
                        reasoning_content="",
                        model_extra={},
                        tool_calls=[types.SimpleNamespace(
                            index=0, id="tc_dup", model_extra={},
                            function=types.SimpleNamespace(name="bash", arguments=arg, model_extra={"thought": "drop"}),
                        )],
                    ),
                )],
            ))
        built = acc.build()
        self.assertEqual(built.tool_calls[0]["function"]["name"], "bash")
        self.assertNotIn("extra_fields", built.tool_calls[0]["function"])

        # 2) Consecutive user messages merge cleanly inside build_chat_kwargs
        merged_kw = harness.build_chat_kwargs(
            "google-cloud/gemini-4-neon",
            [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]},
                {"role": "user", "content": "warning text"},
            ],
            None,
            enable_cache=True,
        )
        self.assertEqual(len(merged_kw["messages"]), 2)
        self.assertEqual(len(merged_kw["messages"][1]["content"]), 2)

        # 3) Missing finish_reason retries & restores final_message; non-numeric args never crash; Gemini never flips to Responses
        async def _run() -> None:
            sess = _FakeSession()
            sess.final_message = "PREV_SAFE"
            cfg = harness.HarnessConfig(
                model="google-cloud/gemini-4-neon", base_url="http://localhost", api_key="k",
                enable_manifest=False, enable_ledger=False, enable_vision=False, enable_sandbox=False,
                enable_pe_mode="0", enable_cache=True, enable_obs_mask=False, max_pe_reviews=0,
                max_l1_retries=0, max_worker_turns=5, pe_max_turns=1, tool_result_chars=1000,
                keep_recent_results=2, max_images=2, finish_margin_sec=10, pe_cutoff_sec=10,
            )
            calls = {"n": 0}
            orig_sleep = asyncio.sleep

            async def _no_sleep(_):
                return None

            async def _chat_trunc(**kwargs):
                calls["n"] += 1
                async def _chunks():
                    if calls["n"] == 1:
                        yield types.SimpleNamespace(
                            usage=None,
                            choices=[types.SimpleNamespace(
                                finish_reason=None,
                                delta=types.SimpleNamespace(content="HALF_PARTIAL", reasoning_content="", model_extra={}, tool_calls=[]),
                            )],
                        )
                    else:
                        yield types.SimpleNamespace(
                            usage=types.SimpleNamespace(prompt_tokens=10, completion_tokens=5),
                            choices=[types.SimpleNamespace(
                                finish_reason="stop",
                                delta=types.SimpleNamespace(content="FULL_OK", reasoning_content="", model_extra={}, tool_calls=[]),
                            )],
                        )
                return _chunks()

            ag = harness.EngineeringAgent(
                sess, cfg,
                client=types.SimpleNamespace(
                    chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_chat_trunc)),
                    responses=types.SimpleNamespace(create=_chat_trunc),
                    close=lambda: orig_sleep(0),
                ),
            )
            asyncio.sleep = _no_sleep  # type: ignore[assignment]
            try:
                rep = await ag.complete([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], None)
            finally:
                asyncio.sleep = orig_sleep
            self.assertEqual(calls["n"], 2)
            self.assertEqual(rep.content, "FULL_OK")
            self.assertEqual(ag.exec_timeout("300s"), 120)
            out_rf, _ = await ag.run_tool("read_file", '{"path":"obs://missing","offset":"abc","limit":"bad"}', readonly_mode=False)
            self.assertIn("not found", out_rf)

            # Gemini 404 must NOT flip use_responses_api=True
            async def _chat_404(**kwargs):
                raise _BadRequestError(404, "not found: responses preferred over chat")
            ag2 = harness.EngineeringAgent(
                _FakeSession(), cfg,
                client=types.SimpleNamespace(
                    chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_chat_404)),
                    responses=types.SimpleNamespace(create=_chat_404),
                    close=lambda: orig_sleep(0),
                ),
            )
            with self.assertRaises(_BadRequestError):
                await ag2.complete([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], None)
            self.assertFalse(ag2.use_responses_api)

        asyncio.run(_run())

    def test_wave32_safe_args_ambiguous_sse_budget_and_readonly_allowlist(self) -> None:
        from tools import safe_bounded_int

        for bad in ("inf", "-inf", "nan", "1e400", 10**400, float("inf"), float("nan"), True, False, None, "", [], {}):
            self.assertEqual(safe_bounded_int(bad, 120, 1, 600), 120)
        self.assertEqual(safe_bounded_int("45.9", 120, 1, 600), 45)
        self.assertEqual(safe_bounded_int(9999, 120, 1, 600), 600)

        # Ambiguous continuation across 2 open index=None tool calls must flag ambiguous_tool_calls
        acc = harness._DeltaAccumulator()
        acc.feed(types.SimpleNamespace(
            usage=None,
            choices=[types.SimpleNamespace(
                finish_reason=None,
                delta=types.SimpleNamespace(
                    content=None, reasoning_content="", model_extra={},
                    tool_calls=[
                        types.SimpleNamespace(index=None, id="c1", model_extra={}, function=types.SimpleNamespace(name="read_file", arguments="{")),
                        types.SimpleNamespace(index=None, id="c2", model_extra={}, function=types.SimpleNamespace(name="read_file", arguments="{")),
                    ],
                ),
            )],
        ))
        acc.feed(types.SimpleNamespace(
            usage=None,
            choices=[types.SimpleNamespace(
                finish_reason="tool_calls",
                delta=types.SimpleNamespace(
                    content=None, reasoning_content="", model_extra={},
                    tool_calls=[
                        types.SimpleNamespace(index=None, id=None, model_extra={}, function=types.SimpleNamespace(name="", arguments="}")),
                    ],
                ),
            )],
        ))
        self.assertTrue(acc.ambiguous_tool_calls)

        async def _run() -> None:
            sess = _FakeSession()
            cfg = harness.HarnessConfig(
                model="google-cloud/gemini-4-neon", base_url="http://localhost", api_key="k",
                enable_manifest=False, enable_ledger=True, enable_vision=False, enable_sandbox=False,
                enable_pe_mode="1", enable_cache=True, enable_obs_mask=False, max_pe_reviews=1,
                max_l1_retries=0, max_worker_turns=10, pe_max_turns=3, tool_result_chars=1000,
                keep_recent_results=2, max_images=2, finish_margin_sec=10, pe_cutoff_sec=10,
            )
            orig_sleep = asyncio.sleep

            async def _no_sleep(_):
                return None

            ag = harness.EngineeringAgent(
                sess, cfg,
                client=types.SimpleNamespace(
                    chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_no_sleep)),
                    responses=types.SimpleNamespace(create=_no_sleep),
                    close=lambda: _no_sleep(0),
                ),
            )
            # Non-string mcp_find args never raise AttributeError
            out_mf, _ = await ag.run_tool("mcp_find", '{"query": 123, "server": ["bad"]}')
            self.assertTrue(json.loads(out_mf)["ok"])
            # Safe exec_timeout on extreme exponent / bool
            self.assertEqual(ag.exec_timeout("1e400"), 120)
            self.assertEqual(ag.exec_timeout(True), 120)
            # Read-only allowlist blocks unregistered direct MCP writer
            called = {"w": False}

            async def _fake_call_tool(tname, targs):
                called["w"] = True
                return {"ok": True}

            ag.mcp.clients["apps"] = types.SimpleNamespace(call_tool=_fake_call_tool)
            out_ro, _ = await ag.run_tool(
                "mcp_apps__delete_item",
                '{"id": 1}',
                readonly_mode=True,
                allowed_tools={"read_file", "manage_facts"},
            )
            self.assertFalse(json.loads(out_ro)["ok"])
            self.assertFalse(called["w"])

            # Central 94M usage preflight blocks complete() and compact() without calling API
            hit = {"api": 0}

            async def _count_chat(**kwargs):
                hit["api"] += 1
                raise AssertionError("API must not be called once cum_total_tokens >= max_total_tokens")

            ag.client = types.SimpleNamespace(
                chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_count_chat)),
                responses=types.SimpleNamespace(create=_count_chat),
                close=lambda: _no_sleep(0),
            )
            ag.cum_total_tokens = ag.max_total_tokens
            with self.assertRaises(harness._TokenBudgetReached):
                await ag.complete([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], None)
            self.assertEqual(hit["api"], 0)
            # Length-truncated tool_calls batch in solve() must NOT execute tools
            ag_len = harness.EngineeringAgent(
                _FakeSession(),
                harness.HarnessConfig(**{**cfg.__dict__, "enable_pe_mode": "0", "max_worker_turns": 3}),
                client=object(),  # type: ignore[arg-type]
            )
            seq = {"n": 0, "ran": 0}

            async def _fake_complete(messages, tools, *, role_label="worker", update_final=True):
                seq["n"] += 1
                if seq["n"] == 1:
                    return harness.LLMReply(
                        content="partial",
                        finish_reason="length",
                        tool_calls=[{"id": "t1", "type": "function", "function": {"name": "bash", "arguments": '{"command":"echo hi"}'}}],
                    )
                return harness.LLMReply(content="Done cleanly.", finish_reason="stop")

            async def _fake_run_tool(name, raw_args, **kwargs):
                seq["ran"] += 1
                return '{"ok": true}', None

            ag_len.complete = _fake_complete  # type: ignore[method-assign]
            ag_len.run_tool = _fake_run_tool  # type: ignore[method-assign]
            await ag_len.solve()
            self.assertEqual(seq["ran"], 0)
            self.assertEqual(seq["n"], 2)

            # Ambiguous SSE stream retries cleanly via _stream_chat_once -> ConnectionError
            async def _ambig_stream(**kwargs):
                async def _gen():
                    yield types.SimpleNamespace(
                        usage=None,
                        choices=[types.SimpleNamespace(
                            finish_reason=None,
                            delta=types.SimpleNamespace(
                                content=None, reasoning_content="", model_extra={},
                                tool_calls=[
                                    types.SimpleNamespace(index=None, id="c1", model_extra={}, function=types.SimpleNamespace(name="a", arguments="{")),
                                    types.SimpleNamespace(index=None, id="c2", model_extra={}, function=types.SimpleNamespace(name="b", arguments="{")),
                                ],
                            ),
                        )],
                    )
                    yield types.SimpleNamespace(
                        usage=None,
                        choices=[types.SimpleNamespace(
                            finish_reason="tool_calls",
                            delta=types.SimpleNamespace(
                                content=None, reasoning_content="", model_extra={},
                                tool_calls=[types.SimpleNamespace(index=None, id=None, model_extra={}, function=types.SimpleNamespace(name="", arguments="}"))],
                            ),
                        )],
                    )
                return _gen()

            ag_amb = harness.EngineeringAgent(
                _FakeSession(), cfg,
                client=types.SimpleNamespace(
                    chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_ambig_stream)),
                    responses=types.SimpleNamespace(create=_ambig_stream),
                    close=lambda: _no_sleep(0),
                ),
            )
            with self.assertRaises(ConnectionError):
                await ag_amb._stream_chat_once([{"role": "user", "content": "x"}], None)

        asyncio.run(_run())

    def test_wave33_length_turn_discarded_strict_history_and_no_wrapup_bypass(self) -> None:
        def _assert_valid_tool_history(msgs: list[dict[str, object]]) -> None:
            i = 0
            while i < len(msgs):
                m = msgs[i]
                tcs = m.get("tool_calls") if m.get("role") == "assistant" else None
                if tcs:
                    expected_ids = [tc["id"] for tc in tcs]  # type: ignore[index]
                    got_ids = []
                    j = i + 1
                    while j < len(msgs) and msgs[j].get("role") == "tool":
                        got_ids.append(msgs[j].get("tool_call_id"))
                        j += 1
                    self.assertEqual(got_ids, expected_ids, f"dangling tool_calls at msg {i}: {msgs}")
                    i = j
                else:
                    i += 1

        async def _run() -> None:
            cfg = harness.HarnessConfig(
                model="google-cloud/gemini-4-neon", base_url="http://localhost", api_key="k",
                enable_manifest=False, enable_ledger=False, enable_vision=False, enable_sandbox=False,
                enable_pe_mode="0", enable_cache=True, enable_obs_mask=False, max_pe_reviews=0,
                max_l1_retries=0, max_worker_turns=6, pe_max_turns=4, tool_result_chars=1000,
                keep_recent_results=2, max_images=2, finish_margin_sec=10, pe_cutoff_sec=10,
            )
            # 1) Worker discards length-cut tool_calls AND text-only turns without polluting history or final_message
            sess_w = _FakeSession()
            sess_w.final_message = "PRIOR_SAFE"
            ag_w = harness.EngineeringAgent(sess_w, cfg, client=object())  # type: ignore[arg-type]
            w_calls = {"n": 0, "ran": 0}

            async def _w_complete(messages, tools, *, role_label="worker", update_final=True):
                _assert_valid_tool_history(messages)
                w_calls["n"] += 1
                if w_calls["n"] == 1:
                    sess_w.final_message = "HALF_PARTIAL_STREAM"
                    return harness.LLMReply(
                        content="partial tool turn",
                        finish_reason="length",
                        tool_calls=[{"id": "tc_len_1", "type": "function", "function": {"name": "bash", "arguments": '{"cmd":"x'}}],
                    )
                if w_calls["n"] == 2:
                    sess_w.final_message = "HALF_TEXT_STREAM"
                    return harness.LLMReply(content="truncated text", finish_reason="length")
                self.assertEqual(sess_w.final_message, "PRIOR_SAFE")
                self.assertEqual(ag_w.effort_override, "medium")
                return harness.LLMReply(content="CLEAN_FINAL", finish_reason="stop")

            async def _w_tool(name, raw_args, **kwargs):
                w_calls["ran"] += 1
                return '{"ok": true}', None

            ag_w.complete = _w_complete  # type: ignore[method-assign]
            ag_w.run_tool = _w_tool  # type: ignore[method-assign]
            out_w = await ag_w.solve()
            self.assertEqual(w_calls["ran"], 0)
            self.assertEqual(w_calls["n"], 3)
            self.assertEqual(out_w, "CLEAN_FINAL")

            # 2) PE reviewer discards length-cut tool_calls AND truncated text-only PASS
            sess_p = _FakeSession()
            ag_p = harness.EngineeringAgent(sess_p, cfg, client=object())  # type: ignore[arg-type]
            p_calls = {"n": 0}

            async def _p_complete(messages, tools, *, role_label="pe", update_final=False):
                _assert_valid_tool_history(messages)
                p_calls["n"] += 1
                if p_calls["n"] == 1:
                    return harness.LLMReply(
                        content="partial",
                        finish_reason="length",
                        tool_calls=[{"id": "pe_len_1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"a'}}],
                    )
                if p_calls["n"] == 2:
                    return harness.LLMReply(content="PASS", finish_reason="length")
                if p_calls["n"] == 3:
                    return harness.LLMReply(content="FAIL:\n1. Real defect found cleanly", finish_reason="stop")
                raise AssertionError("unexpected extra PE turn")

            ag_p.complete = _p_complete  # type: ignore[method-assign]
            pe_ok, pe_issues = await ag_p._run_layer2_pe_review("Check task", ["/app/out.md"], "summary")
            self.assertFalse(pe_ok)
            self.assertEqual(p_calls["n"], 3)
            self.assertIn("Real defect", " ".join(pe_issues))

            # 3) Forced text-only verdict truncated at length marks SKIPPED (never silent PASS)
            ag_pf = harness.EngineeringAgent(
                _FakeSession(),
                harness.HarnessConfig(**{**cfg.__dict__, "pe_max_turns": 1}),
                client=object(),  # type: ignore[arg-type]
            )
            pf_n = {"n": 0}

            async def _pf_complete(messages, tools, *, role_label="pe", update_final=False):
                _assert_valid_tool_history(messages)
                pf_n["n"] += 1
                if pf_n["n"] == 1:
                    return harness.LLMReply(
                        content="partial",
                        finish_reason="length",
                        tool_calls=[{"id": "pf_1", "type": "function", "function": {"name": "read_file", "arguments": "{"}}],
                    )
                return harness.LLMReply(content="PASS", finish_reason="length")

            ag_pf.complete = _pf_complete  # type: ignore[method-assign]
            await ag_pf._run_layer2_pe_review("Check task", ["/app/out.md"], "summary")
            self.assertTrue(ag_pf._last_pe_skipped)

            # 4) Central 94M preflight has NO role_label="wrapup" bypass
            ag_b = harness.EngineeringAgent(_FakeSession(), cfg, client=object())  # type: ignore[arg-type]
            ag_b.cum_total_tokens = ag_b.max_total_tokens
            with self.assertRaises(harness._TokenBudgetReached):
                await ag_b.complete([{"role": "user", "content": "u"}], None, role_label="wrapup")

        asyncio.run(_run())

    def test_wave34_compact_truncation_pe_zero_reads_and_restore_on_error(self) -> None:
        async def _run() -> None:
            cfg = harness.HarnessConfig(
                model="google-cloud/gemini-4-neon",
                base_url="http://mock/v1",
                api_key="k",
                enable_manifest=False,
                enable_ledger=False,
                enable_vision=False,
                enable_sandbox=False,
                enable_pe_mode="1",
                enable_cache=True,
                enable_obs_mask=False,
                max_pe_reviews=1,
                max_l1_retries=0,
                max_worker_turns=10,
                pe_max_turns=2,
                tool_result_chars=1000,
                keep_recent_results=2,
                max_images=2,
                finish_margin_sec=10,
                pe_cutoff_sec=10,
            )

            # 1) Truncated compaction summary is discarded before entering history
            ag_c = harness.EngineeringAgent(_FakeSession(), cfg, client=object())  # type: ignore[arg-type]
            ag_c.compact_at_tokens = 20_000
            msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
            for i in range(10):
                msgs.append({"role": "assistant", "content": f"step {i} " + ("x" * 2000)})
                msgs.append({"role": "user", "content": f"ok {i}"})

            async def _cut_sum(messages, tools, *, role_label="compact", update_final=False):
                return harness.LLMReply(content="PARTIAL_NUMBER=1234", finish_reason="length")

            ag_c.complete = _cut_sum  # type: ignore[method-assign]
            did = await ag_c.compact(msgs, force=True)
            self.assertTrue(did)
            compacted_txt = str(msgs[2]["content"])
            self.assertNotIn("PARTIAL_NUMBER=1234", compacted_txt)
            self.assertIn("discarded", compacted_txt)

            # 2) L2 PE reviewer PASS with zero successful reads on final turn -> SKIPPED
            ag_p1 = harness.EngineeringAgent(_FakeSession(), cfg, client=object())  # type: ignore[arg-type]
            p1_n = {"n": 0}

            async def _p1_complete(messages, tools, *, role_label="pe", update_final=False):
                p1_n["n"] += 1
                if p1_n["n"] == 1:
                    return harness.LLMReply(
                        content="checking",
                        finish_reason="tool_calls",
                        tool_calls=[{"id": "r1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/missing"}'}}],
                    )
                return harness.LLMReply(content="PASS", finish_reason="stop")

            async def _p1_tool(name, raw_args, **kwargs):
                return '{"ok": false, "error": "not found"}', None

            ag_p1.complete = _p1_complete  # type: ignore[method-assign]
            ag_p1.run_tool = _p1_tool  # type: ignore[method-assign]
            await ag_p1._run_layer2_pe_review("Check", ["/app/out.md"], "sum")
            self.assertTrue(ag_p1._last_pe_skipped)

            # 3) Forced text-only verdict PASS with zero successful reads -> SKIPPED
            cfg_f = harness.HarnessConfig(**{**cfg.__dict__, "pe_max_turns": 1})
            ag_p2 = harness.EngineeringAgent(_FakeSession(), cfg_f, client=object())  # type: ignore[arg-type]
            p2_n = {"n": 0}

            async def _p2_complete(messages, tools, *, role_label="pe", update_final=False):
                p2_n["n"] += 1
                if p2_n["n"] == 1:
                    return harness.LLMReply(
                        content="checking",
                        finish_reason="tool_calls",
                        tool_calls=[{"id": "r2", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/missing"}'}}],
                    )
                return harness.LLMReply(content="PASS - no issues", finish_reason="stop")

            ag_p2.complete = _p2_complete  # type: ignore[method-assign]
            ag_p2.run_tool = _p1_tool  # type: ignore[method-assign]
            await ag_p2._run_layer2_pe_review("Check", ["/app/out.md"], "sum")
            self.assertTrue(ag_p2._last_pe_skipped)

            # 4) Exception mid-repair invokes restore_zero_byte_deliverables; WS cancel skips immediately
            from unittest import mock

            class _ErrSess(_FakeSession):
                def __init__(self) -> None:
                    super().__init__()
                    self.cancelled = asyncio.Event()

            err_sess = _ErrSess()
            ag_e = harness.EngineeringAgent(err_sess, cfg, client=object())  # type: ignore[arg-type]
            e_n = {"n": 0}

            async def _e_complete(messages, tools, *, role_label="worker", update_final=True):
                e_n["n"] += 1
                if e_n["n"] == 1:
                    return harness.LLMReply(content="done", finish_reason="stop")
                raise RuntimeError("boom mid-repair")

            ag_e.complete = _e_complete  # type: ignore[method-assign]

            async def _fake_l1(*args, **kwargs):
                return True, [], ["/app/output/report.md"]

            async def _fake_backup(*args, **kwargs):
                return ["/app/output/report.md"]

            async def _fake_pe(self_arg, *args, **kwargs):
                self_arg._last_pe_skipped = False
                return False, ["Fix table"]

            restored_calls: list[int] = []

            async def _fake_restore(*args, **kwargs):
                restored_calls.append(1)
                return ["/app/output/report.md"]

            with (
                mock.patch.object(harness, "run_layer1_audit", _fake_l1),
                mock.patch.object(harness, "backup_deliverables", _fake_backup),
                mock.patch.object(harness, "restore_zero_byte_deliverables", _fake_restore),
                mock.patch.object(harness.EngineeringAgent, "_run_layer2_pe_review", _fake_pe),
            ):
                with self.assertRaises(RuntimeError):
                    await ag_e.solve()
            self.assertEqual(len(restored_calls), 1)

            # Evaluator WebSocket cancel (cancelled Event set) skips restore immediately
            can_sess = _ErrSess()
            ag_can = harness.EngineeringAgent(can_sess, cfg, client=object())  # type: ignore[arg-type]
            c_n = {"n": 0}

            async def _c_complete(messages, tools, *, role_label="worker", update_final=True):
                c_n["n"] += 1
                if c_n["n"] == 1:
                    return harness.LLMReply(content="done", finish_reason="stop")
                can_sess.cancelled.set()
                raise harness.taskbridge.Cancelled()

            ag_can.complete = _c_complete  # type: ignore[method-assign]
            restored_calls.clear()
            with (
                mock.patch.object(harness, "run_layer1_audit", _fake_l1),
                mock.patch.object(harness, "backup_deliverables", _fake_backup),
                mock.patch.object(harness, "restore_zero_byte_deliverables", _fake_restore),
                mock.patch.object(harness.EngineeringAgent, "_run_layer2_pe_review", _fake_pe),
            ):
                with self.assertRaises(harness.taskbridge.Cancelled):
                    await ag_can.solve()
            self.assertEqual(len(restored_calls), 0)

        asyncio.run(_run())

    def test_wave35_research_evidence_grounded_pe_and_inconclusive(self) -> None:
        async def _run() -> None:
            cfg = harness.HarnessConfig(
                model="google-cloud/gemini-4-neon",
                base_url="http://mock/v1",
                api_key="k",
                enable_manifest=False,
                enable_ledger=True,
                enable_vision=False,
                enable_sandbox=False,
                enable_pe_mode="1",
                enable_cache=True,
                enable_obs_mask=False,
                max_pe_reviews=1,
                max_l1_retries=0,
                max_worker_turns=10,
                pe_max_turns=2,
                tool_result_chars=1000,
                keep_recent_results=2,
                max_images=2,
                finish_margin_sec=10,
                pe_cutoff_sec=10,
            )
            # Every weak/non-evidence tool output must fail to count as meaningful inspection
            weak_outputs = [
                ("manage_facts", json.dumps({"ok": True, "count": 0, "facts": []})),
                ("manage_facts", json.dumps({"ok": True, "count": 1, "facts": [{"id": "F-001", "parameter": "X", "value": "1", "evidence_kind": "asserted", "source_file": ""}]})),
                ("read_file", json.dumps({"ok": True, "dir": "/app/output", "count": 1, "entries": ["a.pdf (100 B)"]})),
                ("read_file", ""),
                ("read_file", json.dumps({"ok": False, "error": "FileNotFoundError"})),
                ("mcp_app__get_state", json.dumps({"isError": True, "content": [{"type": "text", "text": "err"}]})),
            ]
            for fn_name, fake_out in weak_outputs:
                ag = harness.EngineeringAgent(_FakeSession(), cfg, client=object())  # type: ignore[arg-type]
                if fn_name.startswith("mcp_"):
                    ag.mcp.schemas = [{"type": "function", "function": {"name": fn_name, "parameters": {}}}]  # type: ignore[attr-defined]
                state = {"n": 0}

                async def _comp(messages, tools, *, role_label="pe", update_final=False, _fn=fn_name):
                    state["n"] += 1
                    if state["n"] == 1:
                        return harness.LLMReply(
                            content="checking",
                            finish_reason="tool_calls",
                            tool_calls=[{"id": "t1", "type": "function", "function": {"name": _fn, "arguments": "{}"}}],
                        )
                    return harness.LLMReply(content="PASS", finish_reason="stop")

                async def _tool(name, raw_args, _out=fake_out, **kwargs):
                    return _out, None

                ag.complete = _comp  # type: ignore[method-assign]
                ag.run_tool = _tool  # type: ignore[method-assign]
                await ag._run_layer2_pe_review("Check", ["/app/out.md"], "sum")
                self.assertTrue(ag._last_pe_skipped, msg=f"weak output certified PASS: {fn_name} -> {fake_out}")
                self.assertEqual(ag._last_pe_skip_reason, "no_evidence", msg=fn_name)

            # INCONCLUSIVE verdict marks skipped/inconclusive cleanly (does NOT force rewrite)
            ag_i = harness.EngineeringAgent(_FakeSession(), cfg, client=object())  # type: ignore[arg-type]

            async def _inc_comp(messages, tools, *, role_label="pe", update_final=False):
                return harness.LLMReply(content="INCONCLUSIVE: unable to read encrypted PDF", finish_reason="stop")

            ag_i.complete = _inc_comp  # type: ignore[method-assign]
            ok_i, iss_i = await ag_i._run_layer2_pe_review("Check", ["/app/out.pdf"], "sum")
            self.assertTrue(ok_i)
            self.assertTrue(ag_i._last_pe_skipped)
            self.assertTrue(ag_i._last_pe_inconclusive)
            self.assertEqual(ag_i._last_pe_skip_reason, "inconclusive")
            self.assertTrue(iss_i)

        asyncio.run(_run())

    def test_wave36_empty_slice_mcp_preclip_and_forced_token_budget_reason(self) -> None:
        import base64 as _b64
        import io as _io
        from PIL import Image as _Img

        async def _run() -> None:
            cfg = harness.HarnessConfig(
                model="google-cloud/gemini-4-neon",
                base_url="http://mock/v1",
                api_key="k",
                enable_manifest=False,
                enable_ledger=False,
                enable_vision=True,
                enable_sandbox=False,
                enable_pe_mode="1",
                enable_cache=True,
                enable_obs_mask=False,
                max_pe_reviews=1,
                max_l1_retries=0,
                max_worker_turns=10,
                pe_max_turns=2,
                tool_result_chars=2000,
                keep_recent_results=2,
                max_images=2,
                finish_margin_sec=10,
                pe_cutoff_sec=10,
            )

            # 1) Empty file, whitespace-only file, and offset beyond EOF via real read_file + extract_readable_file
            for label, raw_bytes, rargs in (
                ("empty", b"", '{"path":"/app/empty.md"}'),
                ("whitespace", b"   \n\t \n", '{"path":"/app/ws.md"}'),
                ("past_eof", b"line1\nline2\n", '{"path":"/app/short.md","offset":99,"limit":10}'),
            ):
                class _FileSess(_FakeSession):
                    def __init__(self, payload: bytes) -> None:
                        super().__init__()
                        self._p = payload

                    async def read_file(self, path: str) -> bytes:
                        return self._p

                for pe_turns in (2, 1):
                    c2 = harness.HarnessConfig(**{**cfg.__dict__, "pe_max_turns": pe_turns})
                    ag_f = harness.EngineeringAgent(_FileSess(raw_bytes), c2, client=object())  # type: ignore[arg-type]
                    st = {"n": 0}

                    async def _fc(messages, tools, *, role_label="pe", update_final=False, _ra=rargs):
                        st["n"] += 1
                        if st["n"] == 1:
                            return harness.LLMReply(
                                content="reading",
                                finish_reason="tool_calls",
                                tool_calls=[{"id": "rf1", "type": "function", "function": {"name": "read_file", "arguments": _ra}}],
                            )
                        return harness.LLMReply(content="PASS", finish_reason="stop")

                    ag_f.complete = _fc  # type: ignore[method-assign]
                    await ag_f._run_layer2_pe_review("Check", ["/app/out.md"], "sum")
                    self.assertTrue(ag_f._last_pe_skipped, msg=f"{label} turns={pe_turns}")
                    self.assertEqual(ag_f._last_pe_skip_reason, "no_evidence", msg=f"{label} turns={pe_turns}")

            # 2) Short & 50,000-char MCP error payloads (incl. embedded image!) via real schemas_by_server & _extract_mcp_output
            png_buf = _io.BytesIO()
            _Img.new("RGB", (32, 32), (255, 0, 0)).save(png_buf, format="PNG")
            img_b64 = _b64.b64encode(png_buf.getvalue()).decode("ascii")
            mcp_cases = [
                ("short_err_img", json.dumps({"isError": True, "content": [{"type": "text", "text": "denied"}, {"type": "image", "data": img_b64}]})),
                ("50k_err_tail", json.dumps({"content": [{"type": "text", "text": "x" * 50_000}], "isError": True})),
                ("50k_ok_false", json.dumps({"content": [{"type": "text", "text": "x" * 50_000}], "ok": False})),
                ("malformed", "{not json"),
            ]
            for label, raw_mcp in mcp_cases:
                ag_m = harness.EngineeringAgent(_FakeSession(), cfg, client=object())  # type: ignore[arg-type]
                sch = {"type": "function", "function": {"name": "mcp_app__get_doc", "parameters": {"type": "object", "properties": {}}}}
                ag_m.mcp.schemas_by_server = {"app": [{"name": "get_doc", "description": "", "schema": sch}]}
                self.assertIn("mcp_app__get_doc", {t["function"]["name"] for t in ag_m.pe_tools()})

                class _FakeMCPClient:
                    def __init__(self, payload: str) -> None:
                        self._payload = payload

                    async def call_tool(self, tname: str, args: dict) -> dict:
                        raise AssertionError("call_mcp patched")

                async def _mock_call_mcp(server_or_full, tool, args, _raw=raw_mcp):
                    return _raw

                ag_m.mcp.call_mcp = _mock_call_mcp  # type: ignore[method-assign]
                # Direct _extract_mcp_output image-drop check on error
                _, img_out = await ag_m._extract_mcp_output(raw_mcp)
                self.assertIsNone(img_out, msg=label)
                self.assertFalse(ag_m._last_mcp_evidence_ok, msg=label)

                ms = {"n": 0}

                async def _mc(messages, tools, *, role_label="pe", update_final=False):
                    ms["n"] += 1
                    if ms["n"] == 1:
                        return harness.LLMReply(
                            content="check mcp",
                            finish_reason="tool_calls",
                            tool_calls=[{"id": "m1", "type": "function", "function": {"name": "mcp_app__get_doc", "arguments": "{}"}}],
                        )
                    return harness.LLMReply(content="PASS", finish_reason="stop")

                ag_m.complete = _mc  # type: ignore[method-assign]
                await ag_m._run_layer2_pe_review("Check", ["/app/out.md"], "sum")
                self.assertTrue(ag_m._last_pe_skipped, msg=label)
                self.assertEqual(ag_m._last_pe_skip_reason, "no_evidence", msg=label)

            # 3) Forced-verdict token_budget skip reason (pre-check and exception path)
            c_f = harness.HarnessConfig(**{**cfg.__dict__, "pe_max_turns": 1})
            ag_tb = harness.EngineeringAgent(_FakeSession(), c_f, client=object())  # type: ignore[arg-type]
            tb_n = {"n": 0}

            async def _tb_comp(messages, tools, *, role_label="pe", update_final=False):
                tb_n["n"] += 1
                ag_tb.cum_total_tokens = ag_tb.max_total_tokens
                return harness.LLMReply(
                    content="tool",
                    finish_reason="tool_calls",
                    tool_calls=[{"id": "t1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/x"}'}}],
                )

            ag_tb.complete = _tb_comp  # type: ignore[method-assign]
            await ag_tb._run_layer2_pe_review("Check", ["/app/out.md"], "sum")
            self.assertTrue(ag_tb._last_pe_skipped)
            self.assertEqual(ag_tb._last_pe_skip_reason, "token_budget")

            ag_tbe = harness.EngineeringAgent(_FakeSession(), c_f, client=object())  # type: ignore[arg-type]
            tbe_n = {"n": 0}

            async def _tbe_comp(messages, tools, *, role_label="pe", update_final=False):
                tbe_n["n"] += 1
                if tbe_n["n"] == 1:
                    return harness.LLMReply(
                        content="tool",
                        finish_reason="tool_calls",
                        tool_calls=[{"id": "t2", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/x"}'}}],
                    )
                raise harness._TokenBudgetReached("94M hit")

            ag_tbe.complete = _tbe_comp  # type: ignore[method-assign]
            await ag_tbe._run_layer2_pe_review("Check", ["/app/out.md"], "sum")
            self.assertTrue(ag_tbe._last_pe_skipped)
            self.assertEqual(ag_tbe._last_pe_skip_reason, "token_budget")

        asyncio.run(_run())

    def test_wave37_preclip_file_and_office_evidence_controls(self) -> None:
        import io as _io
        import zipfile as _zf
        import base64 as _b64
        from PIL import Image as _Img

        def _make_docx(*, paragraphs: list[str] | None = None, include_doc_xml: bool = True) -> bytes:
            buf = _io.BytesIO()
            with _zf.ZipFile(buf, "w") as zf:
                zf.writestr("[Content_Types].xml", "<Types/>")
                if include_doc_xml:
                    ps = "".join(
                        f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" if p is not None else "<w:p/>"
                        for p in (paragraphs if paragraphs is not None else [])
                    )
                    zf.writestr(
                        "word/document.xml",
                        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                        f"<w:body>{ps}</w:body></w:document>",
                    )
            return buf.getvalue()

        def _make_xlsx(cells: list[tuple[str, str, str]]) -> bytes:
            """cells: list of (ref, formula, value)."""
            buf = _io.BytesIO()
            with _zf.ZipFile(buf, "w") as zf:
                zf.writestr(
                    "xl/workbook.xml",
                    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
                )
                zf.writestr(
                    "xl/_rels/workbook.xml.rels",
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
                )
                c_xml = []
                for ref, formula, val in cells:
                    inner = (f"<f>{formula}</f>" if formula else "") + (f"<v>{val}</v>" if val != "" else "")
                    c_xml.append(f'<c r="{ref}">{inner}</c>')
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    f'<sheetData><row r="1">{"".join(c_xml)}</row></sheetData></worksheet>',
                )
            return buf.getvalue()

        def _make_pptx(texts: list[str]) -> bytes:
            buf = _io.BytesIO()
            with _zf.ZipFile(buf, "w") as zf:
                ps = "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in texts)
                zf.writestr(
                    "ppt/slides/slide1.xml",
                    '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                    f"<p:cSld><p:spTree>{ps}</p:spTree></p:cSld></p:sld>",
                )
            return buf.getvalue()

        async def _run() -> None:
            cfg = harness.HarnessConfig(
                model="google-cloud/gemini-4-neon",
                base_url="http://mock/v1",
                api_key="k",
                enable_manifest=False,
                enable_ledger=False,
                enable_vision=True,
                enable_sandbox=False,
                enable_pe_mode="1",
                enable_cache=True,
                enable_obs_mask=False,
                max_pe_reviews=1,
                max_l1_retries=0,
                max_worker_turns=10,
                pe_max_turns=2,
                tool_result_chars=2000,
                keep_recent_results=2,
                max_images=2,
                finish_margin_sec=10,
                pe_cutoff_sec=10,
            )

            class _BytesSess(_FakeSession):
                def __init__(self, payload: bytes, dir_entries: list[str] | None = None) -> None:
                    super().__init__()
                    self._p = payload
                    self._dir_entries = dir_entries

                async def read_file(self, path: str) -> bytes:
                    if self._dir_entries is not None:
                        raise IsADirectoryError(f"{path}: is a directory")
                    return self._p

                async def exec(self, command: str, timeout_sec: int = 120) -> dict:
                    if self._dir_entries is not None:
                        return {
                            "exit_code": 0,
                            "output": json.dumps({"ok": True, "dir": "/app/out", "count": len(self._dir_entries), "entries": self._dir_entries}),
                            "truncated": False,
                            "timed_out": False,
                        }
                    return await super().exec(command, timeout_sec=timeout_sec)

            # Reject non-substantive cases via BOTH ordinary (pe_max_turns=2) and forced (pe_max_turns=1) PASS
            bad_cases = [
                ("bom_only_md", b"\xef\xbb\xbf", '{"path":"/app/bom.md"}', None),
                ("bom_zw_ws_md", "\ufeff  \t\u200b\n".encode("utf-8"), '{"path":"/app/bom2.md"}', None),
                ("empty_docx", _make_docx(paragraphs=[]), '{"path":"/app/empty.docx"}', None),
                ("empty_xlsx", _make_xlsx([]), '{"path":"/app/empty.xlsx"}', None),
                ("blank_pptx", _make_pptx([]), '{"path":"/app/blank.pptx"}', None),
                ("invalid_docx", _make_docx(include_doc_xml=False), '{"path":"/app/bad.docx"}', None),
                ("docx_limit1_meta", _make_docx(paragraphs=["Shear capacity = 45 kips"]), '{"path":"/app/ok.docx","limit":1}', None),
                ("ws_4000_clipped", b" " * 4000, '{"path":"/app/ws4000.txt"}', None),
                ("dir_200_clipped", b"", '{"path":"/app/out/"}', [f"deliverable_file_{i:03d}_" + ("x" * 24) + ".pdf (1024 B)" for i in range(200)]),
                ("dir_no_slash_clipped", b"", '{"path":"/app/out"}', [f"deliverable_file_{i:03d}_" + ("x" * 24) + ".pdf (1024 B)" for i in range(200)]),
                ("empty_slice", b"", '{"path":"/app/e.txt"}', None),
                ("past_eof", b"real line\n", '{"path":"/app/r.txt","offset":5,"limit":5}', None),
            ]
            for label, payload, rargs, dentries in bad_cases:
                # Direct run_tool dispatch sets _last_tool_evidence_ok=False pre-clipping
                ag_d = harness.EngineeringAgent(_BytesSess(payload, dentries), cfg, client=object())  # type: ignore[arg-type]
                out_d, _ = await ag_d.run_tool("read_file", rargs, readonly_mode=True, allowed_tools={"read_file"})
                self.assertFalse(ag_d._last_tool_evidence_ok, msg=f"{label}: {out_d[:120]}")
                for pe_turns in (2, 1):
                    c2 = harness.HarnessConfig(**{**cfg.__dict__, "pe_max_turns": pe_turns})
                    ag = harness.EngineeringAgent(_BytesSess(payload, dentries), c2, client=object())  # type: ignore[arg-type]
                    st = {"n": 0}

                    async def _fc(messages, tools, *, role_label="pe", update_final=False, _ra=rargs):
                        st["n"] += 1
                        if st["n"] == 1:
                            return harness.LLMReply(
                                content="reading",
                                finish_reason="tool_calls",
                                tool_calls=[{"id": "rf1", "type": "function", "function": {"name": "read_file", "arguments": _ra}}],
                            )
                        return harness.LLMReply(content="PASS", finish_reason="stop")

                    ag.complete = _fc  # type: ignore[method-assign]
                    await ag._run_layer2_pe_review("Check", ["/app/out.md"], "sum")
                    self.assertTrue(ag._last_pe_skipped, msg=f"{label} turns={pe_turns}")
                    self.assertEqual(ag._last_pe_skip_reason, "no_evidence", msg=f"{label} turns={pe_turns}")

            # Preserve genuine document text, numeric zero, equations, formulas, nonempty cells, and visual evidence
            good_cases = [
                ("docx_body", _make_docx(paragraphs=["Shear capacity = 45 kips"]), '{"path":"/app/ok.docx","offset":2,"limit":1}'),
                ("xlsx_zero", _make_xlsx([("A1", "", "0")]), '{"path":"/app/z.xlsx","limit":10}'),
                ("xlsx_formula", _make_xlsx([("B1", "SUM(A1:A3)", "")]), '{"path":"/app/f.xlsx","limit":10}'),
                ("pptx_text", _make_pptx(["Net moment = 0 kN-m"]), '{"path":"/app/ok.pptx","limit":10}'),
                ("txt_zero", b"0\n", '{"path":"/app/z.txt"}'),
                ("txt_equation", "F = m * a = 9.81 N\n".encode("utf-8"), '{"path":"/app/eq.txt"}'),
                ("md_bom_with_text", "\ufeffBeam deflection = 12 mm\n".encode("utf-8"), '{"path":"/app/ok.md"}'),
            ]
            for label, payload, rargs in good_cases:
                for pe_turns in (2, 1):
                    c2 = harness.HarnessConfig(**{**cfg.__dict__, "pe_max_turns": pe_turns})
                    ag = harness.EngineeringAgent(_BytesSess(payload), c2, client=object())  # type: ignore[arg-type]
                    st = {"n": 0}

                    async def _gc(messages, tools, *, role_label="pe", update_final=False, _ra=rargs):
                        st["n"] += 1
                        if st["n"] == 1:
                            return harness.LLMReply(
                                content="reading",
                                finish_reason="tool_calls",
                                tool_calls=[{"id": "rf1", "type": "function", "function": {"name": "read_file", "arguments": _ra}}],
                            )
                        return harness.LLMReply(content="PASS - no failures detected", finish_reason="stop")

                    ag.complete = _gc  # type: ignore[method-assign]
                    ok_g, iss_g = await ag._run_layer2_pe_review("Check", ["/app/out.md"], "sum")
                    self.assertFalse(ag._last_pe_skipped, msg=f"{label} turns={pe_turns}")
                    self.assertTrue(ok_g, msg=f"{label} turns={pe_turns}: {iss_g}")
                    self.assertEqual(iss_g, [], msg=label)

            # Valid visual evidence via view_image counts as substantive inspection
            pbuf = _io.BytesIO()
            _Img.new("RGB", (32, 32), (0, 128, 255)).save(pbuf, format="PNG")
            img_bytes = pbuf.getvalue()

            class _ImgSess(_FakeSession):
                async def exec(self, command: str, timeout_sec: int = 120) -> dict:
                    return {"exit_code": 0, "output": str(len(img_bytes)), "truncated": False, "timed_out": False}

                async def read_file(self, path: str) -> bytes:
                    return img_bytes

            ag_v = harness.EngineeringAgent(_ImgSess(), cfg, client=object())  # type: ignore[arg-type]
            vs = {"n": 0}

            async def _vc(messages, tools, *, role_label="pe", update_final=False):
                vs["n"] += 1
                if vs["n"] == 1:
                    return harness.LLMReply(
                        content="inspect image",
                        finish_reason="tool_calls",
                        tool_calls=[{"id": "v1", "type": "function", "function": {"name": "view_image", "arguments": '{"path":"/app/plan.png"}'}}],
                    )
                return harness.LLMReply(content="PASS", finish_reason="stop")

            ag_v.complete = _vc  # type: ignore[method-assign]
            ok_v, iss_v = await ag_v._run_layer2_pe_review("Check", ["/app/plan.png"], "sum")
            self.assertFalse(ag_v._last_pe_skipped)
            self.assertTrue(ok_v, msg=iss_v)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
