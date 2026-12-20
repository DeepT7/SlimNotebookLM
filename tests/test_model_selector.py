"""Tests for answering model selection and /api/models endpoint.

Run with::

    python -m unittest tests.test_model_selector -v
"""

import unittest
from unittest import mock

from fastapi.testclient import TestClient

from app.reasoning import answer_nodes, generation
from app.server import ask_routes, main as server_main, workspace_routes


class ResolveGenerationModelsTest(unittest.TestCase):
    def test_auto_or_empty_returns_none(self):
        for val in (None, "", "   ", "auto", "Auto"):
            self.assertIsNone(generation.resolve_generation_models(val))

    def test_preferred_model_is_placed_first_with_fallbacks(self):
        with mock.patch.object(
            generation,
            "OPENROUTER_GENERATION_MODELS",
            ["model-a", "model-b", "model-c"],
        ):
            self.assertEqual(
                generation.resolve_generation_models("model-b"),
                ["model-b", "model-a", "model-c"],
            )
            self.assertEqual(
                generation.resolve_generation_models("custom/model-x"),
                ["custom/model-x", "model-a", "model-b", "model-c"],
            )


class AnswerNodeModelForwardingTest(unittest.TestCase):
    def test_answer_node_passes_reordered_models_to_tool_loop_and_fallback(self):
        with (
            mock.patch.object(
                generation,
                "OPENROUTER_GENERATION_MODELS",
                ["model-a", "model-b"],
            ),
            mock.patch(
                "app.reasoning.answer_nodes._generate_with_tools",
                return_value={"ok": True, "content": "final answer", "tool_calls": []},
            ) as m_tools,
        ):
            res = answer_nodes.answer_node(
                {
                    "query": "What is X?",
                    "retrieved_chunks": [{"chunk_id": "c1", "text": "X is 1."}],
                    "model": "model-b",
                }
            )
            self.assertEqual(res["answer"], "final answer")
            self.assertEqual(m_tools.call_args.kwargs["models"], ["model-b", "model-a"])

        with (
            mock.patch.object(
                generation,
                "OPENROUTER_GENERATION_MODELS",
                ["model-a", "model-b"],
            ),
            mock.patch(
                "app.reasoning.answer_nodes._generate_with_tools",
                return_value={"ok": False, "error": "unsupported"},
            ),
            mock.patch(
                "app.reasoning.answer_nodes.generate_answer",
                return_value="plain answer",
            ) as m_plain,
        ):
            res = answer_nodes.answer_node(
                {
                    "query": "What is X?",
                    "retrieved_chunks": [{"chunk_id": "c1", "text": "X is 1."}],
                    "model": "model-b",
                }
            )
            self.assertEqual(res["answer"], "plain answer")
            self.assertEqual(m_plain.call_args.kwargs["models"], ["model-b", "model-a"])


class ModelsApiTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(server_main.app)

    def test_get_models_and_ask_forwarding(self):
        with mock.patch.object(
            workspace_routes,
            "OPENROUTER_GENERATION_MODELS",
            ["org/m1", "org/m2"],
        ):
            r = self.client.get("/api/models")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json(), {"models": ["org/m1", "org/m2"], "default": "org/m1"})

        fake_plan = mock.Mock(
            intent="question",
            mode="all",
            target=[],
            queries=[],
            mentions=[],
            history=[],
            no_context=False,
            source_files=[],
        )
        with (
            mock.patch.object(ask_routes, "resolve_scope", return_value="/tmp/scope"),
            mock.patch.object(ask_routes, "decide_turn", return_value=fake_plan),
            mock.patch.object(ask_routes.app_state, "get_active_docs", return_value=[]),
            mock.patch.object(ask_routes, "_finish_turn", return_value={"answer": "ok"}),
            mock.patch.object(ask_routes, "cap_ask", return_value={"answer": "ok"}) as m_ask,
        ):
            res = self.client.post(
                "/api/ask",
                json={"query": "hello", "model": "org/m2"},
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(m_ask.call_args.kwargs["model"], "org/m2")

        fake_plan.no_context = True
        with (
            mock.patch.object(ask_routes, "resolve_scope", return_value="/tmp/scope"),
            mock.patch.object(ask_routes, "decide_turn", return_value=fake_plan),
            mock.patch.object(ask_routes.app_state, "get_active_docs", return_value=[]),
            mock.patch.object(ask_routes, "_finish_turn", return_value={"answer": "ok"}),
            mock.patch.object(
                ask_routes,
                "cap_answer_without_context",
                return_value={"answer": "ok"},
            ) as m_no_ctx,
        ):
            res = self.client.post(
                "/api/ask",
                json={"query": "hello", "model": "org/m2"},
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(m_no_ctx.call_args.kwargs["model"], "org/m2")
