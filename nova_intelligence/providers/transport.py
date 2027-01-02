"""Bounded JSON HTTP transport for NOVA providers."""

from __future__ import annotations

import http.client
import json
import math
import re
import socket
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .contracts import (
    ProviderAuthenticationError,
    ProviderBudgetReached,
    ProviderConnectionError,
    ProviderContentRefused,
    ProviderError,
    ProviderHTTPError,
    ProviderProtocolError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)


MAX_REQUEST_BYTES = 2 * 1024 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ERROR_BYTES = 64 * 1024
MAX_TIMEOUT_SECONDS = 300.0


class _RejectRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject every redirect to prevent credential or data forwarding."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ProviderProtocolError("Provider attempted an unexpected redirect")


def _refused_content(error):
    """Whether the provider's filter refused the text. Nothing else of the reply is kept."""
    try:
        found = json.loads(error.read(MAX_ERROR_BYTES).decode("utf-8"))
        return found["error"]["code"] == "content_filter"
    except (OSError, ValueError, LookupError, TypeError, AttributeError, RecursionError,
            http.client.HTTPException):
        return False


def get_json(url, timeout, use_environment_proxy=True):
    """Like ``post_json``, but only asks and sends nothing."""
    return post_json(url, None, {}, timeout, use_environment_proxy, method="GET")


def post_json(url, payload, headers, timeout, use_environment_proxy=True, *, method="POST"):
    """Send a bounded JSON POST and return a decoded JSON object."""

    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ProviderProtocolError("Provider timeout is outside the permitted range")

    try:
        timeout_is_finite = math.isfinite(timeout)
    except (OverflowError, TypeError):
        timeout_is_finite = False

    if (
        not timeout_is_finite
        or timeout <= 0
        or timeout > MAX_TIMEOUT_SECONDS
    ):
        raise ProviderProtocolError("Provider timeout is outside the permitted range")

    if not isinstance(use_environment_proxy, bool):
        raise ProviderProtocolError("Invalid provider proxy setting")

    if not isinstance(url, str) or not url or any(
        ord(character) < 33 or ord(character) == 127
        for character in url
    ):
        raise ProviderProtocolError("Invalid provider URL")

    try:
        parsed_url = urlsplit(url)
        hostname = parsed_url.hostname
        port = parsed_url.port
    except ValueError as exc:
        raise ProviderProtocolError("Invalid provider URL") from exc

    if (
        parsed_url.scheme not in ("http", "https")
        or not hostname
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.fragment
    ):
        raise ProviderProtocolError("Invalid provider URL")

    if port is not None and not 1 <= port <= 65535:
        raise ProviderProtocolError("Invalid provider URL port")

    if not isinstance(headers, dict):
        raise ProviderProtocolError("Provider headers must be a dictionary")

    seen_header_names = set()

    for name, value in headers.items():
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
            or not isinstance(value, str)
            or any(ord(character) < 32 or ord(character) == 127 for character in value)
        ):
            raise ProviderProtocolError("Invalid provider HTTP header")

        normalized_name = name.lower()
        if normalized_name in seen_header_names:
            raise ProviderProtocolError("Duplicate provider HTTP header")
        seen_header_names.add(normalized_name)

    try:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ProviderProtocolError("Could not encode provider request") from exc

    if len(body) > MAX_REQUEST_BYTES:
        raise ProviderProtocolError("Provider request exceeds the permitted size")

    request = urllib.request.Request(
        url,
        data=body if method == "POST" else None,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "NOVA-INTELLIGENCE/0.1",
            **headers,
        },
        method=method,
    )

    if use_environment_proxy:
        opener = urllib.request.build_opener(_RejectRedirectHandler())
    else:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _RejectRedirectHandler(),
        )

    try:
        with opener.open(request, timeout=timeout) as response:
            response_body = response.read(MAX_RESPONSE_BYTES + 1)

            if len(response_body) > MAX_RESPONSE_BYTES:
                raise ProviderProtocolError(
                    "Provider response exceeds the permitted size"
                )

    except urllib.error.HTTPError as exc:
        status = exc.code
        out_of_budget = status == 429 and exc.headers.get("x-ms-budget-cause") is not None
        content = status == 400 and _refused_content(exc)
        exc.close()

        if status in (401, 403):
            raise ProviderAuthenticationError(
                "Provider rejected the credentials"
            ) from None

        if out_of_budget:
            raise ProviderBudgetReached("The provider's spending limit is reached") from None

        if content:
            raise ProviderContentRefused("The provider's filter refused the text") from None

        if status == 429:
            raise ProviderRateLimitError("Provider rate limit reached") from None

        if status in (408, 504):
            raise ProviderTimeoutError("Provider request timed out") from None

        raise ProviderHTTPError(status, "Request was unsuccessful") from None

    except (socket.timeout, TimeoutError) as exc:
        raise ProviderTimeoutError("Provider request timed out") from exc

    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise ProviderTimeoutError("Provider request timed out") from exc
        # urllib raises this only while connecting and sending. A connection lost
        # later is an OSError, and the provider may then still be working.
        raise ProviderConnectionError("Could not connect to provider") from exc

    except (OSError, http.client.HTTPException) as exc:
        raise ProviderError("Provider connection failed") from exc

    try:
        result = json.loads(response_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProviderProtocolError("Provider returned invalid JSON") from exc

    if not isinstance(result, dict):
        raise ProviderProtocolError("Provider response must be a JSON object")

    return result
