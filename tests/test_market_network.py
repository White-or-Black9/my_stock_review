import errno
import os
import unittest
from unittest.mock import patch

from stock_review.market.network import configure_session, diagnose


class NetworkTests(unittest.TestCase):
    @patch.dict(
        os.environ,
        {
            "HTTPS_PROXY": "http://private:secret@127.0.0.1:33210",
            "MARKET_DATA_NETWORK_MODE": "env",
        },
        clear=True,
    )
    def test_permission_failure_is_not_proxy_offline_and_credentials_are_hidden(self):
        with (
            patch(
                "socket.create_connection",
                side_effect=PermissionError(errno.EPERM, "Operation not permitted"),
            ),
            patch("socket.getaddrinfo", side_effect=OSError("DNS failed")),
        ):
            result = diagnose()
        self.assertTrue(result["permission_denied"])
        self.assertFalse(result["ready"])
        self.assertNotIn("secret", str(result))
        self.assertNotIn("private", str(result))

    @patch.dict(os.environ, {"MARKET_DATA_NETWORK_MODE": "direct"}, clear=True)
    def test_direct_mode_only_changes_own_session(self):
        import requests

        session = configure_session(requests.Session())
        self.assertFalse(session.trust_env)
