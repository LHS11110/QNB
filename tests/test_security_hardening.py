import base64
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from qnb import auth, identity, ratelimit, store

HAS_FLASK = importlib.util.find_spec("flask") is not None


def current_code(secret, offset=0):
    padded = secret + "=" * ((8 - len(secret) % 8) % 8)
    return auth._totp_at(base64.b32decode(padded), int(time.time()) // 30 + offset)


class TotpReplayGuardTests(unittest.TestCase):
    def test_each_time_step_is_accepted_once_per_secret(self):
        guard = auth.TotpReplayGuard()
        secret, other = auth.generate_totp_secret(), auth.generate_totp_secret()
        code = current_code(secret)
        self.assertTrue(guard.verify(1, secret, code))
        self.assertFalse(guard.verify(1, secret, code))  # replay
        self.assertFalse(guard.verify(1, secret, current_code(secret, -1)))  # older step
        self.assertTrue(guard.verify(1, other, current_code(other)))  # a new secret starts afresh
        self.assertFalse(guard.verify(2, secret, "000000" if code != "000000" else "111111"))


class LimiterTests(unittest.TestCase):
    def test_blocks_after_limit_and_clear_resets(self):
        limiter = ratelimit.Limiter(2, 60, "too many.")
        limiter.check("a")
        limiter.hit("a")
        limiter.hit("a")
        with self.assertRaises(Exception) as caught:
            limiter.check("b", "a")
        self.assertEqual(caught.exception.status, 429)
        limiter.check("b")
        limiter.clear("a")
        limiter.check("a")


@unittest.skipUnless(HAS_FLASK, "Flask is not installed")
class SecurityHttpTests(unittest.TestCase):
    def setUp(self):
        ratelimit.reset_for_tests()
        self.directory = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"QNB_DATABASE": str(Path(self.directory.name) / "qnb.sqlite3")})
        self.env.start()
        store.initialize()
        from qnb.app import app
        self.app = app

    def tearDown(self):
        self.env.stop()
        self.directory.cleanup()
        ratelimit.reset_for_tests()

    def signup(self, email):
        client = self.app.test_client()
        response = client.post("/api/signup", json={"email": email, "password": "password123"})
        self.assertEqual(response.status_code, 200)
        with store.database() as db:
            db.execute("UPDATE accounts SET email_verified = 1 WHERE email = ?", (email,))
        return client

    def test_password_guessing_is_limited_per_account(self):
        self.signup("victim@example.test")
        attacker = self.app.test_client()
        for _ in range(ratelimit.login_failures.limit):
            self.assertEqual(attacker.post("/api/login", json={
                "email": "victim@example.test", "password": "wrong-password"}).status_code, 401)
        blocked = attacker.post("/api/login", json={"email": "victim@example.test", "password": "password123"})
        self.assertEqual(blocked.status_code, 429)
        # Unknown addresses fail the same way as wrong passwords.
        ratelimit.reset_for_tests()
        unknown = attacker.post("/api/login", json={"email": "nobody@example.test", "password": "password123"})
        self.assertEqual(unknown.status_code, 401)
        self.assertEqual(attacker.post("/api/login", json={
            "email": "victim@example.test", "password": "password123"}).status_code, 200)

    def test_signups_per_address_are_limited(self):
        client = self.app.test_client()
        for index in range(ratelimit.signups.limit):
            self.assertEqual(client.post("/api/signup", json={
                "email": f"user{index}@example.test", "password": "password123"}).status_code, 200)
        self.assertEqual(client.post("/api/signup", json={
            "email": "one-more@example.test", "password": "password123"}).status_code, 429)

    def test_enabled_mfa_cannot_be_replaced_and_codes_cannot_be_replayed_or_guessed(self):
        client = self.signup("mfa@example.test")
        secret = client.post("/api/mfa/setup", json={}).get_json()["secret"]
        code = current_code(secret)
        self.assertEqual(client.post("/api/mfa/enable", json={"code": code}).status_code, 200)
        self.assertEqual(client.post("/api/mfa/setup", json={}).status_code, 409)
        self.assertEqual(store.get_mfa_record(self.account_id("mfa@example.test"))["secret"], secret)
        # The code that enabled MFA cannot be used again to switch it off.
        self.assertEqual(client.post("/api/mfa/disable", json={"code": code}).status_code, 401)
        for _ in range(ratelimit.code_failures.limit - 1):
            client.post("/api/mfa/disable", json={"code": "000000"})
        self.assertEqual(client.post("/api/mfa/disable", json={"code": current_code(secret, 1)}).status_code, 429)

    def account_id(self, email):
        with store.database() as db:
            return db.execute("SELECT id FROM accounts WHERE email = ?", (email,)).fetchone()["id"]

    def test_mcp_token_in_query_string_is_ignored_outside_legacy_sse(self):
        client = self.signup("mcp@example.test")
        token = client.post("/api/mcp-tokens", json={"label": "t"}).get_json()["token"]
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get(f"/api/mcp-tokens?token={token}").status_code, 401)
        self.assertEqual(anonymous.get("/api/mcp-tokens", headers={
            "Authorization": f"Bearer {token}"}).status_code, 200)

    def test_public_origin_overrides_host_header(self):
        client = self.signup("origin@example.test")
        with patch.dict(os.environ, {"QNB_PUBLIC_ORIGIN": "https://qnb.example.test/"}):
            issued = client.post("/api/mcp-pairing", json={}).get_json()
        # The request's Host is "localhost"; the command uses the configured origin instead.
        self.assertIn("curl -fsSL https://qnb.example.test/mcp-install.sh", issued["command"])
        self.assertNotIn("localhost", issued["command"])

    def test_verification_pepper_is_a_stored_random_secret(self):
        with patch.dict(os.environ, {"QNB_SECRET_KEY": ""}):
            pepper = identity._pepper()
            self.assertNotEqual(pepper, "qnb-email-verification")
            self.assertGreaterEqual(len(pepper), 40)
            self.assertEqual(identity._pepper(), pepper)


if __name__ == "__main__":
    unittest.main()
