"""Tests for the blockchain and the admin login. Run in the backend folder: python -m unittest -v"""
import copy
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import jwt

APP_FILE = Path(__file__).with_name("app.py").resolve()
ADMIN = {"username": "test-admin", "password": "test-only"}
ADMIN_ROUTES = [
    ("GET", "/data"),
    ("POST", "/add/citizens"),
    ("POST", "/add/taskforce/police"),
    ("PUT", "/update/someone"),
    ("DELETE", "/delete/citizens/1"),
    ("DELETE", "/delete/taskforce/police/1"),
    ("GET", "/emergencies/all"),
    ("POST", "/nodes/register"),
]


def load_app():
    """Load app.py as a separate copy, so that two copies can act as two nodes."""
    spec = importlib.util.spec_from_file_location("ecs_app", APP_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EcsTest(unittest.TestCase):
    def setUp(self):
        # app.py stores its files in the current folder, so work in an empty one
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        env = {"ADMIN_USERNAME": ADMIN["username"], "ADMIN_PASSWORD": ADMIN["password"], "SECRET_KEY": "k" * 64}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ecs = load_app()
        self.client = self.ecs.app.test_client()

    def mine_reports(self, count):
        for number in range(count):
            report = {"sender": "Test", "details": f"Fire {number} – café", "location": [23.0225, 72.5714], "resources": ["Police"]}
            self.assertEqual(self.client.post("/emergencies/new", json=report).status_code, 201)
            self.assertEqual(self.client.post("/mine").status_code, 200)

    def login(self, client=None):
        client = client or self.client
        otp = client.post("/admin/otp/request", json=ADMIN).json["otp_code"]
        token = client.post("/admin/otp/verify", json={"username": ADMIN["username"], "otp": otp}).json["token"]
        return {"Authorization": f"Bearer {token}"}


class ChainTest(EcsTest):
    def test_untouched_chain_is_valid(self):
        self.mine_reports(3)
        result = self.client.get("/nodes/resolve").json
        self.assertEqual(result["length"], 4)
        self.assertTrue(result["valid"])

    def test_changed_report_is_noticed(self):
        self.mine_reports(3)
        self.ecs.blockchain.chain[2]["emergencies"][0]["details"] = "Nothing happened"
        self.assertFalse(self.client.get("/nodes/resolve").json["valid"])

    def test_changed_report_with_new_hash_is_noticed(self):
        self.mine_reports(3)
        chain = copy.deepcopy(self.ecs.blockchain.chain)
        block = chain[2]
        block["emergencies"][0]["details"] = "Nothing happened"
        block.pop("hash")
        block["hash"] = self.ecs.blockchain.hash(block)
        self.assertFalse(self.ecs.blockchain.valid_chain(chain))

    def test_node_takes_over_longer_valid_chain_only(self):
        self.mine_reports(2)
        other = load_app()
        client = other.app.test_client()
        node = {"nodes": ["http://127.0.0.1:5001"]}
        self.assertEqual(client.post("/nodes/register", json=node, headers=self.login(client)).status_code, 201)

        with patch.object(other.requests, "get") as get:
            get.return_value.status_code = 200
            broken = self.client.get("/chain").json
            broken["chain"][1]["emergencies"][0]["details"] = "Changed"
            get.return_value.json.return_value = broken
            self.assertEqual(client.get("/nodes/resolve").json["length"], 1)

            get.return_value.json.return_value = self.client.get("/chain").json
            result = client.get("/nodes/resolve").json
        self.assertEqual((result["message"], result["length"], result["valid"]), ("Chain replaced", 3, True))


class AdminTest(EcsTest):
    def assert_all_refused(self, headers):
        for method, path in ADMIN_ROUTES:
            with self.subTest(route=f"{method} {path}"):
                self.assertEqual(self.client.open(path, method=method, json={}, headers=headers).status_code, 401)

    def token(self, key="k" * 64, **changes):
        claims = {"username": ADMIN["username"], "role": "admin", "exp": int(time.time()) + 60, **changes}
        return {"Authorization": f"Bearer {jwt.encode(claims, key, algorithm='HS256')}"}

    def test_admin_routes_refuse_missing_or_bad_tokens(self):
        for name, headers in {
            "no token": {},
            "nonsense": {"Authorization": "Bearer abc"},
            "wrong key": self.token(key="x" * 64),
            "expired": self.token(exp=int(time.time()) - 1),
            "not an admin": self.token(username="someone"),
            "other role": self.token(role="citizen"),
        }.items():
            with self.subTest(token=name):
                self.assert_all_refused(headers)

    def test_admin_can_manage_users_after_login(self):
        headers = self.login()
        user = {"username": "new-user", "password": "test-only", "fullName": "New User"}
        added = self.client.post("/add/citizens", json=user, headers=headers)
        self.assertEqual(added.status_code, 201)
        self.assertEqual(self.client.put("/update/new-user", json={"fullName": "Changed"}, headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/data", headers=headers).json["citizens"][0]["fullName"], "Changed")
        self.assertEqual(self.client.delete(f"/delete/citizens/{added.json['data']['id']}", headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/data", headers=headers).json["citizens"], [])
        self.assertEqual(self.client.get("/emergencies/all", headers=headers).status_code, 200)

    def test_no_token_without_the_otp(self):
        self.assertNotIn("token", self.client.post("/login", json=ADMIN).json["user"])
        self.client.post("/admin/otp/request", json=ADMIN)
        wrong = self.client.post("/admin/otp/verify", json={"username": ADMIN["username"], "otp": "000000"})
        self.assertEqual(wrong.status_code, 401)
        self.assertNotIn("token", wrong.json)


if __name__ == "__main__":
    unittest.main()
