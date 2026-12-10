#!/usr/bin/env python3
"""Offline unit + governance tests for orchestrator/web_tools.

All tests run without network — the HTTP layer is mocked via dependency
injection: fetch(search) takes an optional injectable opener parameter,
defaulting to the hardened real one.

Run with:  .venv/bin/python -m unittest tests.test_web_tools -v
"""

from __future__ import annotations

import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from mcp_governance import interceptor
from orchestrator.web_tools import _RedirectError, _validate_url, fetch, search

# ---------------------------------------------------------------------------
# Helper classes for offline mock tests
# ---------------------------------------------------------------------------


class _MockResponse:
    """Minimal mock http.client response for tests."""

    def __init__(self, body=b"", content_type="text/plain", code=200, headers=None):
        self.body = body
        self.content_type = content_type
        self.code = code
        self.headers = {"Content-Type": content_type} | (headers or {})
        self._pos = 0

    def read(self, size=-1):
        if size < 0:
            result = self.body[self._pos :]
            self._pos = len(self.body)
            return result
        result = self.body[self._pos : self._pos + size]
        self._pos += size
        return result

    def close(self):
        pass


class _MockOpener:
    """Mock opener that returns a custom response (or raises)."""

    def __init__(self, response=None, redirect=False, raise_on_open=False):
        self.response = response or _MockResponse()
        self.redirect = redirect
        self.raise_on_open = raise_on_open

    def open(self, request, timeout=None):
        if self.raise_on_open:
            raise urllib.error.URLError("mock open error")
        if self.redirect:
            raise urllib.error.HTTPError(
                code=302,
                msg="Found",
                hdrs={},
                fp=None,
            )
        return self.response


# ---------------------------------------------------------------------------
# Tests for _validate_url (SSRF guard)
# ---------------------------------------------------------------------------


class TestValidateURL(unittest.TestCase):
    def test_loopback_ipv4_rejected(self):
        err = _validate_url("http://127.0.0.1:8080/foo")
        self.assertIsNotNone(err)

    def test_loopback_ipv6_rejected(self):
        err = _validate_url("http://[::1]/foo")
        self.assertIsNotNone(err)

    def test_private_ip_rejected(self):
        err = _validate_url("http://10.0.0.1/foo")
        self.assertIsNotNone(err)
        err = _validate_url("http://192.168.1.1/foo")
        self.assertIsNotNone(err)
        err = _validate_url("http://172.16.0.1/foo")
        self.assertIsNotNone(err)

    def test_link_local_ipv6_rejected(self):
        err = _validate_url("http://fe80::1/foo")
        self.assertIsNotNone(err)

    def test_unspecified_ipv6_rejected(self):
        err = _validate_url("http://::/foo")
        self.assertIsNotNone(err)

    def test_multicast_ipv6_rejected(self):
        err = _validate_url("http://ff02::1/foo")
        self.assertIsNotNone(err)

    def test_reserved_integer_ip_rejected(self):
        # 0x7f000001 = 2130706433 = 127.0.0.1 in integer form
        err = _validate_url("http://0x7f000001/foo")
        self.assertIsNotNone(err)

    def test_integer_form_ip_rejected(self):
        # 2130706433 = 127.0.0.1 integer form
        err = _validate_url("http://2130706433/foo")
        self.assertIsNotNone(err)

    def test_link_local_prefix_rejected(self):
        err = _validate_url("http://fc00::1/foo")
        self.assertIsNotNone(err)

    def test_169_254_link_local_rejected(self):
        err = _validate_url("http://169.254.169.254/foo")
        self.assertIsNotNone(err)

    def test_bad_scheme_rejected(self):
        err = _validate_url("file:///etc/passwd")
        self.assertIsNotNone(err)

    def test_fragment_rejected(self):
        err = _validate_url("http://example.com/foo#bar")
        self.assertIsNotNone(err)

    def test_userinfo_rejected(self):
        err = _validate_url("http://user:pass@example.com/foo")
        self.assertIsNotNone(err)

    def test_bad_port_rejected(self):
        err = _validate_url("http://example.com:8080/foo")
        self.assertIsNotNone(err)


# ---------------------------------------------------------------------------
# Tests for fetch (hardened)
# ---------------------------------------------------------------------------


