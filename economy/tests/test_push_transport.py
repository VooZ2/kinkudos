import ipaddress
import socket
from unittest.mock import patch

from django.test import SimpleTestCase
from requests import Request, Response

from economy.push_transport import NoRedirectPushSession, PinnedPushAdapter


def _addrinfo(*addresses, port=443):
    results = []
    for value in addresses:
        family = socket.AF_INET6 if ":" in value else socket.AF_INET
        results.append((family, socket.SOCK_STREAM, 0, "", (value, port)))
    return results


class PinnedPushAdapterTests(SimpleTestCase):
    def test_connects_to_resolved_public_ip_but_preserves_tls_hostname(self):
        adapter = PinnedPushAdapter()
        self.addCleanup(adapter.close)
        request = Request(
            "POST",
            "https://push.example.test/v1/subscription",
        ).prepare()

        with patch(
            "economy.net.socket.getaddrinfo",
            return_value=_addrinfo("8.8.8.8"),
        ):
            pool = adapter.get_connection_with_tls_context(request, verify=True)

        self.assertEqual(pool.host, "8.8.8.8")
        self.assertEqual(pool.port, 443)
        self.assertEqual(pool.assert_hostname, "push.example.test")
        self.assertEqual(pool.conn_kw["server_hostname"], "push.example.test")
        self.assertEqual(request.headers["Host"], "push.example.test")

    def test_rejects_every_destination_if_any_dns_answer_is_private(self):
        adapter = PinnedPushAdapter()
        self.addCleanup(adapter.close)
        request = Request(
            "POST",
            "https://push.example.test/v1/subscription",
        ).prepare()

        with (
            patch(
                "economy.net.socket.getaddrinfo",
                return_value=_addrinfo("8.8.8.8", "127.0.0.1"),
            ),
            self.assertRaisesRegex(ValueError, "not a public address"),
        ):
            adapter.get_connection_with_tls_context(request, verify=True)

    def test_rejects_proxy_and_disabled_tls_verification(self):
        adapter = PinnedPushAdapter()
        self.addCleanup(adapter.close)
        request = Request(
            "POST",
            "https://push.example.test/v1/subscription",
        ).prepare()

        with self.assertRaisesRegex(ValueError, "must not use a proxy"):
            adapter.get_connection_with_tls_context(
                request,
                verify=True,
                proxies={"https": "http://proxy.example.test:8080"},
            )
        with self.assertRaisesRegex(ValueError, "cannot be disabled"):
            adapter.get_connection_with_tls_context(request, verify=False)

    def test_rejects_non_https_endpoints(self):
        adapter = PinnedPushAdapter()
        self.addCleanup(adapter.close)
        request = Request("POST", "http://127.0.0.1/private").prepare()

        with self.assertRaisesRegex(ValueError, "endpoint is invalid"):
            adapter.get_connection_with_tls_context(request, verify=True)

    def test_session_disables_environment_proxies_and_redirects(self):
        session = NoRedirectPushSession()
        self.addCleanup(session.close)
        response = Response()
        response.status_code = 302
        response.url = "https://push.example.test/start"

        with patch.object(session, "send", return_value=response) as send:
            session.post("https://push.example.test/start")

        self.assertFalse(session.trust_env)
        self.assertFalse(send.call_args.kwargs["allow_redirects"])

    def test_ipv6_endpoint_keeps_bracketed_host_header(self):
        adapter = PinnedPushAdapter()
        self.addCleanup(adapter.close)
        request = Request(
            "POST",
            "https://[2001:4860:4860::8888]:8443/v1/subscription",
        ).prepare()

        with patch(
            "economy.push_transport.require_global_destination",
            return_value=[ipaddress.ip_address("2001:4860:4860::8888")],
        ):
            pool = adapter.get_connection_with_tls_context(request, verify=True)

        self.assertEqual(pool.host, "2001:4860:4860::8888")
        self.assertEqual(pool.assert_hostname, "2001:4860:4860::8888")
        self.assertEqual(
            request.headers["Host"],
            "[2001:4860:4860::8888]:8443",
        )
