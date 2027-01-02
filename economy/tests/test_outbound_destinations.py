import ipaddress
import socket
from unittest.mock import MagicMock, patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, override_settings

from economy.email_backend import EmailBackend
from economy.email_config import verify_smtp
from economy.net import require_global_destination


def _addrinfo(ip, port=443):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 0, "", (ip, port))]


class OutboundDestinationPolicyTests(SimpleTestCase):
    @patch(
        "economy.net.socket.getaddrinfo",
        return_value=_addrinfo("8.8.8.8"),
    )
    def test_public_destination_is_accepted(self, _getaddrinfo):
        addresses = require_global_destination("smtp.example.test", 587)
        self.assertEqual(addresses, [ipaddress.ip_address("8.8.8.8")])

    @patch(
        "economy.net.socket.getaddrinfo",
        return_value=_addrinfo("10.0.0.5"),
    )
    def test_private_destination_is_rejected(self, _getaddrinfo):
        with self.assertRaises(ValueError):
            require_global_destination("smtp.internal.test", 587)

    @override_settings(SMTP_ALLOW_PRIVATE_DESTINATIONS=True)
    def test_smtp_private_escape_hatch_allows_lan_host(self):
        with (
            patch(
                "economy.email_config.require_global_destination",
                return_value=[ipaddress.ip_address("10.0.0.5")],
            ) as check_destination,
            patch("economy.email_config.socket.create_connection"),
            patch(
                "economy.email_config._PinnedSMTP.getreply",
                return_value=(220, b"ready"),
            ),
            patch("economy.email_config._PinnedSMTP.starttls") as starttls,
            patch("economy.email_config._PinnedSMTP.login") as login,
            patch("economy.email_config._PinnedSMTP.__exit__", return_value=False),
        ):
            verify_smtp(
                {
                    "host": "smtp.lan.test",
                    "port": 587,
                    "security": "tls",
                    "username": "user",
                    "password": "pass",
                }
            )

        check_destination.assert_called_once_with(
            "smtp.lan.test",
            587,
            allow_private=True,
        )
        starttls.assert_called_once()
        login.assert_called_once_with("user", "pass")

    @override_settings(SMTP_ALLOW_PRIVATE_DESTINATIONS=False)
    @patch(
        "economy.net.socket.getaddrinfo",
        return_value=_addrinfo("169.254.169.254"),
    )
    def test_smtp_verify_blocks_link_local_metadata_targets(self, _getaddrinfo):
        with self.assertRaises(OSError):
            verify_smtp(
                {
                    "host": "metadata.example.test",
                    "port": 587,
                    "security": "tls",
                    "username": "user",
                    "password": "pass",
                }
            )

    @override_settings(SMTP_ALLOW_PRIVATE_DESTINATIONS=False)
    @patch(
        "economy.email_config.require_global_destination",
        return_value=[ipaddress.ip_address("8.8.8.8")],
    )
    @patch("economy.email_config.socket.create_connection")
    def test_smtp_send_connects_to_the_checked_address(self, create_connection, _check):
        connection_class = EmailBackend(
            host="smtp.example.test",
            port=587,
            username="user",
            password="pass",
            use_tls=False,
        ).connection_class
        with patch.object(connection_class, "getreply", return_value=(220, b"ready")):
            connection_class(
                "smtp.example.test",
                587,
                local_hostname="kin.example.test",
                timeout=15,
            )
        create_connection.assert_called_once_with(("8.8.8.8", 587), 15, None)

    @override_settings(SMTP_ALLOW_PRIVATE_DESTINATIONS=False)
    @patch(
        "economy.email_config.require_global_destination",
        side_effect=ValueError("private destination"),
    )
    def test_smtp_backend_rejects_a_destination_before_connecting(self, _check):
        backend = EmailBackend(
            host="smtp.example.test",
            port=587,
            username="user",
            password="pass",
            use_tls=False,
        )
        with self.assertRaises(OSError):
            backend.open()

    @patch(
        "economy.email_config.require_global_destination",
        return_value=[ipaddress.ip_address("8.8.8.8")],
    )
    @patch("economy.email_config.socket.create_connection")
    def test_smtp_ssl_preserves_hostname_for_certificate_validation(
        self,
        create_connection,
        _check,
    ):
        context = MagicMock()
        context.wrap_socket.return_value = object()
        connection_class = EmailBackend(
            host="smtp.example.test",
            port=465,
            username="user",
            password="pass",
            use_tls=False,
            use_ssl=True,
        ).connection_class
        with patch.object(connection_class, "getreply", return_value=(220, b"ready")):
            connection_class(
                "smtp.example.test",
                465,
                local_hostname="kin.example.test",
                timeout=15,
                context=context,
            )
        create_connection.assert_called_once_with(("8.8.8.8", 465), 15, None)
        context.wrap_socket.assert_called_once_with(
            create_connection.return_value,
            server_hostname="smtp.example.test",
        )


class PushDestinationResolutionTests(SimpleTestCase):
    @patch(
        "economy.models.require_global_destination",
        side_effect=ValueError("private"),
    )
    def test_push_hostname_resolving_to_private_is_rejected(self, _require):
        import base64

        from economy.models import validate_push_subscription_data

        p256dh = base64.urlsafe_b64encode(b"\x04" + b"p" * 64).rstrip(b"=").decode()
        auth = base64.urlsafe_b64encode(b"a" * 16).rstrip(b"=").decode()
        with self.assertRaises(ValidationError):
            validate_push_subscription_data(
                "https://evil.example.test/push",
                p256dh,
                auth,
            )