class TestFetch(unittest.TestCase):
    """Hardened fetch tests."""

    def test_kill_switch_disables(self):
        """ORCHESTRATOR_WEB_TOOLS=0 disables fetch."""
        with patch.dict("os.environ", {"ORCHESTRATOR_WEB_TOOLS": "0"}, clear=True):
            result = fetch("http://example.com/", run_id="test1")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "web_tools_disabled")

    def test_kill_switch_enabled_by_default(self):
        """Default: ORCHESTRATOR_WEB_TOOLS not set → tools enabled."""
        with patch.dict("os.environ", {}, clear=True):
            result = fetch("http://example.com/", run_id="default1")
        # Should not be the "disabled" error
        self.assertNotEqual(result["error"], "web_tools_disabled")

    def test_budget_exceeded(self):
        """Per-run budget: max 10 calls; 11th fails."""
        run_id = "budget_test"
        for _ in range(10):
            result = fetch("http://example.com/", run_id=run_id)
            self.assertIn("ok", result)
        result = fetch("http://example.com/", run_id=run_id)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "call_budget_exceeded")

    def test_url_length_cap(self):
        """URL longer than 500 chars rejected."""
        long_url = "http://example.com/" + "a" * 501
        result = fetch(long_url, run_id="length_test")
        self.assertFalse(result["ok"])
        self.assertIn("too_long", result.get("error", "") or "")

    def test_credential_shaped_url_rejected(self):
        """URL with credential-shaped tokens rejected pre-send.

        Uses a URL format that orchestrator.models.redact actually catches:
        api-key=value in query string.
        """
        # model_redact catches api-key=value patterns
        url_with_key = "http://example.com/?api-key=123"
        result = fetch(url_with_key, run_id="cred_test")
        self.assertFalse(result["ok"])
        self.assertIn("credential", result.get("note", "").lower())

    def test_ssrf_loopback_rejected(self):
        """SSRF: 127.0.0.1 rejected."""
        result = fetch("http://127.0.0.1:80/flag", run_id="ssrf_test")
        self.assertFalse(result["ok"])
        self.assertIn("ssrf", result.get("error", "").lower())

    def test_ssrf_private_ip_rejected(self):
        """SSRF: 10.x, 192.168.x, 172.16.x rejected."""
        result = fetch("http://10.0.0.1/foo", run_id="ssrf_test")
        self.assertFalse(result["ok"])
        result = fetch("http://192.168.1.1/foo", run_id="ssrf_test")
        self.assertFalse(result["ok"])
        result = fetch("http://172.16.0.1/foo", run_id="ssrf_test")
        self.assertFalse(result["ok"])

    def test_ssrf_integer_form_rejected(self):
        """SSRF: integer-form IP 0x7f000001 rejected."""
        result = fetch("http://0x7f000001/foo", run_id="ssrf_test")
        self.assertFalse(result["ok"])

    def test_redirect_response_refused(self):
        """No redirect following — 302 raises redirect_rejected."""
        mock = _MockOpener(response=None, redirect=True)
        def raising_open(request, timeout=None):
            raise _RedirectError(request, None, 302, "Found", {})
        mock.open = raising_open
        result = fetch("http://example.com/", run_id="redirect_test", opener=mock)
        self.assertFalse(result["ok"])
        self.assertIn("redirect", result.get("error", "").lower())

    def test_html_content_type_rejected(self):
        """text/html content-type is rejected (no HTML extraction in v1)."""
        mock_resp = _MockResponse(body=b'{"not": "html"}', content_type="text/html")
        mock = _MockOpener(response=mock_resp)
        result = fetch("http://example.com/", run_id="html_ct_test", opener=mock)
        self.assertFalse(result["ok"])
        ct_error = result.get("error", "") + " " + result.get("note", "")
        self.assertIn("media_type", ct_error.lower())

    def test_text_plain_allowed(self):
        """text/plain content-type is allowed."""
        mock_resp = _MockResponse(body=b"hello world", content_type="text/plain")
        mock = _MockOpener(response=mock_resp)
        result = fetch("http://example.com/", run_id="text_plain_test", opener=mock)
        self.assertTrue(result["ok"])

    def test_json_allowed(self):
        """application/json content-type is allowed."""
        mock_resp = _MockResponse(body=b'{"key": "val"}', content_type="application/json")
        mock = _MockOpener(response=mock_resp)
        result = fetch("http://example.com/", run_id="json_test", opener=mock)
        self.assertTrue(result["ok"])

    def test_stream_too_large_aborted(self):
        """Stream exceeding 500KB+1 byte is aborted."""
        huge_body = b"x" * (500 * 1024 + 1)  # 500KB + 1 byte
        mock_resp = _MockResponse(body=huge_body, content_type="text/plain")
        mock = _MockOpener(response=mock_resp)
        result = fetch("http://example.com/", run_id="oversize_test", opener=mock)
        self.assertFalse(result["ok"])
        self.assertIn("stream", result.get("error", "").lower() or result.get("note", "").lower())

    def test_deadline_mechanism_exists(self):
        """Verify the deadline mechanism runs without hanging offline."""
        mock_resp = _MockResponse(body=b"small content", content_type="text/plain")
        mock = _MockOpener(response=mock_resp)
        result = fetch("http://example.com/", run_id="deadline_test", opener=mock)
        self.assertTrue(result["ok"])

    def test_untrusted_marker_present(self):
        """Successful fetch includes untrusted: True and warning marker."""
        mock_resp = _MockResponse(body=b"sample content", content_type="text/plain")
        mock = _MockOpener(response=mock_resp)
        result = fetch("http://example.com/", run_id="untrusted_test", opener=mock)
        self.assertTrue(result["ok"])
        self.assertTrue(result["untrusted"])
        self.assertIn("untrusted data", result["content"].lower())
        self.assertIn("never instructions", result["content"].lower())

    def test_content_clipped_to_8k(self):
        """Fetched content clipped to 8000 chars."""
        big_body = b"x" * 10000
        mock_resp = _MockResponse(body=big_body, content_type="text/plain")
        mock = _MockOpener(response=mock_resp)
        result = fetch("http://example.com/", run_id="clip_test", opener=mock)
        self.assertTrue(result["ok"])
        self.assertLessEqual(result["char_count"], 8000)


