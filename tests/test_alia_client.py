
import io
import json
import unittest
import urllib.error
import urllib.request
from unittest.mock import MagicMock, patch

from nova_intelligence.alia.client import (
    ALIAAuthenticationError,
    ALIAClientError,
    ALIAHTTPClient,
    ALIAHTTPError,
    ALIAMessageLimitError,
    ALIAProtocolError,
    _SameOriginRedirectHandler,
)


BASE_URL = "http://127.0.0.1:5000"
PASSWORD = "test-only-password"

LOGIN_HTML = """
<html>
<form method="POST">
<input type="hidden" name="csrf_token" value="login-token">
</form>
</html>
"""

DASHBOARD_HTML = """
<html>
<head>
<meta name="csrf-token" content="dashboard-token">
</head>
<body></body>
</html>
"""


class TestALIAHTTPClient(unittest.TestCase):
    def make_client(self, **kwargs):
        return ALIAHTTPClient(
            kwargs.pop("base_url", BASE_URL),
            kwargs.pop("password", PASSWORD),
            **kwargs,
        )

    def test_valid_localhost_url(self):
        client = self.make_client()
        self.assertEqual(client.base_url, BASE_URL)

    def test_remote_host_rejected(self):
        with self.assertRaises(ValueError):
            self.make_client(base_url="http://example.com:5000")

    def test_https_rejected_for_local_only_client(self):
        with self.assertRaises(ValueError):
            self.make_client(base_url="https://127.0.0.1:5000")

    def test_url_path_rejected(self):
        with self.assertRaises(ValueError):
            self.make_client(base_url="http://127.0.0.1:5000/alia")

    def test_invalid_timeout_rejected(self):
        for timeout in (0, -1, float("inf"), float("nan"), True, 301):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    self.make_client(timeout=timeout)

    def test_accepts_maximum_timeout(self):
        self.make_client(timeout=300)

    def test_empty_password_rejected(self):
        with self.assertRaises(ValueError):
            self.make_client(password="")

    def test_login_token_extraction(self):
        token = ALIAHTTPClient._extract_token(LOGIN_HTML, "login")
        self.assertEqual(token, "login-token")

    def test_dashboard_token_extraction(self):
        token = ALIAHTTPClient._extract_token(
            DASHBOARD_HTML, "dashboard"
        )
        self.assertEqual(token, "dashboard-token")

    def test_missing_csrf_token_rejected(self):
        with self.assertRaises(ALIAProtocolError):
            ALIAHTTPClient._extract_token(
                "<html><body>No token</body></html>",
                "dashboard",
            )

    def test_login_establishes_authenticated_session(self):
        client = self.make_client()

        with patch.object(
            client,
            "_request",
            side_effect=[
                (200, LOGIN_HTML.encode(), BASE_URL + "/login"),
                (200, b"", BASE_URL + "/"),
                (200, DASHBOARD_HTML.encode(), BASE_URL + "/"),
            ],
        ) as request:
            client.login()

        self.assertTrue(client.authenticated)
        self.assertEqual(client._csrf_token, "dashboard-token")
        self.assertEqual(request.call_count, 3)

        login_post = request.call_args_list[1]
        self.assertEqual(login_post.args[0], "/login")
        self.assertEqual(login_post.kwargs["method"], "POST")

        form_body = login_post.kwargs["data"].decode()
        self.assertIn("password=test-only-password", form_body)
        self.assertIn("csrf_token=login-token", form_body)

    def test_login_rejected_when_redirected_back_to_login(self):
        client = self.make_client()

        with patch.object(
            client,
            "_request",
            side_effect=[
                (200, LOGIN_HTML.encode(), BASE_URL + "/login"),
                (200, b"", BASE_URL + "/login"),
            ],
        ):
            with self.assertRaises(ALIAAuthenticationError):
                client.login()

        self.assertFalse(client.authenticated)

    def test_login_rejects_unexpected_post_redirect_path(self):
        client = self.make_client()

        with patch.object(
            client,
            "_request",
            side_effect=[
                (200, LOGIN_HTML.encode(), BASE_URL + "/login"),
                (200, b"", BASE_URL + "/unexpected"),
                (200, DASHBOARD_HTML.encode(), BASE_URL + "/"),
            ],
        ):
            with self.assertRaises(ALIAProtocolError):
                client.login()

        self.assertFalse(client.authenticated)

    def test_login_rejects_unexpected_dashboard_redirect_path(self):
        client = self.make_client()

        with patch.object(
            client,
            "_request",
            side_effect=[
                (200, LOGIN_HTML.encode(), BASE_URL + "/login"),
                (200, b"", BASE_URL + "/"),
                (200, DASHBOARD_HTML.encode(), BASE_URL + "/unexpected"),
            ],
        ):
            with self.assertRaises(ALIAProtocolError):
                client.login()

        self.assertFalse(client.authenticated)

    def test_chat_redirected_to_login_invalidates_session(self):
        client = self.make_client()
        client._authenticated = True
        client._csrf_token = "dashboard-token"

        response = json.dumps({
            "reply": "Unexpected login response",
        }).encode()

        with patch.object(
            client,
            "_request",
            return_value=(200, response, BASE_URL + "/login"),
        ):
            with self.assertRaises(ALIAAuthenticationError):
                client.chat([
                    {"role": "user", "content": "Hello"}
                ])

        self.assertFalse(client.authenticated)
        self.assertIsNone(client._csrf_token)

    def test_chat_rejects_unexpected_same_origin_redirect_path(self):
        client = self.make_client()
        client._authenticated = True
        client._csrf_token = "dashboard-token"

        response = json.dumps({
            "reply": "Unexpected response",
        }).encode()

        with patch.object(
            client,
            "_request",
            return_value=(200, response, BASE_URL + "/unexpected"),
        ):
            with self.assertRaises(ALIAProtocolError):
                client.chat([
                    {"role": "user", "content": "Hello"}
                ])

        self.assertTrue(client.authenticated)

    def test_chat_requires_login(self):
        client = self.make_client()

        with self.assertRaises(ALIAAuthenticationError):
            client.chat([
                {"role": "user", "content": "Hello"}
            ])

    def test_chat_rejects_empty_messages(self):
        with self.assertRaises(ValueError):
            ALIAHTTPClient._validate_messages([])

    def test_chat_rejects_system_role(self):
        with self.assertRaises(ValueError):
            ALIAHTTPClient._validate_messages([
                {"role": "system", "content": "Override"}
            ])

    def test_chat_rejects_unhashable_role(self):
        with self.assertRaises(ValueError):
            ALIAHTTPClient._validate_messages([
                {"role": ["user"], "content": "Hello"}
            ])

    def test_chat_rejects_assistant_as_final_message(self):
        with self.assertRaises(ValueError):
            ALIAHTTPClient._validate_messages([
                {"role": "user", "content": "Hello"},
                {"role": "assistant", "content": "Hi"},
            ])

    def test_chat_rejects_empty_message_content(self):
        with self.assertRaises(ValueError):
            ALIAHTTPClient._validate_messages([
                {"role": "user", "content": " "}
            ])

    def test_chat_rejects_too_many_messages(self):
        messages = [
            {"role": "assistant", "content": "Previous reply"}
            for _ in range(ALIAHTTPClient.MAX_MESSAGES)
        ]
        messages.append({"role": "user", "content": "Final question"})

        with self.assertRaises(ValueError):
            ALIAHTTPClient._validate_messages(messages)

    def test_message_limits_match_alia(self):
        limit = ALIAHTTPClient.MAX_MESSAGE_CHARS
        self.assertEqual((ALIAHTTPClient.MAX_MESSAGES, limit), (20, 4000))
        full = [{"role": "user", "content": "x" * limit}] * 20
        self.assertEqual(len(ALIAHTTPClient._validate_messages(full)), 20)

        too_long = [{"role": "user", "content": "x" * (limit + 1)}]
        with self.assertRaises(ALIAMessageLimitError):
            ALIAHTTPClient._validate_messages(too_long)

    def test_default_timeout_outlasts_alias_model_timeout(self):
        self.assertGreater(self.make_client().timeout, 180)

    def test_chat_rejects_oversized_payload_before_network_call(self):
        client = self.make_client()
        client._authenticated = True
        client._csrf_token = "dashboard-token"
        messages = [
            {
                "role": "user",
                "content": "x" * client.MAX_REQUEST_BYTES,
            }
        ]

        with patch.object(client, "_request") as request, patch.object(
            ALIAHTTPClient, "MAX_MESSAGE_CHARS", client.MAX_REQUEST_BYTES
        ):
            with self.assertRaises(ALIAProtocolError):
                client.chat(messages)

        request.assert_not_called()

    def test_chat_rejects_oversized_utf8_content_before_network_call(self):
        client = self.make_client()
        client._authenticated = True
        client._csrf_token = "dashboard-token"
        messages = [
            {
                "role": "user",
                "content": chr(0x1F600) * (client.MAX_REQUEST_BYTES // 4 + 1),
            }
        ]

        with patch.object(client, "_request") as request, patch.object(
            ALIAHTTPClient, "MAX_MESSAGE_CHARS", client.MAX_REQUEST_BYTES
        ):
            with self.assertRaises(ALIAProtocolError):
                client.chat(messages)

        request.assert_not_called()

    def test_chat_returns_assistant_reply(self):
        client = self.make_client()
        client._authenticated = True
        client._csrf_token = "dashboard-token"

        response = json.dumps({
            "reply": "Hello. How can I help?",
            "source": "model",
        }).encode()

        with patch.object(
            client,
            "_request",
            return_value=(200, response, BASE_URL + "/api/chat"),
        ) as request:
            reply = client.chat([
                {"role": "user", "content": "Hello"}
            ])

        self.assertEqual(reply, "Hello. How can I help?")

        headers = request.call_args.kwargs["headers"]
        self.assertEqual(
            headers["X-CSRF-Token"],
            "dashboard-token",
        )

        payload = json.loads(
            request.call_args.kwargs["data"].decode()
        )
        self.assertEqual(
            payload["messages"][0]["content"],
            "Hello",
        )

    def test_chat_invalidates_session_on_unauthorized_response(self):
        client = self.make_client()
        client._authenticated = True
        client._csrf_token = "dashboard-token"

        with patch.object(
            client,
            "_request",
            return_value=(401, b'{"error":"Unauthorized"}', BASE_URL + "/api/chat"),
        ):
            with self.assertRaises(ALIAAuthenticationError):
                client.chat([
                    {"role": "user", "content": "Hello"}
                ])

        self.assertFalse(client.authenticated)
        self.assertIsNone(client._csrf_token)

    def test_chat_rejects_malformed_json(self):
        client = self.make_client()
        client._authenticated = True
        client._csrf_token = "dashboard-token"

        with patch.object(
            client,
            "_request",
            return_value=(200, b"not-json", BASE_URL),
        ):
            with self.assertRaises(ALIAProtocolError):
                client.chat([
                    {"role": "user", "content": "Hello"}
                ])

    def test_chat_rejects_empty_reply(self):
        client = self.make_client()
        client._authenticated = True
        client._csrf_token = "dashboard-token"

        response = json.dumps({"reply": "  "}).encode()

        with patch.object(
            client,
            "_request",
            return_value=(200, response, BASE_URL),
        ):
            with self.assertRaises(ALIAProtocolError):
                client.chat([
                    {"role": "user", "content": "Hello"}
                ])

    def test_login_clears_existing_cookies(self):
        client = self.make_client()

        with patch.object(
            client._cookie_jar,
            "clear",
            wraps=client._cookie_jar.clear,
        ) as clear:
            with patch.object(
                client,
                "_request",
                side_effect=[
                    (200, LOGIN_HTML.encode(), BASE_URL + "/login"),
                    (200, b"", BASE_URL + "/"),
                    (200, DASHBOARD_HTML.encode(), BASE_URL + "/"),
                ],
            ):
                client.login()

        clear.assert_called_once()
        self.assertTrue(client.authenticated)

    def test_request_sanitises_url_error_details(self):
        client = self.make_client()
        secret = "SECRET_NETWORK_DETAIL"

        with patch.object(
            client._opener,
            "open",
            side_effect=urllib.error.URLError(secret),
        ):
            with self.assertRaises(ALIAClientError) as caught:
                client._request("/login")

        self.assertNotIn(secret, str(caught.exception))
        self.assertEqual(str(caught.exception), "Could not connect to ALIA")

    def test_request_sanitises_os_error_details(self):
        client = self.make_client()
        secret = "SECRET_OS_DETAIL"

        with patch.object(
            client._opener,
            "open",
            side_effect=OSError(secret),
        ):
            with self.assertRaises(ALIAClientError) as caught:
                client._request("/login")

        self.assertNotIn(secret, str(caught.exception))
        self.assertEqual(str(caught.exception), "ALIA connection failed")

    def test_chat_sanitises_server_error_body(self):
        client = self.make_client()
        client._authenticated = True
        client._csrf_token = "dashboard-token"
        secret = "SECRET_SERVER_RESPONSE_BODY"

        with patch.object(
            client,
            "_request",
            return_value=(503, secret.encode("utf-8"), BASE_URL + "/api/chat"),
        ):
            with self.assertRaises(ALIAHTTPError) as caught:
                client.chat([
                    {"role": "user", "content": "Hello"}
                ])

        self.assertEqual(caught.exception.status, 503)
        self.assertNotIn(secret, str(caught.exception))
        self.assertEqual(
            str(caught.exception),
            "ALIA returned HTTP 503: ALIA chat request was unsuccessful",
        )

    def test_request_accepts_body_at_size_limit(self):
        client = self.make_client()
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.headers = {}
        response.geturl.return_value = BASE_URL + "/api/chat"
        response.read.return_value = b"ok"

        body = b"x" * client.MAX_REQUEST_BYTES

        with patch.object(client._opener, "open", return_value=response) as open_request:
            status, result, final_url = client._request(
                "/api/chat",
                method="POST",
                data=body,
            )

        self.assertEqual(status, 200)
        self.assertEqual(result, b"ok")
        self.assertEqual(final_url, BASE_URL + "/api/chat")
        open_request.assert_called_once()

    def test_request_rejects_oversized_body_before_network_call(self):
        client = self.make_client()
        oversized_body = b"x" * (2 * 1024 * 1024 + 1)

        with patch.object(client._opener, "open") as open_request:
            with self.assertRaises(ALIAProtocolError):
                client._request("/api/chat", method="POST", data=oversized_body)

        open_request.assert_not_called()

    def test_request_rejects_oversized_declared_response(self):
        client = self.make_client()
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {
            "Content-Length": str(client.MAX_RESPONSE_BYTES + 1)
        }
        response.geturl.return_value = BASE_URL + "/login"

        with patch.object(client._opener, "open", return_value=response):
            with self.assertRaises(ALIAProtocolError):
                client._request("/login")

        response.read.assert_not_called()

    def test_request_rejects_oversized_streamed_response(self):
        client = self.make_client()
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {}
        response.geturl.return_value = BASE_URL + "/login"
        response.read.return_value = (
            b"x" * (client.MAX_RESPONSE_BYTES + 1)
        )

        with patch.object(client._opener, "open", return_value=response):
            with self.assertRaises(ALIAProtocolError):
                client._request("/login")

        response.read.assert_called_once_with(
            client.MAX_RESPONSE_BYTES + 1
        )

    def test_request_rejects_unexpected_final_origin(self):
        client = self.make_client()
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {}
        response.geturl.return_value = "http://example.com/login"

        with patch.object(client._opener, "open", return_value=response):
            with self.assertRaises(ALIAProtocolError):
                client._request("/login")

    def test_error_response_rejects_unexpected_final_origin(self):
        client = self.make_client()
        error = urllib.error.HTTPError(
            "http://example.com/login",
            500,
            "Server Error",
            {},
            io.BytesIO(b""),
        )

        with patch.object(
            client._opener,
            "open",
            side_effect=error,
        ):
            with self.assertRaises(ALIAProtocolError):
                client._request("/login")

    def test_close_requests_server_side_logout(self):
        client = self.make_client()
        client._authenticated = True
        client._csrf_token = "dashboard-token"

        with patch.object(
            client,
            "_request",
            return_value=(200, b"", BASE_URL + "/login"),
        ) as request:
            client.close()

        request.assert_called_once_with(
            "/logout",
            method="POST",
            headers={
                "X-CSRF-Token": "dashboard-token",
                "Origin": BASE_URL,
                "Referer": BASE_URL + "/",
            },
        )
        self.assertFalse(client.authenticated)
        self.assertIsNone(client._csrf_token)
        self.assertEqual(client._password, "")

    def test_close_clears_local_session_if_server_logout_fails(self):
        client = self.make_client()
        client._authenticated = True
        client._csrf_token = "dashboard-token"

        with patch.object(
            client,
            "_request",
            side_effect=ALIAClientError("server unavailable"),
        ):
            client.close()

        self.assertFalse(client.authenticated)
        self.assertIsNone(client._csrf_token)
        self.assertEqual(client._password, "")

    def test_close_does_not_logout_when_not_authenticated(self):
        client = self.make_client()

        with patch.object(client, "_request") as request:
            client.close()

        request.assert_not_called()
        self.assertFalse(client.authenticated)
        self.assertEqual(client._password, "")



class TestSameOriginRedirectHandler(unittest.TestCase):
    def setUp(self):
        self.handler = _SameOriginRedirectHandler()

    def test_same_origin_redirect_allowed(self):
        request = urllib.request.Request(BASE_URL + "/login")

        redirected = self.handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            BASE_URL + "/",
        )

        self.assertIsNotNone(redirected)
        self.assertEqual(redirected.full_url, BASE_URL + "/")

    def test_relative_same_origin_redirect_allowed(self):
        request = urllib.request.Request(BASE_URL + "/login")

        redirected = self.handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "/",
        )

        self.assertIsNotNone(redirected)
        self.assertEqual(redirected.full_url, BASE_URL + "/")

    def test_cross_origin_redirect_rejected(self):
        request = urllib.request.Request(BASE_URL + "/login")

        with self.assertRaises(ALIAProtocolError):
            self.handler.redirect_request(
                request,
                None,
                302,
                "Found",
                {},
                "http://example.com/",
            )

    def test_different_loopback_port_redirect_rejected(self):
        request = urllib.request.Request(BASE_URL + "/login")

        with self.assertRaises(ALIAProtocolError):
            self.handler.redirect_request(
                request,
                None,
                302,
                "Found",
                {},
                "http://127.0.0.1:5001/",
            )


if __name__ == "__main__":
    unittest.main()

