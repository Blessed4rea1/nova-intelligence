
"""Authenticated HTTP client for an isolated ALIA instance.

This module communicates with ALIA over its normal HTTP interface.
It does not import ALIA or access its database directly.
"""

from __future__ import annotations

import http.cookiejar
import json
import math
import socket
import urllib.error
import urllib.parse
import urllib.request

from collections.abc import Mapping, Sequence
from html.parser import HTMLParser
from typing import Any, Optional
from urllib.parse import urlsplit

from ..providers.transport import MAX_TIMEOUT_SECONDS


class ALIAClientError(Exception):
    """Base exception for ALIA client failures."""


class ALIAAuthenticationError(ALIAClientError):
    """Authentication or session validation failed."""


class ALIAHTTPError(ALIAClientError):
    """ALIA returned an unsuccessful HTTP status."""

    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(f"ALIA returned HTTP {status}: {message}")


class ALIAProtocolError(ALIAClientError):
    """ALIA returned an unexpected or malformed response."""


class ALIATimeoutError(ALIAClientError):
    """ALIA did not answer within the client's timeout."""


class ALIAMessageLimitError(ValueError):
    """The conversation is longer than ALIA accepts."""


def _origin(url: str) -> tuple[str, str, int]:
    """Return a normalised HTTP origin for redirect comparison."""

    parsed = urlsplit(url)

    if parsed.scheme.lower() != "http" or not parsed.hostname:
        raise ALIAProtocolError("Redirect target is not a valid local HTTP origin")

    try:
        port = parsed.port or 80
    except ValueError as exc:
        raise ALIAProtocolError("Redirect target contains an invalid port") from exc

    return (
        parsed.scheme.lower(),
        parsed.hostname.lower(),
        port,
    )


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Permit redirects only when they remain on the exact same origin."""

    def redirect_request(
        self,
        req,
        fp,
        code,
        msg,
        headers,
        newurl,
    ):
        target_url = urllib.parse.urljoin(req.full_url, newurl)

        source_origin = _origin(req.full_url)
        target_origin = _origin(target_url)

        if target_origin != source_origin:
            raise ALIAProtocolError(
                "ALIA attempted to redirect outside its original local origin"
            )

        return super().redirect_request(
            req,
            fp,
            code,
            msg,
            headers,
            target_url,
        )


class _TokenParser(HTMLParser):
    """Extract the CSRF token from ALIA's actual HTML markup."""

    def __init__(self, token_kind: str):
        super().__init__()
        self.token_kind = token_kind
        self.token: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        attributes = dict(attrs)

        if self.token_kind == "login":
            if tag.lower() != "input":
                return

            if attributes.get("name") != "csrf_token":
                return

            value = attributes.get("value")

        elif self.token_kind == "dashboard":
            if tag.lower() != "meta":
                return

            if attributes.get("name") != "csrf-token":
                return

            value = attributes.get("content")

        else:
            raise ValueError("Unsupported CSRF token type")

        if isinstance(value, str) and value.strip():
            self.token = value