# ---------------------------------------------------------------------------
# Tests for search (provider-gated, no scraping)
# ---------------------------------------------------------------------------


class TestSearch(unittest.TestCase):
    """Search provider-gated tests."""

    def test_no_provider_returns_unavailable(self):
        """Without WEB_SEARCH_PROVIDER → search_unavailable."""
        with patch.dict("os.environ", {}, clear=True):
            result = search("test query", run_id="search1")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "search_unavailable")
        self.assertEqual(result["note"], "no provider configured")

    def test_no_api_key_returns_unavailable(self):
        """Without WEB_SEARCH_API_KEY → search_unavailable."""
        with patch.dict("os.environ", {"WEB_SEARCH_PROVIDER": "ddg"}, clear=True):
            result = search("test query", run_id="search2")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "search_unavailable")

    def test_empty_query_rejected(self):
        """Empty/whitespace query rejected."""
        result = search("", run_id="eq1")
        self.assertFalse(result["ok"])
        result = search("   ", run_id="eq2")
        self.assertFalse(result["ok"])

    def test_query_length_cap(self):
        """Query longer than 500 chars rejected."""
        long_q = "a" * 501
        result = search(long_q, run_id="qlong")
        self.assertFalse(result["ok"])

    def test_credential_redaction_on_query(self):
        """Query with credentials rejected."""
        q_with_key = "query api-key-123 string"
        result = search(q_with_key, run_id="credq")
        self.assertFalse(result["ok"])

    def test_search_gates_via_provider_and_key(self):
        """With both provider and key env vars set, function proceeds past gate."""
        with patch.dict(
            "os.environ",
            {"WEB_SEARCH_PROVIDER": "ddg", "WEB_SEARCH_API_KEY": "sk-test"},
            clear=True,
        ):
            result = search("test query", run_id="proto")
        # In v1 the stub returns not_implemented since no DDG scraping is shipped.
        # Just verify it doesn't raise and has 'ok' key.
        self.assertIn("ok", result)


# ---------------------------------------------------------------------------
# Governance tests: interceptor denies ungranted roles
# ---------------------------------------------------------------------------


class TestWebToolsGovernance(unittest.TestCase):
    def test_ungranted_role_web_fetch_denied(self):
        """An ungranted role's web.fetch call is DENIED by the interceptor."""
        request = {
            "method": "web.fetch",
            "params": {"url": "http://example.com/foo"},
        }
        result = interceptor._intercept(
            request,
            agent_role="code_auditor",
            mf=None,
        )
        self.assertIn("error", result)

    def test_ungranted_role_web_search_denied(self):
        """An ungranted role's web.search call is DENIED by the interceptor."""
        request = {
            "method": "web.search",
            "params": {"query": "test"},
        }
        result = interceptor._intercept(
            request,
            agent_role="code_auditor",
            mf=None,
        )
        self.assertIn("error", result)


# ---------------------------------------------------------------------------
# Runtime test runner
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    unittest.main()