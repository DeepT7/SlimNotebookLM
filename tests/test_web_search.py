"""Unit tests for multi-provider web search (Tavily -> DuckDuckGo)."""

import unittest
from unittest import mock

from app.tools.builtin import search_tools


def _resp(status_code: int = 200, *, json_body: dict | None = None, text: str = ""):
    r = mock.Mock()
    r.status_code = status_code
    r.text = text
    r.json.return_value = json_body if json_body is not None else {}
    r.raise_for_status.side_effect = (
        RuntimeError(f"HTTP {status_code}") if status_code >= 400 else None
    )
    return r


class WebSearchTest(unittest.TestCase):
    def test_auto_prefers_tavily_when_key_set(self):
        env = {"WEB_SEARCH_PROVIDER": "auto", "TAVILY_API_KEY": "tvly-123"}
        with (
            mock.patch.dict("os.environ", env, clear=False),
            mock.patch(
                "app.tools.builtin.search_tools.requests.post",
                return_value=_resp(json_body={"results": [{"title": "T", "url": "https://a.com", "content": "hi"}]}),
            ) as m_post,
        ):
            out = search_tools.web_search("test query")

        self.assertTrue(out["ok"])
        self.assertEqual(out["results"][0]["url"], "https://a.com")
        self.assertIn("tavily.com", m_post.call_args.args[0])

    def test_auto_falls_back_to_duckduckgo_html_with_zero_config(self):
        html = """
        <div class="result">
          <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fdoc">Example Doc</a>
          <a class="result__snippet">Zero-config snippet text.</a>
        </div>
        """
        env = {"WEB_SEARCH_PROVIDER": "auto", "TAVILY_API_KEY": ""}
        with (
            mock.patch.dict("os.environ", env, clear=False),
            mock.patch("app.tools.builtin.search_tools.requests.post", return_value=_resp(text=html)) as m_post,
        ):
            out = search_tools.web_search("zero config")

        self.assertTrue(out["ok"])
        self.assertEqual(out["results"], [{"title": "Example Doc", "url": "https://example.org/doc", "content": "Zero-config snippet text."}])
        self.assertEqual(m_post.call_args.args[0], search_tools._DDG_HTML_URL)

    def test_explicit_tavily_without_key_returns_error(self):
        env = {"WEB_SEARCH_PROVIDER": "tavily", "TAVILY_API_KEY": ""}
        with mock.patch.dict("os.environ", env, clear=False):
            out = search_tools.web_search("hello")
        self.assertFalse(out["ok"])
        self.assertIn("TAVILY_API_KEY", out["error"])


if __name__ == "__main__":
    unittest.main()
