"""Security regressions for the authenticated, encrypted relay protocol."""
import base64
import copy
import unittest
from unittest.mock import patch

from relay_agent import secure


class RelayCrypto(unittest.TestCase):
    def pair(self, secret="a" * 64, agent="device-1"):
        client_private, hello = secure._hello()
        hello.update(agent_id=agent, mode="auth")
        server_private, response = secure._hello()
        psk = secure.credential_secret(secret)
        client = secure._session(client_private, hello, response, psk, True)
        server = secure._session(server_private, hello, response, psk, False)
        return client, server, (client_private, server_private, hello, response)

    def test_both_directions_unicode_repeated_content_and_distinct_devices(self):
        client, server, _ = self.pair()
        message = {"type": "http", "body": "账号密钥\u0000\u00ff", "headers": [["Cookie", "private-value"]]}
        frames = []
        for _ in range(20):
            frame = client.seal(message)
            frames.append(frame)
            self.assertNotIn(b"private-value", frame)
            self.assertEqual(server.open(frame), message)
            self.assertEqual(client.open(server.seal(message)), message)
        self.assertEqual(len(set(frames)), 20)
        other, other_server, _ = self.pair(secret="b" * 64, agent="device-2")
        other_frame = other.seal(message)
        self.assertNotEqual(other_frame, frames[0])
        self.assertEqual(other_server.open(other_frame), message)

    def test_ciphertext_header_tag_and_plaintext_tampering_close_session(self):
        for position in (0, 4, 11, 12, -1):
            with self.subTest(position=position):
                client, server, _ = self.pair()
                frame = client.seal({"type": "heartbeat"})
                modified = bytearray(frame)
                modified[position] ^= 1
                with self.assertRaises(secure.RelayProtocolError):
                    server.open(bytes(modified))
                with self.assertRaises(secure.RelayProtocolError):
                    server.open(frame)
                with self.assertRaises(secure.RelayProtocolError):
                    server.seal({"type": "heartbeat_ack"})
        for plaintext in ('{"type":"http"}', b'{"type":"http"}', b"TVK3", None):
            _, server, _ = self.pair()
            with self.assertRaises(secure.RelayProtocolError):
                server.open(plaintext)

    def test_replay_reordering_reflection_and_cross_session_packets_are_rejected(self):
        client, server, _ = self.pair()
        frame = client.seal({"type": "heartbeat"})
        self.assertEqual(server.open(frame), {"type": "heartbeat"})
        with self.assertRaises(secure.RelayProtocolError):
            server.open(frame)
        client, server, _ = self.pair()
        client.seal({"first": True})
        with self.assertRaises(secure.RelayProtocolError):
            server.open(client.seal({"second": True}))
        client, _, _ = self.pair()
        with self.assertRaises(secure.RelayProtocolError):
            client.open(client.seal({"reflection": True}))
        old, _, _ = self.pair()
        _, new_server, _ = self.pair()
        with self.assertRaises(secure.RelayProtocolError):
            new_server.open(old.seal({"old_connection": True}))

    def test_wrong_auth_key_or_changed_handshake_cannot_decrypt(self):
        for field in ("agent_id", "mode", "nonce", "public_key", "secret"):
            with self.subTest(field=field):
                client, _, (_, server_private, hello, response) = self.pair()
                changed = copy.deepcopy(hello)
                psk = secure.credential_secret("a" * 64)
                if field == "secret":
                    psk = secure.credential_secret("b" * 64)
                elif field == "agent_id":
                    changed[field] = "device-2"
                elif field == "mode":
                    changed[field] = "pair"
                else:
                    changed[field] = secure._hello()[1][field]
                server = secure._session(server_private, changed, response, psk, False)
                with self.assertRaises(secure.RelayProtocolError):
                    server.open(client.seal({"credential": "never expose this"}))

    def test_handshake_rejects_legacy_versions_extra_secret_fields_and_null_keys(self):
        private, hello = secure._hello()
        hello.update(agent_id="device-1", mode="auth")
        self.assertEqual(secure.validate_hello(hello, client=True), hello)
        for changes in ({"version": 2}, {"version": True}, {"auth_key": "a" * 64},
                        {"agent_id": "bad id"}, {"mode": "legacy"}, {"nonce": "bad"}):
            with self.subTest(changes=changes), self.assertRaises(secure.RelayProtocolError):
                secure.validate_hello(dict(hello, **changes), client=True)
        _, response = secure._hello()
        response["public_key"] = base64.b64encode(bytes(32)).decode()
        with self.assertRaises(secure.RelayProtocolError):
            secure._session(private, hello, response, secure.credential_secret("a" * 64), True)

    def test_message_limits_fail_before_encryption_and_never_wrap_counter(self):
        client, server, _ = self.pair()
        with patch.object(secure, "MAX_PLAINTEXT", 16):
            with self.assertRaises(secure.RelayProtocolError):
                client.seal({"large": "x" * 30})
        self.assertEqual(server.open(client.seal({"ok": True})), {"ok": True})
        client._sent = 2 ** 64
        with self.assertRaises(secure.RelayProtocolError):
            client.seal({"overflow": True})


if __name__ == "__main__":
    unittest.main()
