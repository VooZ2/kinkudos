import json
import os
import smtplib
import socket
import ssl
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings

from economy.net import require_global_destination


# Avoid a second DNS lookup after validation, which could rebind the destination.
def _connect_to_checked_addresses(addresses, port, timeout, source_address):
    last_error = None
    for address in addresses:
        try:
            return socket.create_connection(
                (str(address), port),
                timeout,
                source_address,
            )
        except OSError as exc:
            last_error = exc
    if last_error is not None:
        raise last_error
    raise OSError("No checked SMTP destination is available.")


def _checked_smtp_addresses(host, port):
    try:
        return require_global_destination(
            host,
            port,
            allow_private=settings.SMTP_ALLOW_PRIVATE_DESTINATIONS,
        )
    except ValueError as exc:
        raise OSError("SMTP destination is not allowed.") from exc


class _PinnedSMTP(smtplib.SMTP):
    def __init__(self, host, port=0, **kwargs):
        self.pinned_addresses = _checked_smtp_addresses(host, port)
        super().__init__(host, port, **kwargs)

    def _get_socket(self, host, port, timeout):
        if timeout is not None and not timeout:
            raise ValueError("Non-blocking socket (timeout=0) is not supported")
        return _connect_to_checked_addresses(
            self.pinned_addresses,
            port,
            timeout,
            self.source_address,
        )


class _PinnedSMTP_SSL(smtplib.SMTP_SSL):
    def __init__(self, host, port=0, **kwargs):
        self.pinned_addresses = _checked_smtp_addresses(host, port)
        super().__init__(host, port, **kwargs)

    def _get_socket(self, host, port, timeout):
        if timeout is not None and not timeout:
            raise ValueError("Non-blocking socket (timeout=0) is not supported")
        connection = _connect_to_checked_addresses(
            self.pinned_addresses,
            port,
            timeout,
            self.source_address,
        )
        return self.context.wrap_socket(connection, server_hostname=host)


def smtp_connection_class(security):
    return _PinnedSMTP_SSL if security == "ssl" else _PinnedSMTP


def smtp_config():
    path = Path(settings.SMTP_CONFIG_PATH)
    if path.is_file():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = {}
        if stored:
            return stored
    return {
        "enabled": settings.EMAIL_ENABLED,
        "host": settings.EMAIL_HOST,
        "port": settings.EMAIL_PORT,
        "security": (
            "ssl" if settings.EMAIL_USE_SSL else "tls" if settings.EMAIL_USE_TLS else "none"
        ),
        "username": settings.EMAIL_HOST_USER,
        "password": settings.EMAIL_HOST_PASSWORD,
        "from_email": settings.DEFAULT_FROM_EMAIL,
        "feedback_email": settings.FEEDBACK_EMAIL,
    }


def public_smtp_config():
    config = smtp_config()
    return {
        "enabled": bool(config.get("enabled")),
        "host": str(config.get("host", "")),
        "port": int(config.get("port", 587)),
        "security": str(config.get("security", "tls")),
        "username": str(config.get("username", "")),
        "from_email": str(config.get("from_email", "")),
        "feedback_email": str(config.get("feedback_email", "")),
        "password_configured": bool(config.get("password")),
    }


def verify_smtp(config):
    context = ssl.create_default_context()
    client_class = smtp_connection_class(config["security"])
    connection_options = {"context": context} if config["security"] == "ssl" else {}
    with client_class(
        config["host"],
        config["port"],
        timeout=15,
        **connection_options,
    ) as client:
        if config["security"] == "tls":
            client.starttls(context=context)
        client.login(config["username"], config["password"])


def save_smtp_config(config):
    path = Path(settings.SMTP_CONFIG_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    values = {
        "enabled": bool(config["enabled"]),
        "host": config["host"].strip(),
        "port": int(config["port"]),
        "security": config["security"],
        "username": config["username"].strip(),
        "password": config["password"],
        "from_email": config["from_email"].strip(),
        "feedback_email": config["feedback_email"].strip(),
    }
    with NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as temporary:
        json.dump(values, temporary)
        temporary.write("\n")
        temporary_path = Path(temporary.name)
    os.chmod(temporary_path, 0o600)
    temporary_path.replace(path)
