"""Self-test for the ranking server (web.py).

    python -m unittest popn.test_web -v            (from the repo root)

ClientRanking is written from the client's parser, not from web.py: count
the '\\n', parse n-1 records with strtok on TAB/LF.
"""
import http.client
import os
import tempfile
import threading
import unittest

from . import model, web
from http.server import ThreadingHTTPServer


def client_parse(body, cat):
    """The client's view of a ranking body: a list of field lists."""
    n = body.count(b"\n")
    if n < 1:
        raise AssertionError("body has no newline: the client mallocs (n-1)*0x38 < 0")
    toks = [t for t in body.replace(b"\t", b"\n").split(b"\n") if t]  # strtok merges runs
    width = {"division": 4, "chara": 3, "attack": 3}.get(cat, 6)
    recs = [toks[i:i + width] for i in range(0, (n - 1) * width, width)]
    for r in recs:
        if len(r) != width:
            raise AssertionError("short record (atoi(NULL) on the client): %r" % r)
    return recs


def char(cid, name, plays, wins, losses, points, hiscore, pref):
    c = model.Character(cid, name, stats=[plays, wins, losses, 0, points, hiscore],
                        flags=[0, pref, 1])
    c.recompute_rank()
    return c


CHARS = [
    char(1, "POPN1", 20, 15, 5, 500, 61000, 12),
    char(2, "ぽっぷ", 12, 4, 8, 200, 25000, 6),
    char(3, "Bob", 0, 0, 0, 0, 0, 0),                # never played: not listed
    char(4, "Tied", 20, 15, 5, 500, 30000, 12),
]
CHARS[0].battle["balls_total"], CHARS[1].battle["balls_total"] = 900, 1400
CHARS[0].battle["max_chain"] = 5
PICKS = {"chara": {"22": {"games": 30, "wins": 9}, "3": {"games": 10, "wins": 1}},
         "attack": {"49": {"games": 1, "wins": 0}, "0": {"games": 2, "wins": 2}}}


def body(cat, lang="j", chars=CHARS):
    return web.ranking_body(cat, lang, (chars, PICKS))


