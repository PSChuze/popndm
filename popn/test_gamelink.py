"""gamelink.py and the gate's routes behind it: the account API the OpenLobby website calls.

    python -m unittest popn.test_gamelink -v            (from the repo root)

The API is started for real on a loopback port and called the way the website calls it: a JSON
POST signed with X-Timestamp and X-Signature = HMAC-SHA256(secret, ts + "\n" + body). In
the friend-finder routes, pop'n has no friend list, so every character is listed
with takes_requests false and empty per-pair lists, and every request is refused.
"""
import json
import time
import unittest
import urllib.error
import urllib.request

from . import gamelink, gate, model

SECRET = b"selftest-gamelink-secret-0123456789abcdef"


class GameLinkTest(unittest.TestCase):
    def setUp(self):
        model.init(None)
        self.saved = gamelink.SECRET
        gamelink.SECRET = SECRET
        self.srv = gamelink.serve({"/v1/verify": gate.link_verify,
                                   "/v1/characters": gate.link_characters,
                                   "/v1/friend-request": gate.link_friend_request},
                                  0, log=lambda m: None)
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        st = model.STATE
        st.issue_account("aoi01", "pass99")
        st.issue_account("ren02", "word42")
        self.a1 = st.add_character("aoi01", "Aoi")
        self.a2 = st.add_character("aoi01", "Mimi")
        self.r1 = st.add_character("ren02", "Ren")
        self.a2.stats = [40, 30, 10, 0, 0, 45000]       # 40 plays, 30 wins, hiscore 45000
        self.a2.recompute_rank()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        gamelink.SECRET = self.saved

    def call(self, path, obj, secret=SECRET, ts=None):
        body = json.dumps(obj).encode()
        ts = str(int(time.time())) if ts is None else ts
        req = urllib.request.Request(self.url + path, data=body, method="POST", headers={
            "Content-Type": "application/json", "X-Timestamp": ts,
            "X-Signature": gamelink.signature(secret, ts, body)})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    def test_unsigned_and_stale_are_refused(self):
        self.assertEqual(self.call("/v1/characters", {"keys": ["aoi01"]}, secret=b"x" * 40)[0], 401)
        self.assertEqual(self.call("/v1/characters", {"keys": ["aoi01"]},
                                   ts=str(int(time.time()) - 3600))[0], 401)

    def test_characters_lists_each_known_login(self):
        code, res = self.call("/v1/characters", {"keys": ["aoi01", "nobody", "ren02", "aoi01", 7],
                                                 "viewer_keys": ["ren02"]})
        self.assertEqual(code, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(sorted(res["accounts"]), ["aoi01", "ren02"])   # unknown and non-string left out
        aoi = res["accounts"]["aoi01"]
        self.assertEqual([(c["id"], c["name"]) for c in aoi], [(self.a1.id, "Aoi"), (self.a2.id, "Mimi")])
        self.assertEqual(aoi[0]["job"], "8 Kyu")                         # a new character: rank 0
        self.assertEqual(aoi[1]["job"], model.RANK_NAMES[model.rank(40, 30, 45000)])
        for c in aoi + res["accounts"]["ren02"]:
            self.assertIs(c["takes_requests"], False)
            self.assertEqual((c["friends_with"], c["pending_with"], c["asked_by"]), ([], [], []))
            self.assertNotIn("level", c)
            self.assertEqual(set(c), {"id", "name", "job", "takes_requests",
                                      "friends_with", "pending_with", "asked_by"})

    def test_characters_shows_no_password_or_profile(self):
        self.a1.extra = {"A": 1234567, "C": 19990101, "D": 3, "E": 1}
        raw = json.dumps(self.call("/v1/characters", {"keys": ["aoi01"]})[1])
        for secret_bit in ("pass99", "1234567", "19990101", "password", "extra"):
            self.assertNotIn(secret_bit, raw)

    def test_deleted_character_is_gone(self):
        model.STATE.delete_character("aoi01", self.a1.id)
        res = self.call("/v1/characters", {"keys": ["aoi01"]})[1]
        self.assertEqual([c["id"] for c in res["accounts"]["aoi01"]], [self.a2.id])

    def test_characters_bad_requests(self):
        for body in ({}, {"keys": "aoi01"}, {"keys": ["k%d" % i for i in range(51)]},
                     {"keys": ["aoi01"], "viewer_keys": "ren02"}):
            self.assertEqual(self.call("/v1/characters", body), (200, {"ok": False, "error": "bad_request"}))
        self.assertEqual(self.call("/v1/characters", {"keys": []}), (200, {"ok": True, "accounts": {}}))

    def test_friend_request_is_refused_with_a_sentence(self):
        code, res = self.call("/v1/friend-request", {"from_key": "aoi01", "from_character": self.a1.id,
                                                     "to_key": "ren02", "to_character": self.r1.id})
        self.assertEqual(code, 200)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "no_friend_list")
        self.assertTrue(res["message"][0].isalpha() and res["message"].endswith("."))

    def test_verify_still_answers(self):
        self.assertEqual(self.call("/v1/verify", {"account": "aoi01", "password": "pass99"})[1],
                         {"ok": True, "account": "aoi01", "key": "aoi01"})


if __name__ == "__main__":
    unittest.main()
