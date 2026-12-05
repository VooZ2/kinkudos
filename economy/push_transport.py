from ipaddress import ip_address
from urllib.parse import urlsplit

from requests import Session
from requests.adapters import HTTPAdapter
from urllib3 import HTTPSConnectionPool

from .net import require_global_destination


class PinnedPushAdapter(HTTPAdapter):
    """Resolve push endpoints once, then connect only to a checked public IP."""

    def __init__(self):
        super().__init__(max_retries=0)
        self._pools = []

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        if proxies and any(proxies.values()):
            raise ValueError("Web Push requests must not use a proxy.")
        if verify is False:
            raise ValueError("Web Push TLS verification cannot be disabled.")

        parsed = urlsplit(request.url)
        hostname = parsed.hostname
        if parsed.scheme.lower() != "https" or not hostname or parsed.fragment:
            raise ValueError("The Web Push endpoint is invalid.")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("The Web Push endpoint is invalid.")

        try:
            address = ip_address(hostname)
            tls_hostname = address.compressed
        except ValueError:
            tls_hostname = hostname.encode("idna").decode("ascii").lower().rstrip(".")
            address = None

        port = parsed.port or 443
        addresses = require_global_destination(tls_hostname, port)
        pinned_address = addresses[0]
        pool = HTTPSConnectionPool(
            host=pinned_address.compressed,
            port=port,
            assert_hostname=tls_hostname,
            server_hostname=tls_hostname,
            maxsize=1,
            block=True,
            retries=False,
        )
        self._pools.append(pool)

        host_header = f"[{tls_hostname}]" if address and address.version == 6 else tls_hostname
        if port != 443:
            host_header = f"{host_header}:{port}"
        request.headers["Host"] = host_header
        return pool

    def close(self):
        for pool in self._pools:
            pool.close()
        self._pools.clear()
        super().close()


class NoRedirectPushSession(Session):
    def __init__(self):
        super().__init__()
        self.trust_env = False
        self.mount("https://", PinnedPushAdapter())
        self.mount("http://", PinnedPushAdapter())

    def post(self, url, **kwargs):
        kwargs["allow_redirects"] = False
        return super().post(url, **kwargs)
