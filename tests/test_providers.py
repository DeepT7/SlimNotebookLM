"""Tests for Open Notebook-style multi-provider registry, clients, Qdrant namespacing, and API."""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from app.core import providers
from app.core.config import OPENROUTER_EMBEDDING_MODEL, QDRANT_COLLECTION
from app.reasoning import generation
from app.retrieval import embeddings, store
from app.server import main as server_main


def _mock_response(status_code: int, body: dict | None = None, headers: dict | None = None):
    resp = mock.Mock()
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.text = ""
    resp.json.return_value = body if body is not None else {}
    resp.raise_for_status.side_effect = (
        RuntimeError(f"HTTP {status_code}") if status_code >= 400 else None
    )
    return resp


class ProvidersRegistryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.providers_path = Path(self._tmp.name) / "providers.json"
        self._patch = mock.patch.object(providers, "PROVIDERS_PATH", self.providers_path)
        self._patch.start()
        generation._MODEL_COOLDOWN.clear()

    def tearDown(self):
        generation._MODEL_COOLDOWN.clear()
        self._patch.stop()
        self._tmp.cleanup()

    def test_crud_masking_env_fallback_and_partial_update(self):
        with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-or-secret1234"}, clear=False):
            cfg = providers.list_public_config()
            or_prov = next(p for p in cfg["providers"] if p["id"] == "openrouter")
            self.assertTrue(or_prov["has_api_key"])
            self.assertTrue(or_prov["env_configured"])
            self.assertFalse(or_prov["stored_api_key"])
            self.assertNotIn("secret1234", or_prov["api_key_preview"])

        # Add OpenAI with stored key, then update name without wiping key
        providers.upsert_provider(
            provider_id="openai",
            kind="openai",
            name="OpenAI",
            base_url="https://api.openai.com/v1",
            api_key="sk-proj-supersecret",
        )
        cfg = providers.upsert_provider(
            provider_id="openai",
            kind="openai",
            name="OpenAI Work",
            base_url="https://api.openai.com/v1",
            api_key=None,
        )
        oa = next(p for p in cfg["providers"] if p["id"] == "openai")
        self.assertEqual(oa["name"], "OpenAI Work")
        self.assertTrue(oa["stored_api_key"])
        ep = providers.resolve_endpoint("openai::gpt-4o")
        self.assertEqual(ep.api_key, "sk-proj-supersecret")
        self.assertFalse(ep.is_openrouter)

    def test_multi_provider_chain_strips_openrouter_fields_and_empty_auth(self):
        providers.upsert_provider(
            provider_id="ollama",
            kind="ollama",
            name="Ollama",
            base_url="http://localhost:11434/v1",
        )
        providers.add_models(
            [
                {"provider_id": "ollama", "model": "llama3.2", "type": "language"},
                {"provider_id": "openrouter", "model": "deepseek/deepseek-v4.1-flash-1017", "type": "language"},
            ]
        )
        providers.update_defaults(
            generation=["ollama::llama3.2", "openrouter::deepseek/deepseek-v4.1-flash-1017"]
        )

        # First call (Ollama) returns 503 across retries -> falls back to OpenRouter
        responses = [_mock_response(503)] * generation.GENERATION_MAX_RETRIES + [
            _mock_response(
                200,
                {
                    "choices": [{"message": {"content": "hello from fallback"}}],
                    "model": "deepseek/deepseek-v4.1-flash-1017",
                },
            ),
        ]
        with (
            mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "or-key"}, clear=False),
            mock.patch("app.reasoning.generation.requests.post", side_effect=responses) as m_post,
            mock.patch("app.reasoning.generation.time.sleep"),
        ):
            out = generation._generate("hi", thinking=True)

        self.assertEqual(out, "hello from fallback")
        self.assertEqual(m_post.call_count, generation.GENERATION_MAX_RETRIES + 1)

        # Call 1: Ollama (non-OpenRouter) -> no Authorization, no provider, no reasoning
        ollama_call = m_post.call_args_list[0]
        self.assertEqual(ollama_call.args[0], "http://localhost:11434/v1/chat/completions")
        self.assertNotIn("Authorization", ollama_call.kwargs["headers"])
        self.assertNotIn("provider", ollama_call.kwargs["json"])
        self.assertNotIn("reasoning", ollama_call.kwargs["json"])

        # Final call: OpenRouter -> Authorization + provider + reasoning present
        or_call = m_post.call_args_list[-1]
        self.assertEqual(or_call.args[0], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(or_call.kwargs["headers"]["Authorization"], "Bearer or-key")
        self.assertIn("provider", or_call.kwargs["json"])
        self.assertIn("reasoning", or_call.kwargs["json"])

    def test_collection_namespacing_and_embedding_dim_autodetect(self):
        # Legacy default OpenRouter embedding preserves QDRANT_COLLECTION
        self.assertEqual(
            store.collection_name_for(f"openrouter::{OPENROUTER_EMBEDDING_MODEL}"),
            QDRANT_COLLECTION,
        )
        self.assertEqual(store.active_collection_name(), QDRANT_COLLECTION)

        # Switching to Ollama embedding namespaces the collection and auto-detects dim
        providers.upsert_provider(
            provider_id="ollama",
            kind="ollama",
            name="Ollama",
            base_url="http://localhost:11434/v1",
        )
        providers.add_models(
            [{"provider_id": "ollama", "model": "nomic-embed-text", "type": "embedding"}]
        )
        providers.update_defaults(embedding="ollama::nomic-embed-text")

        col = store.active_collection_name()
        self.assertTrue(col.startswith(f"{QDRANT_COLLECTION}__nomic_embed_text_"))
        self.assertEqual(embeddings.record_model(), "ollama::nomic-embed-text")

        fake_resp = _mock_response(200, {"data": [{"index": 0, "embedding": [0.1] * 768}]})
        with (
            mock.patch.object(embeddings, "INDEX_DIR", Path(self._tmp.name) / "idx"),
            mock.patch("app.retrieval.embeddings._get_session") as m_sess,
        ):
            m_sess.return_value.post.return_value = fake_resp
            dim1 = embeddings.detect_embedding_dim()
            dim2 = embeddings.detect_embedding_dim()

        self.assertEqual(dim1, 768)
        self.assertEqual(dim2, 768)
        self.assertEqual(m_sess.return_value.post.call_count, 1)  # cached on 2nd call

    def test_fastapi_provider_endpoints(self):
        client = TestClient(server_main.app)

        r = client.get("/api/providers")
        self.assertEqual(r.status_code, 200)
        self.assertIn("providers", r.json())
        self.assertEqual(r.json()["active_collection"], QDRANT_COLLECTION)

        r = client.post(
            "/api/providers",
            json={
                "id": "ollama",
                "kind": "ollama",
                "name": "Local Ollama",
                "base_url": "http://localhost:11434/v1",
            },
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(any(p["id"] == "ollama" for p in r.json()["providers"]))

        with mock.patch(
            "app.core.providers.requests.get",
            return_value=_mock_response(
                200,
                {
                    "data": [
                        {"id": "llama3.2", "context_length": 131072},
                        {"id": "some-multimodal", "architecture": {"input_modalities": ["text", "image"]}},
                        {"id": "nomic-embed-text"},
                    ]
                },
            ),
        ):
            t = client.post("/api/providers/test", json={"provider_id": "ollama"})
            self.assertEqual(t.status_code, 200)
            self.assertEqual(t.json(), {"ok": True, "models_count": 3})

            d = client.post("/api/providers/ollama/discover")
            self.assertEqual(d.status_code, 200)
            discovered = d.json()["models"]
            self.assertEqual([m["type"] for m in discovered], ["language", "vision", "embedding"])

        m = client.post(
            "/api/providers/models",
            json={
                "models": [
                    {"provider_id": "ollama", "model": "llama3.2", "type": "language", "context_window": 131072},
                    {"provider_id": "ollama", "model": "nomic-embed-text", "type": "embedding"},
                ]
            },
        )
        self.assertEqual(m.status_code, 200)

        with mock.patch.object(server_main.app_state, "get_scope", return_value="/tmp/docs"):
            defs = client.post(
                "/api/providers/defaults",
                json={
                    "generation": ["ollama::llama3.2"],
                    "utility": ["ollama::llama3.2"],
                    "embedding": "ollama::nomic-embed-text",
                },
            )
        self.assertEqual(defs.status_code, 200)
        body = defs.json()
        self.assertTrue(body["embedding_changed"])
        self.assertTrue(body["needs_sync"])
        self.assertNotEqual(body["active_collection"], QDRANT_COLLECTION)

        live_models = client.get("/api/models")
        self.assertEqual(live_models.status_code, 200)
        self.assertEqual(
            live_models.json(),
            {"models": ["ollama::llama3.2"], "default": "ollama::llama3.2"},
        )

        # Delete model by query param (supports slashes safely)
        del_m = client.delete("/api/providers/models", params={"ref": "ollama::llama3.2"})
        self.assertEqual(del_m.status_code, 200)

    def test_openrouter_discover_fetches_embeddings_models_endpoint(self):
        calls = [
            _mock_response(200, {"data": [{"id": "deepseek/deepseek-chat"}]}),
            _mock_response(200, {"data": [{"id": "qwen/qwen3-embedding-8b"}]}),
        ]
        with (
            mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "or-key"}, clear=False),
            mock.patch("app.core.providers.requests.get", side_effect=calls) as m_get,
        ):
            items = providers.discover_provider_models("openrouter")

        self.assertEqual(m_get.call_count, 2)
        self.assertTrue(m_get.call_args_list[0].args[0].endswith("/models"))
        self.assertTrue(m_get.call_args_list[1].args[0].endswith("/embeddings/models"))
        by_id = {m["id"]: m for m in items}
        self.assertEqual(by_id["deepseek/deepseek-chat"]["type"], "language")
        self.assertEqual(by_id["qwen/qwen3-embedding-8b"]["type"], "embedding")
        self.assertTrue(by_id["qwen/qwen3-embedding-8b"]["registered"])


if __name__ == "__main__":
    unittest.main()
