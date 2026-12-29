"""Tests for NOVA provider contracts, adapters and HTTP transport."""

from __future__ import annotations

import io
import json
import os
import socket
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock, call, patch

from nova_intelligence.providers import (
    NVIDIAProvider,
    OllamaProvider,
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderError,
    ProviderHTTPError,
    ProviderNotLocalError,
    ProviderProtocolError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    validate_messages,
)
from nova_intelligence.providers.contracts import (
    MAX_MESSAGE_BYTES,
    MAX_MESSAGES,
    MAX_TOTAL_MESSAGE_BYTES,
)
from nova_intelligence.providers.transport import (
    MAX_RESPONSE_BYTES,
    _RejectRedirectHandler,
    get_json,
    post_json,
)


MESSAGES = [{"role": "user", "content": "Hello NOVA"}]


LOCAL = {"details": {"format": "gguf", "parameter_size": "3.1B"}}


class ContractTests(unittest.TestCase):

    def test_valid_messages_are_copied(self):
        original = [{"role": "user", "content": "Hello"}]
        result = validate_messages(original)
        self.assertEqual(result, original)
        self.assertIsNot(result, original)
        self.assertIsNot(result[0], original[0])

    def test_rejects_empty_conversation(self):
        with self.assertRaises(ValueError):
            validate_messages([])

    def test_rejects_string_instead_of_sequence(self):
        with self.assertRaises(ValueError):
            validate_messages("hello")

    def test_rejects_non_mapping_message(self):
        with self.assertRaises(ValueError):
            validate_messages(["hello"])

    def test_rejects_unknown_role(self):
        with self.assertRaises(ValueError):
            validate_messages([{"role": "tool", "content": "hello"}])

    def test_rejects_empty_content(self):
        with self.assertRaises(ValueError):
            validate_messages([{"role": "user", "content": "  "}])

    def test_rejects_non_string_content(self):
        with self.assertRaises(ValueError):
            validate_messages([{"role": "user", "content": 123}])

    def test_final_message_must_be_user(self):
        with self.assertRaises(ValueError):
            validate_messages([{"role": "assistant", "content": "Hello"}])

    def test_rejects_too_many_messages(self):
        messages = [{"role": "user", "content": "x"}] * (MAX_MESSAGES + 1)
        with self.assertRaises(ValueError):
            validate_messages(messages)

    def test_rejects_oversized_individual_message(self):
        with self.assertRaises(ValueError):
            validate_messages([
                {"role": "user", "content": "x" * (MAX_MESSAGE_BYTES + 1)}
            ])

    def test_rejects_oversized_total_conversation(self):
        content = "x" * (MAX_TOTAL_MESSAGE_BYTES // 2 + 1)
        with self.assertRaises(ValueError):
            validate_messages([
                {"role": "user", "content": content},
                {"role": "user", "content": content},
            ])


class OllamaConfigurationTests(unittest.TestCase):

    def test_provider_declares_no_additional_permissions(self):
        self.assertEqual(OllamaProvider.REQUIRED_PERMISSIONS, frozenset())

    def test_default_configuration(self):
        provider = OllamaProvider()
        self.assertEqual(provider.model, "qwen2.5-coder:3b")
        self.assertEqual(provider.base_url, "http://127.0.0.1:11434")

    def test_accepts_ipv6_loopback(self):
        provider = OllamaProvider(base_url="http://[::1]:11434")
        self.assertEqual(provider.base_url, "http://[::1]:11434")

    def test_accepts_localhost(self):
        provider = OllamaProvider(base_url="http://localhost:11435")
        self.assertEqual(provider.base_url, "http://localhost:11435")

    def test_rejects_non_loopback_host(self):
        with self.assertRaises(ProviderConfigurationError):
            OllamaProvider(base_url="http://192.168.1.10:11434")

    def test_rejects_remote_https_endpoint(self):
        with self.assertRaises(ProviderConfigurationError):
            OllamaProvider(base_url="https://example.com")

    def test_rejects_url_credentials(self):
        with self.assertRaises(ProviderConfigurationError):
            OllamaProvider(base_url="http://user:pass@localhost:11434")

    def test_rejects_url_path(self):
        with self.assertRaises(ProviderConfigurationError):
            OllamaProvider(base_url="http://localhost:11434/other")

    def test_rejects_invalid_ports(self):
        for url in (
            "http://localhost:0",
            "http://localhost:65536",
            "http://localhost:invalid",
            "http://[::1",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ProviderConfigurationError):
                    OllamaProvider(base_url=url)

    def test_rejects_invalid_timeout(self):
        for timeout in (0, -1, float("inf"), float("nan"), True, 301):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ProviderConfigurationError):
                    OllamaProvider(timeout=timeout)

    def test_accepts_maximum_timeout(self):
        OllamaProvider(timeout=300)

    def test_chat_uses_native_ollama_format(self):
        provider = OllamaProvider()
        response = {"message": {"content": "Hello from Ollama"}}

        with patch(
            "nova_intelligence.providers.ollama.post_json",
            side_effect=[LOCAL, response],
        ) as mocked:
            result = provider.chat(MESSAGES)

        self.assertEqual(result, "Hello from Ollama")
        args, kwargs = mocked.call_args
        self.assertEqual(args[0], "http://127.0.0.1:11434/api/chat")
        self.assertEqual(args[1]["model"], "qwen2.5-coder:3b")
        self.assertEqual(args[1]["stream"], False)
        self.assertEqual(args[1]["messages"], MESSAGES)
        self.assertIs(kwargs["use_environment_proxy"], False)

    def test_chat_rejects_malformed_response(self):
        provider = OllamaProvider()

        with patch(
            "nova_intelligence.providers.ollama.post_json",
            side_effect=[LOCAL, {"message": {}}],
        ):
            with self.assertRaises(ProviderProtocolError):
                provider.chat(MESSAGES)

    def test_a_model_that_runs_elsewhere_gets_nothing(self):
        for model, found in (
                ("m", {**LOCAL, "remote_host": "https://ollama.com:443"}),
                ("m", {**LOCAL, "remote_model": "gpt-oss:120b"}),
                ("gpt-oss:120b-cloud", LOCAL), ("qwen3:CLOUD", LOCAL),
                ("m", {"details": {"format": ""}}), ("m", {"details": None}), ("m", {})):
            with self.subTest(model, found=found), patch(
                    "nova_intelligence.providers.ollama.post_json",
                    side_effect=[found, {"message": {"content": "x"}}]) as mocked:
                with self.assertRaises(ProviderNotLocalError):
                    OllamaProvider(model).chat(MESSAGES)
                (address, body, headers, timeout), _ = mocked.call_args
                self.assertEqual((mocked.call_count, address, body),
                                 (1, "http://127.0.0.1:11434/api/show", {"model": model}))

    def test_only_models_that_are_here_are_listed(self):
        here = {"name": "b:3b", **LOCAL}
        found = {"models": [
            here, {**here, "name": "a:7b"}, {**here, "name": "c", "remote_host": "https://x"},
            {**here, "name": "d", "remote_model": "x"}, {**here, "name": "e:120b-cloud"},
            {"name": "f"}, {"name": "g", "details": {"format": ""}}, {**here, "name": " "},
            {**here, "name": 1}, LOCAL, "h", None]}
        with patch("nova_intelligence.providers.ollama.get_json", return_value=found) as mocked:
            self.assertEqual(OllamaProvider().models(), ["a:7b", "b:3b"])
        self.assertEqual(mocked.call_args, call("http://127.0.0.1:11434/api/tags", 10,
                                                use_environment_proxy=False))
        for found in ({}, {"models": None}, {"models": {"a": 1}}):
            with patch("nova_intelligence.providers.ollama.get_json", return_value=found):
                self.assertRaises(ProviderProtocolError, OllamaProvider().models)

    def test_another_model_keeps_the_settings(self):
        first = OllamaProvider("a", "http://localhost:1234", 50, 0)
        second = first.using("b")
        self.assertEqual((second.model, second.base_url, second.timeout, second.temperature),
                         ("b", "http://localhost:1234", 50, 0))
        self.assertEqual(first.model, "a")

    def test_the_list_is_asked_for_without_sending_anything(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Content-Length")))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"models": [{"name": "a", **LOCAL}]}).encode())

            def log_message(self, *args):
                pass
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.handle_request)
            worker.start()
            found = OllamaProvider(base_url="http://127.0.0.1:{}".format(
                server.server_port)).models()
            worker.join()
        self.assertEqual((found, seen), (["a"], [("/api/tags", None)]))
        with patch("nova_intelligence.providers.transport.post_json") as mocked:
            for proxy in (False, True):
                get_json("http://x", 5, use_environment_proxy=proxy)
                self.assertEqual(mocked.call_args, call("http://x", None, {}, 5, proxy,
                                                        method="GET"))

    def test_it_is_checked_before_every_chat(self):
        """A model can be replaced by a remote one of the same name."""
        provider = OllamaProvider("mycloud", timeout=300)  # a name may hold the word
        with patch("nova_intelligence.providers.ollama.post_json", side_effect=[
                LOCAL, {"message": {"content": "x"}}, {**LOCAL, "remote_host": "h"}]) as mocked:
            self.assertEqual(provider.chat(MESSAGES), "x")
            self.assertEqual([c[0][3] for c in mocked.call_args_list], [10, 300])
            self.assertIs(mocked.call_args_list[0][1]["use_environment_proxy"], False)
            with self.assertRaises(ProviderNotLocalError):
                provider.chat(MESSAGES)


