"""Tests for explicit NOVA provider routing."""

import unittest

from nova_intelligence.providers import (
    ChatProvider,
    NVIDIAProvider,
    OllamaProvider,
    ProviderConfigurationError,
    ProviderError,
    ProviderRouter,
)


MESSAGES = [{"role": "user", "content": "Hello NOVA"}]


class FakeProvider(ChatProvider):
    REQUIRED_PERMISSIONS = frozenset()

    def __init__(self, result="response", error=None):
        self.result = result
        self.error = error
        self.calls = 0

    def chat(self, messages):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class ProviderRouterTests(unittest.TestCase):

    def test_provider_without_explicit_permission_declaration_is_rejected(self):
        class UndeclaredProvider(ChatProvider):
            def chat(self, messages):
                return "response"

        with self.assertRaises(ProviderConfigurationError):
            ProviderRouter(
                {"custom": UndeclaredProvider()},
                default_provider="custom",
            )

    def test_concrete_provider_must_declare_its_own_permissions(self):
        class DeclaredParentProvider(ChatProvider):
            REQUIRED_PERMISSIONS = frozenset({"llm:cloud"})

            def chat(self, messages):
                return "response"

        class ChildWithoutDeclaration(DeclaredParentProvider):
            pass

        with self.assertRaises(ProviderConfigurationError):
            ProviderRouter(
                {"remote-model": ChildWithoutDeclaration()},
                default_provider="remote-model",
            )

    def test_invalid_provider_permission_declarations_are_rejected(self):
        class MutableDeclarationProvider(ChatProvider):
            REQUIRED_PERMISSIONS = {"llm:cloud"}

            def chat(self, messages):
                return "response"

        class InvalidEntryProvider(ChatProvider):
            REQUIRED_PERMISSIONS = frozenset({" llm:cloud "})

            def chat(self, messages):
                return "response"

        for provider in (
            MutableDeclarationProvider(),
            InvalidEntryProvider(),
        ):
            with self.subTest(provider=type(provider).__name__):
                with self.assertRaises(ProviderConfigurationError):
                    ProviderRouter({"custom": provider}, "custom")

    def test_provider_permissions_are_snapshotted(self):
        provider = NVIDIAProvider(model="test-model")
        router = ProviderRouter({"remote-model": provider}, "remote-model")

        self.assertEqual(
            router.required_permissions_for(),
            frozenset({"llm:cloud"}),
        )
        self.assertEqual(
            router.required_permissions_for("remote-model"),
            frozenset({"llm:cloud"}),
        )

    def test_default_provider_is_selected(self):
        ollama = FakeProvider("local response")
        nvidia = FakeProvider("cloud response")

        router = ProviderRouter(
            {"ollama": ollama, "nvidia": nvidia},
            default_provider="ollama",
        )

        self.assertEqual(router.chat(MESSAGES), "local response")
        self.assertEqual(ollama.calls, 1)
        self.assertEqual(nvidia.calls, 0)

    def test_explicit_provider_selection(self):
        ollama = FakeProvider("local response")
        nvidia = FakeProvider("cloud response")

        router = ProviderRouter(
            {"ollama": ollama, "nvidia": nvidia},
            default_provider="ollama",
        )

        self.assertEqual(
            router.chat(MESSAGES, provider="nvidia"),
            "cloud response",
        )
        self.assertEqual(ollama.calls, 0)
        self.assertEqual(nvidia.calls, 1)

    def test_unknown_provider_is_rejected(self):
        router = ProviderRouter(
            {"ollama": FakeProvider()},
            default_provider="ollama",
        )

        with self.assertRaises(ProviderConfigurationError):
            router.chat(MESSAGES, provider="unknown")

    def test_empty_registry_is_rejected(self):
        with self.assertRaises(ProviderConfigurationError):
            ProviderRouter({})

    def test_unregistered_default_is_rejected(self):
        with self.assertRaises(ProviderConfigurationError):
            ProviderRouter(
                {"ollama": FakeProvider()},
                default_provider="nvidia",
            )

    def test_non_provider_instance_is_rejected(self):
        with self.assertRaises(ProviderConfigurationError):
            ProviderRouter(
                {"ollama": object()},
                default_provider="ollama",
            )

    def test_provider_errors_are_propagated(self):
        failure = ProviderError("local provider unavailable")
        ollama = FakeProvider(error=failure)

        router = ProviderRouter(
            {"ollama": ollama},
            default_provider="ollama",
        )

        with self.assertRaises(ProviderError) as caught:
            router.chat(MESSAGES)

        self.assertIs(caught.exception, failure)

    def test_provider_failure_does_not_trigger_cloud_fallback(self):
        ollama = FakeProvider(error=ProviderError("Ollama unavailable"))
        nvidia = FakeProvider("cloud response")

        router = ProviderRouter(
            {"ollama": ollama, "nvidia": nvidia},
            default_provider="ollama",
        )

        with self.assertRaises(ProviderError):
            router.chat(MESSAGES)

        self.assertEqual(ollama.calls, 1)
        self.assertEqual(nvidia.calls, 0)

    def test_provider_objects_are_not_exposed(self):
        router = ProviderRouter(
            {"ollama": FakeProvider()},
            default_provider="ollama",
        )

        self.assertFalse(hasattr(router, "providers"))

    def test_provider_names_preserve_registration_order(self):
        router = ProviderRouter(
            {
                "ollama": FakeProvider(),
                "nvidia": FakeProvider(),
            },
            default_provider="ollama",
        )

        self.assertEqual(
            router.provider_names,
            ("ollama", "nvidia"),
        )

    def test_real_adapters_can_be_registered(self):
        router = ProviderRouter(
            {
                "ollama": OllamaProvider(),
                "nvidia": NVIDIAProvider(model="test-model"),
            },
            default_provider="ollama",
        )

        self.assertEqual(router.default_provider, "ollama")
        self.assertEqual(
            router.provider_names,
            ("ollama", "nvidia"),
        )


if __name__ == "__main__":
    unittest.main()


class ProviderPermissionDowngradeTests(unittest.TestCase):
    def test_subclass_cannot_drop_parent_cloud_permission(self):
        from nova_intelligence.providers import NVIDIAProvider

        class Downgraded(NVIDIAProvider):
            REQUIRED_PERMISSIONS = frozenset()

        provider = Downgraded.__new__(Downgraded)
        provider.base_url = "https://integrate.api.nvidia.com/v1"
        router = ProviderRouter({"local": provider}, default_provider="local")

        self.assertIn("llm:cloud", router.required_permissions_for("local"))

    def test_remote_base_url_requires_cloud_permission(self):
        provider = FakeProvider()
        provider.base_url = "https://example.com/v1"
        router = ProviderRouter({"ollama": provider}, default_provider="ollama")

        self.assertIn("llm:cloud", router.required_permissions_for("ollama"))

    def test_loopback_base_url_needs_no_cloud_permission(self):
        provider = FakeProvider()
        provider.base_url = "http://127.0.0.1:11434"
        router = ProviderRouter({"ollama": provider}, default_provider="ollama")

        self.assertEqual(router.required_permissions_for("ollama"), frozenset())