class ALIAHTTPClient:
    """Session-aware client for ALIA's authenticated chat endpoint."""

    _ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
    MAX_REQUEST_BYTES = 2 * 1024 * 1024
    MAX_RESPONSE_BYTES = 2 * 1024 * 1024
    # ALIA's own limits (config.py). It silently drops anything beyond them, so
    # the client refuses instead.
    MAX_MESSAGES = 20
    MAX_MESSAGE_CHARS = 4000
    # ALIA gives its model 180 seconds. Waiting longer lets its own error arrive.
    DEFAULT_TIMEOUT = 200.0

    def __init__(
        self,
        base_url: str,
        password: str,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("base_url must be a non-empty string")

        if not isinstance(password, str) or not password:
            raise ValueError("password must be a non-empty string")

        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
            or timeout > MAX_TIMEOUT_SECONDS
        ):
            raise ValueError(
                "timeout must be positive, finite and at most 300 seconds"
            )

        parsed = urlsplit(base_url.strip())

        if parsed.scheme.lower() != "http":
            raise ValueError("ALIA must use HTTP on the local loopback host")

        if (parsed.hostname or "").lower() not in self._ALLOWED_HOSTS:
            raise ValueError("ALIA base_url must use a loopback address")

        if parsed.username or parsed.password:
            raise ValueError("Credentials must not be embedded in base_url")

        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError("base_url must contain only the server origin")

        try:
            parsed.port
        except ValueError as exc:
            raise ValueError("base_url contains an invalid port") from exc

        if not parsed.netloc:
            raise ValueError("base_url must contain a server address")

        self.base_url = f"http://{parsed.netloc}"
        self._password = password
        self.timeout = float(timeout)

        self._cookie_jar = http.cookiejar.CookieJar()
        # An empty ProxyHandler turns off proxies from the environment and from
        # Windows settings. Without it the owner password could be sent to one.
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self._cookie_jar),
            _SameOriginRedirectHandler(),
        )

        self._csrf_token: Optional[str] = None
        self._authenticated = False

    @property
    def authenticated(self) -> bool:
        return self._authenticated

    def _validate_final_endpoint(
        self,
        final_url: str,
        expected_paths: set[str],
        label: str,
    ) -> str:
        """Validate the final URL for an endpoint after same-origin redirects."""

        try:
            parsed = urlsplit(final_url)
            if (
                _origin(final_url) != _origin(self.base_url)
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
                or parsed.path not in expected_paths
            ):
                raise ALIAProtocolError(
                    f"ALIA {label} request ended at an unexpected endpoint"
                )
        except ValueError as exc:
            raise ALIAProtocolError(
                f"ALIA {label} request ended at an invalid URL"
            ) from exc

        return parsed.path

    @staticmethod
    def _extract_token(html: str, token_kind: str) -> str:
        parser = _TokenParser(token_kind)
        parser.feed(html)
        parser.close()

        if not parser.token:
            raise ALIAProtocolError(
                f"ALIA {token_kind} page did not provide a CSRF token"
            )

        return parser.token

    def _request(
        self,
        path: str,
        method: str = "GET",
        data: Optional[bytes] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> tuple[int, bytes, str]:
        if (
            not isinstance(path, str)
            or not path.startswith("/")
            or path.startswith("//")
            or urlsplit(path).scheme
            or urlsplit(path).netloc
        ):
            raise ValueError("Request path must be a local absolute path")

        if data is not None:
            if not isinstance(data, bytes):
                raise TypeError("Request body must be bytes")
            if len(data) > self.MAX_REQUEST_BYTES:
                raise ALIAProtocolError(
                    "Request body exceeded the permitted size"
                )

        url = self.base_url + path

        request_headers = {
            "Accept": "application/json, text/html",
            "User-Agent": "NOVA-ALIA-Adapter/0.1",
        }

        if headers:
            request_headers.update(headers)

        request = urllib.request.Request(
            url,
            data=data,
            headers=request_headers,
            method=method,
        )

        try:
            with self._opener.open(
                request,
                timeout=self.timeout,
            ) as response:
                final_url = response.geturl()
                if _origin(final_url) != _origin(self.base_url):
                    raise ALIAProtocolError(
                        "ALIA response came from an unexpected origin"
                    )

                content_length = response.headers.get("Content-Length")
                if content_length is not None:
                    try:
                        declared_length = int(content_length)
                    except (TypeError, ValueError) as exc:
                        raise ALIAProtocolError(
                            "ALIA returned an invalid Content-Length"
                        ) from exc

                    if declared_length < 0 or declared_length > self.MAX_RESPONSE_BYTES:
                        raise ALIAProtocolError(
                            "ALIA response exceeded the permitted size"
                        )

                body = response.read(self.MAX_RESPONSE_BYTES + 1)
                if len(body) > self.MAX_RESPONSE_BYTES:
                    raise ALIAProtocolError(
                        "ALIA response exceeded the permitted size"
                    )

                return response.status, body, final_url

        except urllib.error.HTTPError as exc:
            try:
                final_url = exc.geturl()
                if _origin(final_url) != _origin(self.base_url):
                    raise ALIAProtocolError(
                        "ALIA error response came from an unexpected origin"
                    )

                body = exc.read(self.MAX_RESPONSE_BYTES + 1)
                if len(body) > self.MAX_RESPONSE_BYTES:
                    raise ALIAProtocolError(
                        "ALIA error response exceeded the permitted size"
                    )

                return exc.code, body, final_url
            finally:
                exc.close()

        except (socket.timeout, TimeoutError) as exc:
            raise ALIATimeoutError(
                f"Request to ALIA timed out after {self.timeout:g} seconds"
            ) from exc

        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise ALIATimeoutError(
                    f"Request to ALIA timed out after {self.timeout:g} seconds"
                ) from exc
            raise ALIAClientError(
                "Could not connect to ALIA"
            ) from exc

        except OSError as exc:
            raise ALIAClientError(
                "ALIA connection failed"
            ) from exc

    def login(self) -> None:
        """Authenticate through ALIA's normal login and CSRF flow."""

        self._authenticated = False
        self._csrf_token = None
        self._cookie_jar.clear()

        status, body, final_url = self._request("/login")
        self._validate_final_endpoint(
            final_url,
            {"/login"},
            "login page",
        )

        if status != 200:
            raise ALIAHTTPError(status, "Could not load login page")

        try:
            login_html = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ALIAProtocolError(
                "ALIA login page was not valid UTF-8"
            ) from exc

        login_token = self._extract_token(login_html, "login")

        form_data = urllib.parse.urlencode(
            {
                "password": self._password,
                "csrf_token": login_token,
            }
        ).encode("utf-8")

        status, _, final_url = self._request(
            "/login",
            method="POST",
            data=form_data,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": self.base_url,
                "Referer": self.base_url + "/login",
            },
        )
        post_path = self._validate_final_endpoint(
            final_url,
            {"/", "/login"},
            "login submission",
        )

        if status != 200:
            raise ALIAAuthenticationError(
                f"ALIA login failed with HTTP {status}"
            )

        if post_path == "/login":
            raise ALIAAuthenticationError(
                "ALIA rejected the supplied credentials"
            )

        status, body, final_url = self._request("/")
        dashboard_path = self._validate_final_endpoint(
            final_url,
            {"/", "/login"},
            "dashboard",
        )

        if status != 200 or dashboard_path == "/login":
            raise ALIAAuthenticationError(
                "ALIA did not establish an authenticated session"
            )

        try:
            dashboard_html = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ALIAProtocolError(
                "ALIA dashboard was not valid UTF-8"
            ) from exc

        self._csrf_token = self._extract_token(
            dashboard_html,
            "dashboard",
        )
        self._authenticated = True

    @staticmethod
    def _validate_messages(
        messages: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, str]]:
        if (
            isinstance(messages, (str, bytes))
            or not isinstance(messages, Sequence)
            or not messages
        ):
            raise ValueError("messages must be a non-empty sequence")

        if len(messages) > ALIAHTTPClient.MAX_MESSAGES:
            raise ALIAMessageLimitError(
                f"ALIA accepts at most {ALIAHTTPClient.MAX_MESSAGES} messages"
            )

        validated = []

        for message in messages:
            if not isinstance(message, Mapping):
                raise ValueError("Every message must be a mapping")

            role = message.get("role")
            content = message.get("content")

            if not isinstance(role, str) or role not in {"user", "assistant"}:
                raise ValueError(
                    "Only user and assistant messages are permitted"
                )

            if not isinstance(content, str) or not content.strip():
                raise ValueError(
                    "Every message must have non-empty string content"
                )

            if len(content) > ALIAHTTPClient.MAX_MESSAGE_CHARS:
                raise ALIAMessageLimitError(
                    "ALIA accepts at most "
                    f"{ALIAHTTPClient.MAX_MESSAGE_CHARS} characters per message"
                )

            validated.append(
                {
                    "role": role,
                    "content": content,
                }
            )

        if validated[-1]["role"] != "user":
            raise ValueError(
                "The final conversation message must be from the user"
            )

        return validated

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
    ) -> str:
        """Send a conversation to ALIA and return its assistant reply."""

        if not self._authenticated or not self._csrf_token:
            raise ALIAAuthenticationError(
                "Call login() before sending chat requests"
            )

        validated_messages = self._validate_messages(messages)

        content_bytes = 0
        for message in validated_messages:
            content = message["content"]
            if len(content) > self.MAX_REQUEST_BYTES:
                raise ALIAProtocolError(
                    "Request body exceeded the permitted size"
                )
            content_bytes += len(content.encode("utf-8"))
            if content_bytes > self.MAX_REQUEST_BYTES:
                raise ALIAProtocolError(
                    "Request body exceeded the permitted size"
                )

        payload = bytearray()
        encoder = json.JSONEncoder(ensure_ascii=False)
        for chunk in encoder.iterencode({"messages": validated_messages}):
            encoded_chunk = chunk.encode("utf-8")
            if len(payload) + len(encoded_chunk) > self.MAX_REQUEST_BYTES:
                raise ALIAProtocolError(
                    "Request body exceeded the permitted size"
                )
            payload.extend(encoded_chunk)
        payload = bytes(payload)

        status, body, final_url = self._request(
            "/api/chat",
            method="POST",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": self._csrf_token,
                "Origin": self.base_url,
                "Referer": self.base_url + "/",
            },
        )
        chat_path = self._validate_final_endpoint(
            final_url,
            {"/api/chat", "/login"},
            "chat",
        )

        if chat_path == "/login":
            self._authenticated = False
            self._csrf_token = None
            raise ALIAAuthenticationError(
                "ALIA redirected the chat request to its login page"
            )

        if status in (401, 403):
            self._authenticated = False
            self._csrf_token = None
            raise ALIAAuthenticationError(
                f"ALIA rejected the authenticated request (HTTP {status})"
            )

        if status != 200:
            raise ALIAHTTPError(
                status,
                "ALIA chat request was unsuccessful",
            )

        try:
            result = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ALIAProtocolError(
                "ALIA returned an invalid JSON response"
            ) from exc

        if not isinstance(result, dict):
            raise ALIAProtocolError(
                "ALIA response must be a JSON object"
            )

        reply = result.get("reply")

        if not isinstance(reply, str) or not reply.strip():
            raise ALIAProtocolError(
                "ALIA response did not contain a valid reply"
            )

        return reply

    def close(self) -> None:
        """Revoke the remote session when possible, then clear local secrets."""

        try:
            if self._authenticated and self._csrf_token:
                status, _, final_url = self._request(
                    "/logout",
                    method="POST",
                    headers={
                        "X-CSRF-Token": self._csrf_token,
                        "Origin": self.base_url,
                        "Referer": self.base_url + "/",
                    },
                )

                if status == 200:
                    self._validate_final_endpoint(
                        final_url,
                        {"/login"},
                        "logout",
                    )
        except ALIAClientError:
            # Local credential cleanup must not depend on server availability.
            pass
        finally:
            self._authenticated = False
            self._csrf_token = None
            self._cookie_jar.clear()
            self._password = ""