class NVIDIAConfigurationTests(unittest.TestCase):

    def test_provider_declares_cloud_permission(self):
        self.assertEqual(
            NVIDIAProvider.REQUIRED_PERMISSIONS,
            frozenset({"llm:cloud"}),
        )

    def test_default_endpoint(self):
        provider = NVIDIAProvider(model="test-model")
        self.assertEqual(
            provider.base_url,
            "https://integrate.api.nvidia.com/v1",
        )

    def test_rejects_non_https_endpoint(self):
        with self.assertRaises(ProviderConfigurationError):
            NVIDIAProvider(
                model="test-model",
                base_url="http://integrate.api.nvidia.com/v1",
            )

    def test_rejects_alternate_host(self):
        with self.assertRaises(ProviderConfigurationError):
            NVIDIAProvider(
                model="test-model",
                base_url="https://example.com/v1",
            )

    def test_rejects_wrong_path(self):
        with self.assertRaises(ProviderConfigurationError):
            NVIDIAProvider(
                model="test-model",
                base_url="https://integrate.api.nvidia.com/other",
            )

    def test_rejects_url_credentials(self):
        with self.assertRaises(ProviderConfigurationError):
            NVIDIAProvider(
                model="test-model",
                base_url="https://user:pass@integrate.api.nvidia.com/v1",
            )

    def test_rejects_invalid_environment_variable_name(self):
        for name in ("", "9INVALID", "NOVA-KEY", "NOVA.KEY", "N?VA_KEY"):
            with self.subTest(name=name):
                with self.assertRaises(ProviderConfigurationError):
                    NVIDIAProvider(model="test-model", api_key_env=name)

    def test_rejects_invalid_timeout(self):
        for timeout in (0, -1, float("inf"), float("nan"), True, 301):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ProviderConfigurationError):
                    NVIDIAProvider(model="test-model", timeout=timeout)

    def test_accepts_maximum_timeout(self):
        NVIDIAProvider(model="test-model", timeout=300)

    def test_requires_api_key_without_network(self):
        provider = NVIDIAProvider(
            model="test-model",
            api_key_env="NOVA_TEST_NVIDIA_KEY",
        )

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NOVA_TEST_NVIDIA_KEY", None)

            with patch(
                "nova_intelligence.providers.nvidia.post_json"
            ) as mocked:
                with self.assertRaises(ProviderConfigurationError):
                    provider.chat(MESSAGES)

                mocked.assert_not_called()

    def test_chat_uses_nvidia_format_and_environment_key(self):
        provider = NVIDIAProvider(
            model="test-model",
            api_key_env="NOVA_TEST_NVIDIA_KEY",
        )
        response = {
            "choices": [
                {"message": {"content": "Hello from NVIDIA"}}
            ]
        }

        with patch.dict(
            os.environ,
            {"NOVA_TEST_NVIDIA_KEY": "test-secret"},
        ):
            with patch(
                "nova_intelligence.providers.nvidia.post_json",
                return_value=response,
            ) as mocked:
                result = provider.chat(MESSAGES)

        self.assertEqual(result, "Hello from NVIDIA")
        args, kwargs = mocked.call_args
        self.assertEqual(
            args[0],
            "https://integrate.api.nvidia.com/v1/chat/completions",
        )
        self.assertEqual(
            args[2]["Authorization"],
            "Bearer test-secret",
        )
        self.assertEqual(args[1]["model"], "test-model")
        self.assertFalse(args[1]["stream"])

    def test_chat_rejects_malformed_response(self):
        provider = NVIDIAProvider(
            model="test-model",
            api_key_env="NOVA_TEST_NVIDIA_KEY",
        )

        with patch.dict(
            os.environ,
            {"NOVA_TEST_NVIDIA_KEY": "test-secret"},
        ):
            with patch(
                "nova_intelligence.providers.nvidia.post_json",
                return_value={"choices": []},
            ):
                with self.assertRaises(ProviderProtocolError):
                    provider.chat(MESSAGES)