class RankingBody(unittest.TestCase):
    def test_every_category_parses(self):
        for cat in web.RANKINGS:
            for lang in "je":
                recs = client_parse(body(cat, lang), cat)
                self.assertTrue(recs, cat)
                for r in recs:
                    self.assertLessEqual(len(r[2 if len(r) == 6 else 1]), web.NAME_BYTES)

    def test_empty_state_is_one_newline(self):
        for cat in web.RANKINGS:
            self.assertEqual(web.ranking_body(cat, "j", ([], {})), b"\n")

    def test_usage_shares(self):
        recs = client_parse(body("chara"), "chara")
        self.assertEqual(recs, [[b"1", b"22", b"7500"], [b"2", b"3", b"2500"]])
        recs = client_parse(body("attack"), "attack")
        self.assertEqual(recs, [[b"1", b"0", b"6666"], [b"2", b"49", b"3333"]])

    def test_usage_leaves_out_what_the_client_cannot_show(self):
        """Ids from 50 have no portrait, and a rate of 0 ends the client's table."""
        table = {"1": {"games": 20000}, "2": {"games": 1}, "50": {"games": 9}, "7": {"games": 0}}
        self.assertEqual(web.pick_standings(table), [(1, 1, 9999, 20000)])

    def test_balls_cleared(self):
        recs = client_parse(body("dtama"), "dtama")
        self.assertEqual([(r[1], r[3]) for r in recs], [(b"2", b"1400"), (b"1", b"900")])

    def test_state_file(self):
        """The page reads what the gate wrote, the pick tables included."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "accounts.json")
            self.assertEqual(web.load_state(path), ([], {}))
            st = model.ServerState(path)
            c = st.add_character("alice", "ALICE", stats=[1, 1, 0, 0, 30, 0])
            st.record_battle(c, {"outcome": 4, "chara": 22, "ball": 5, "atk": 1, "score": 9,
                                 "drops": 2, "balls": 77, "max_chain": 3})
            st.save()
            state = web.load_state(path)
            self.assertEqual(web.ranking_body("chara", "e", state), b"1\t22\t10000\n\n")
            self.assertEqual(web.ranking_body("attack", "e", state), b"1\t5\t10000\n\n")
            self.assertIn(b"\t77\t", web.ranking_body("dtama", "e", state))
            self.assertEqual(model.ServerState(path).attack, {"5": {"games": 1, "wins": 1}})

    def test_points_order_ties_and_fields(self):
        recs = client_parse(body("point", "j"), "point")
        self.assertEqual([r[1] for r in recs], [b"1", b"4", b"2"])
        self.assertEqual([r[0] for r in recs], [b"1", b"1", b"3"])   # tie shares a place
        self.assertEqual(recs[0][3], b"500")
        self.assertEqual(int(recs[0][4]), CHARS[0].flags[model.RANK])
        self.assertEqual(recs[0][5], "東京都".encode("euc_jp"))
        self.assertEqual(recs[2][2], "ぽっぷ".encode("euc_jp"))

    def test_english_prefectures_fit(self):
        for p in web.PREFS_EN:
            self.assertLessEqual(len(p), web.PREF_BYTES)
        recs = client_parse(body("kati", "e"), "kati")
        self.assertEqual(recs[0][5], b"Tokyo")

    def test_win_rate_in_ten_thousandths(self):
        recs = client_parse(body("pwin", "j"), "pwin")
        self.assertEqual(recs[0][3], b"7500")

    def test_max_chain(self):
        chars = [char(1, "A", 5, 3, 2, 0, 0, 0), char(2, "B", 5, 3, 2, 0, 0, 0),
                 char(3, "C", 5, 3, 2, 0, 0, 0)]
        chars[0].battle["max_chain"], chars[1].battle["max_chain"] = 4, 9
        recs = client_parse(body("chain", "j", chars), "chain")
        self.assertEqual([(r[1], r[3]) for r in recs], [(b"2", b"9"), (b"1", b"4")])

    def test_battle_round_trip(self):
        c = char(1, "A", 1, 1, 0, 0, 0, 0)
        c.battle["max_chain"] = 7
        self.assertEqual(model.Character.from_json(c.to_json()).battle["max_chain"], 7)
        self.assertEqual(model.Character.from_json({"id": 2, "name": "old"}).battle["games"], 0)

    def test_division(self):
        recs = client_parse(body("division", "j"), "division")
        self.assertEqual(recs[0], [b"1", "東京都".encode("euc_jp"), b"1000", b"2"])

    def test_bad_names_never_break_fields(self):
        c = char(9, "a\tb\nc", 1, 1, 0, 30, 0, 99)
        recs = client_parse(body("play", "j", [c]), "play")
        self.assertEqual(recs[0][2], b"a b c")

    def test_routes(self):
        self.assertEqual(web.ranking_request("/rankap/rank_dan.html"), ("dan", "j"))
        self.assertEqual(web.ranking_request("/e/division.html"), ("division", "e"))
        self.assertEqual(web.ranking_request("/j/point.html"), ("point", "j"))
        self.assertIsNone(web.ranking_request("/e/nope.html"))
        self.assertIsNone(web.ranking_request("/x/dan.html"))


class Http(unittest.TestCase):
    def test_round_trip(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            for path in ("/e/dan.html", "/rankap/rank_point.html", "/whatever"):
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
                conn.request("GET", path, headers={"User-Agent": "PUZZLEDAMA-PS2/KONAMISTD"})
                r = conn.getresponse()
                body = r.read()
                self.assertEqual(r.status, 200)
                self.assertEqual(int(r.getheader("Content-Length")), len(body))
                self.assertTrue(body.endswith(b"\n"))
                conn.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