class TransportTests(unittest.TestCase):

    def test_rejects_invalid_timeouts(self):
        for timeout in (0, -1, float("inf"), float("nan"), True, 301):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ProviderProtocolError):
                    post_json("https://example.com", {}, {}, timeout)

    def test_accepts_maximum_timeout(self):
        response = Mock()
        response.read.return_value = b'{"ok": true}'
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)

        opener = Mock()
        opener.open.return_value = response

        with patch(
            "nova_intelligence.providers.transport.urllib.request.build_opener",
            return_value=opener,
        ):
            result = post_json(
                "https://example.com",
                {},
                {},
                300,
            )

        self.assertEqual(result, {"ok": True})

    def test_rejects_extremely_large_integer_timeout(self):
        with self.assertRaises(ProviderProtocolError):
            post_json("https://example.com", {}, {}, 10 ** 10000)

    def test_rejects_non_standard_json_numbers(self):
        invalid_payloads = (
            {"value": float("nan")},
            {"value": float("inf")},
            {"value": float("-inf")},
            {"nested": [1, float("nan")]},
        )

        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderProtocolError):
                    post_json("https://example.com", payload, {}, 5)

    def test_rejects_case_insensitive_duplicate_headers(self):
        headers = {
            "X-Request-ID": "first",
            "x-request-id": "second",
        }

        with self.assertRaises(ProviderProtocolError):
            post_json("https://example.com", {}, headers, 5)

    def test_rejects_invalid_urls(self):
        invalid_urls = (
            "",
            "ftp://example.com",
            "https:///missing-host",
            "https://user:password@example.com",
            "https://example.com:99999",
            "https://example.com/#fragment",
            "https://example.com/path with spaces",
        )

        for url in invalid_urls:
            with self.subTest(url=url):
                with self.assertRaises(ProviderProtocolError):
                    post_json(url, {}, {}, 5)

    def test_rejects_invalid_headers(self):
        invalid_headers = (
            None,
            [],
            {"Bad Header": "value"},
            {"X-Test": "value\r\nInjected: true"},
            {"X-Test": 123},
        )

        for headers in invalid_headers:
            with self.subTest(headers=headers):
                with self.assertRaises(ProviderProtocolError):
                    post_json("https://example.com", {}, headers, 5)

    def test_rejects_non_boolean_proxy_setting(self):
        for setting in (None, 0, 1, "false"):
            with self.subTest(setting=setting):
                with self.assertRaises(ProviderProtocolError):
                    post_json(
                        "https://example.com",
                        {},
                        {},
                        5,
                        use_environment_proxy=setting,
                    )
    def test_rejects_redirect(self):
        handler = _RejectRedirectHandler()

        with self.assertRaises(ProviderProtocolError):
            handler.redirect_request(
                None, None, 302, "Found", {}, "https://example.com"
            )

    def test_encodes_and_decodes_json(self):
        response = Mock()
        response.read.return_value = b'{"ok": true}'
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)

        opener = Mock()
        opener.open.return_value = response

        with patch(
            "nova_intelligence.providers.transport.urllib.request.build_opener",
            return_value=opener,
        ):
            result = post_json(
                "https://example.com",
                {"hello": "world"},
                {},
                5,
            )

        self.assertEqual(result, {"ok": True})

    def test_can_disable_environment_proxies(self):
        response = Mock()
        response.read.return_value = b'{"ok": true}'
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)

        opener = Mock()
        opener.open.return_value = response

        with patch(
            "nova_intelligence.providers.transport.urllib.request.build_opener",
            return_value=opener,
        ) as build_opener:
            post_json(
                "http://127.0.0.1:11434/api/chat",
                {},
                {},
                5,
                use_environment_proxy=False,
            )

        handlers = build_opener.call_args.args
        self.assertIsInstance(handlers[0], urllib.request.ProxyHandler)
        self.assertEqual(handlers[0].proxies, {})

    def test_rejects_oversized_response(self):
        response = Mock()
        response.read.return_value = b"x" * (MAX_RESPONSE_BYTES + 1)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)

        opener = Mock()
        opener.open.return_value = response

        with patch(
            "nova_intelligence.providers.transport.urllib.request.build_opener",
            return_value=opener,
        ):
            with self.assertRaises(ProviderProtocolError):
                post_json("https://example.com", {}, {}, 5)

    def test_rejects_invalid_json(self):
        response = Mock()
        response.read.return_value = b"not-json"
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)

        opener = Mock()
        opener.open.return_value = response

        with patch(
            "nova_intelligence.providers.transport.urllib.request.build_opener",
            return_value=opener,
        ):
            with self.assertRaises(ProviderProtocolError):
                post_json("https://example.com", {}, {}, 5)

    def test_maps_authentication_error(self):
        error = urllib.error.HTTPError(
            "https://example.com",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b""),
        )
        opener = Mock()
        opener.open.side_effect = error

        with patch(
            "nova_intelligence.providers.transport.urllib.request.build_opener",
            return_value=opener,
        ):
            with self.assertRaises(ProviderAuthenticationError):
                post_json("https://example.com", {}, {}, 5)

    def test_maps_forbidden_error(self):
        error = urllib.error.HTTPError(
            "https://example.com",
            403,
            "Forbidden",
            {},
            io.BytesIO(b""),
        )
        opener = Mock()
        opener.open.side_effect = error

        with patch(
            "nova_intelligence.providers.transport.urllib.request.build_opener",
            return_value=opener,
        ):
            with self.assertRaises(ProviderAuthenticationError):
                post_json("https://example.com", {}, {}, 5)

    def test_maps_rate_limit_error(self):
        error = urllib.error.HTTPError(
            "https://example.com",
            429,
            "Too Many Requests",
            {},
            io.BytesIO(b""),
        )
        opener = Mock()
        opener.open.side_effect = error

        with patch(
            "nova_intelligence.providers.transport.urllib.request.build_opener",
            return_value=opener,
        ):
            with self.assertRaises(ProviderRateLimitError):
                post_json("https://example.com", {}, {}, 5)

    def test_maps_server_error(self):
        error = urllib.error.HTTPError(
            "https://example.com",
            500,
            "Internal Server Error",
            {},
            io.BytesIO(b""),
        )
        opener = Mock()
        opener.open.side_effect = error

        with patch(
            "nova_intelligence.providers.transport.urllib.request.build_opener",
            return_value=opener,
        ):
            with self.assertRaises(ProviderHTTPError) as caught:
                post_json("https://example.com", {}, {}, 5)

        self.assertEqual(caught.exception.status, 500)

    def test_maps_socket_timeout(self):
        opener = Mock()
        opener.open.side_effect = socket.timeout("timed out")

        with patch(
            "nova_intelligence.providers.transport.urllib.request.build_opener",
            return_value=opener,
        ):
            with self.assertRaises(ProviderTimeoutError):
                post_json("https://example.com", {}, {}, 5)

    def test_rejects_oversized_request(self):
        from nova_intelligence.providers.transport import MAX_REQUEST_BYTES

        with self.assertRaises(ProviderProtocolError):
            post_json(
                "https://example.com",
                {"content": "x" * MAX_REQUEST_BYTES},
                {},
                5,
            )


if __name__ == "__main__":
    unittest.main()
