"""Tests for what keeps the gate up and the players connected: list replies that pushes cannot
break, logins that cannot be skipped, state files that survive damage, logs that stay small.

    python -m unittest popn.test_stability -v            (from the repo root)
"""
import glob
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
from unittest import mock

from . import bf, gate, model, relay, wire
from .test_lobby import LOGS, Player


def u32(v):
    return struct.pack(">I", v)


def wait_for(cond, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return bool(cond())


class GateCase(unittest.TestCase):
    def setUp(self):
        self.env = {k: os.environ.get(k) for k in ("POPN_AUTH_DB", "POPN_AUTH_OPEN", "POPN_FAKE_CHAR")}
        os.environ["POPN_AUTH_OPEN"] = "1"
        os.environ.pop("POPN_AUTH_DB", None)
        os.environ.pop("POPN_FAKE_CHAR", None)
        model.init(None)
        gate.LOBBY.clear()
        self.players = []

    def tearDown(self):
        for p in self.players:
            p.sock.close()
        for p in self.players:
            p.thread.join(5)
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def player(self, ip, login=None, name=None):
        p = Player(ip)
        self.players.append(p)
        if login:
            p.login_and_enter(login, name or login.upper())
        return p

    def login(self, p, login_id, password, challenge=True):
        chal = b""
        if challenge:
            p.send(0x4003)
            chal = p.expect(0x4004)
        p.send(0x4007, bf.encrypt_payload(bytes([1]) + login_id.encode().ljust(0x100, b"\0")
                                          + gate.login_digest(login_id, chal, password)))
        return p.status(0x4008)

    def match(self):
        """Two players in one room with a battle running."""
        a, b = self.player("10.0.0.1", "alice"), self.player("10.0.0.2", "bob")
        a.send(0x4300, b"\0" + b"ROOM".ljust(32, b"\0") + bytes([1, 2]))
        rid = a.status(0x4301)
        b.send(0x4309, u32(rid) + b"\0")
        self.assertEqual(b.status(0x430A), rid)
        a.send(0x4517)
        self.assertEqual(a.status(0x4518), 0)
        self.assertEqual(b.status(0x4518), 0)
        return a, b


class ListTest(GateCase):
    def test_pushes_never_split_a_user_list(self):
        """The client counts its roster: 0x4400 adds one, 0x4401 takes one away, and 0x4405 is
        dropped (error -9999 after 15 s) unless the count equals 0x4403's."""
        a = self.player("10.0.0.1", "alice")
        others = [self.player("10.0.0.%d" % n, "p%d" % n) for n in range(2, 5)]
        stop = threading.Event()

        def churn(p):
            while not stop.is_set():
                p.send(0x4204)
                p.status(0x4205)
                p.send(0x4202, u32(0))
                p.status(0x4203)
                p.inbox.clear()
                time.sleep(0.01)

        threads = [threading.Thread(target=churn, args=(p,), daemon=True) for p in others]
        for t in threads:
            t.start()
        try:
            a.inbox.clear()
            count, bad = 0, []
            for _ in range(60):
                a.send(0x4402)
                done = False
                while not done:
                    while not a.inbox:
                        a._pump()
                    op, body = a.inbox.pop(0)
                    if op == 0x4403:
                        expected, count = struct.unpack(">I", body)[0], 0
                    elif op == 0x4404:
                        count += len(body) // 71
                    elif op == 0x4400:
                        count += 1
                    elif op == 0x4401:
                        count -= 1
                    elif op == 0x4405:
                        done = True
                        if count != expected:
                            bad.append((expected, count))
            self.assertEqual(bad, [])
        finally:
            stop.set()
            for t in threads:
                t.join(10)

    def test_a_stuck_console_does_not_hold_up_the_others(self):
        """A console that stops reading must cost only itself."""
        a, b = self.player("10.0.0.1", "alice"), self.player("10.0.0.2", "bob")
        stuck = self.player("10.0.0.3", "carl")
        stuck.session.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 2048)
        stuck.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
        body = b"\0" + b"\xff" * 4 + b"x" * 120
        for _ in range(1500):                       # stuck never reads any of it
            a.send(0x4408, body)
            a.expect(0x4408)
            b.expect(0x4408)


class LoginTest(GateCase):
    def test_password_cannot_be_skipped(self):
        """0x4007 without 0x4003: there is no challenge to check, so no login."""
        model.STATE.issue_account("victim", "secret22")
        p = self.player("10.0.0.9")
        self.assertEqual(self.login(p, "victim", "whatever", challenge=False), gate.ERR_LOGIN)
        self.assertEqual(self.login(p, "victim", "secret22"), 0)

    def test_only_your_own_character(self):
        a = self.player("10.0.0.1", "alice")
        p = self.player("10.0.0.9")
        self.assertEqual(self.login(p, "mallory", "x"), 0)
        p.send(0x4106, u32(a.uid))
        self.assertLess(p.status(0x4107), 0)
        p.send(0x4202, u32(0))
        self.assertLess(p.status(0x4203), 0)

    def test_refused_login_leaves_no_account(self):
        os.environ.pop("POPN_AUTH_OPEN")
        p = self.player("10.0.0.9")
        self.assertEqual(self.login(p, "stranger", "x"), gate.ERR_LOGIN)
        self.assertEqual(model.STATE.accounts, {})

    def test_undecodable_login_id(self):
        """An id that is not Shift-JIS is a wrong login, not a crashed session."""
        model.STATE.issue_account("�", "pw")
        p = self.player("10.0.0.9")
        p.send(0x4003)
        p.expect(0x4004)
        p.send(0x4007, bf.encrypt_payload(b"\1" + b"\x81".ljust(0x100, b"\0") + b"\0" * 16))
        self.assertEqual(p.status(0x4008), gate.ERR_LOGIN)

    def test_a_name_belongs_to_one_account(self):
        def create(p, name):
            p.send(0x4100, bf.encrypt_payload(name.ljust(32, b"\0") + struct.pack(">II", 1, 1) + b"\0\0\0"))
            return p.status(0x4101)

        a, b = self.player("10.0.0.1"), self.player("10.0.0.2")
        self.login(a, "alice", "x")
        self.login(b, "bob", "x")
        self.assertEqual(create(a, b"MIMI"), 0)
        self.assertEqual(create(b, b"MIMI"), gate.ERR_NAME_TAKEN)
        self.assertEqual(create(b, b"NYAMI"), 0)

    def test_a_sixth_character_never_deletes_the_first(self):
        p = self.player("10.0.0.1")
        self.assertEqual(self.login(p, "alice", "x"), 0)
        got = []
        for n in range(6):
            p.send(0x4100, bf.encrypt_payload(b"C%d" % n + b"\0" * 30 + struct.pack(">II", 1, 1) + b"\0\0\0"))
            got.append(p.status(0x4101))
        self.assertEqual(got[:5], [0] * 5)
        self.assertLess(got[5], 0)
        self.assertEqual([c.name for c in model.STATE.accounts["alice"].characters],
                         ["C0", "C1", "C2", "C3", "C4"])


class MatchTest(GateCase):
    def result(self, p, code, winner):
        p.send(0x4519, bytes([code]) + u32(winner))
        self.assertEqual(p.status(0x451A), 0)

    def plays(self, *players):
        return [model.STATE.character(p.uid).stats[:3] for p in players]

    def test_a_result_counts_once(self):
        a, b = self.match()
        self.result(a, 0x20, a.uid)
        self.result(a, 0x20, a.uid)
        self.assertEqual(self.plays(a, b), [[1, 1, 0], [1, 0, 1]])

    def test_a_winner_outside_the_room_counts_for_no_one(self):
        a, b = self.match()
        self.result(a, 0x20, 9999)
        self.assertEqual(self.plays(a, b), [[0, 0, 0], [0, 0, 0]])

    def test_result_still_counts_after_the_guest_aborts(self):
        """The guest's battle can end on a dropped link (0x4501) as the owner reports the result."""
        a, b = self.match()
        b.send(0x4501)
        self.assertEqual(b.status(0x4503), 0)
        self.result(a, 0x20, a.uid)
        self.assertEqual(self.plays(a, b), [[1, 1, 0], [1, 0, 1]])

    def test_opponent_gone_after_the_match_releases_the_list(self):
        a, b = self.match()
        self.result(a, 0x20, a.uid)
        self.assertEqual(b.status(0x451A), 0)
        a.send(0x4508, bytes(124))
        self.assertEqual(a.status(0x450A), 0)
        b.sock.close()
        t = time.monotonic()
        a.send(0x4402)
        a.expect(0x4405)
        self.assertLess(time.monotonic() - t, gate.POST_MATCH_HOLD - 1)


class ClientSave:
    """The unlock masks of the client's save data and what it does with 0x451e, written from
    the client, not from model.py."""
    def __init__(self):
        self.battle, self.solo, self.balls, self.bgm = 0xF, 0xFF, 0x55FF, 0x205   # a new save

    @staticmethod
    def records(body):
        assert len(body) % 12 == 0 and len(body) // 12 <= 16
        return [struct.unpack_from(">III", body, i) for i in range(0, len(body), 12)]

    def login(self, body):
        for kind, index, _ in self.records(body):
            if kind == 0 and not self.solo >> index & 1:
                self.solo |= 1 << index
                self.balls |= 1 << index * 2
            elif kind == 1:
                self.bgm |= 1 << index

    def result(self, body, points):
        for kind, index, need in self.records(body):
            if kind == 0 and points >= need:
                self.battle |= 1 << index
        for i in range(25):
            if self.battle >> i & 1:
                self.balls |= 1 << i * 2 + 1


class RewardTest(GateCase):
    # what 0x172200-0x172d70 unlocks in the offline modes
    OFFLINE_CHARACTERS = {8, 9, 10, 12, 14, 15, 16, 17, 18, 21, 22}
    OFFLINE_BGM = {1, 6, 7, 8}

    def fetch(self, points):
        model.STATE.add_character("alice", "A", stats=[0, 0, 0, 0, points, 0])
        p = self.player("10.0.0.1")
        self.assertEqual(self.login(p, "alice", "pw"), 0)
        p.send(0x451D)
        return p.expect(0x451E)

    def test_new_player(self):
        save = ClientSave()
        save.login(self.fetch(0))
        self.assertEqual({i for i in range(25) if save.solo >> i & 1} | self.OFFLINE_CHARACTERS,
                         set(range(25)))
        self.assertEqual((save.battle, save.bgm), (0xF, 0x205))     # nothing earned yet

    def test_switched_off(self):
        with mock.patch.dict(os.environ, {"POPN_REWARDS": "0"}):
            self.assertEqual(self.fetch(1000), b"")

    def test_every_reward_can_be_earned(self):
        body = self.fetch(1000)
        save = ClientSave()
        save.login(body)
        save.result(body, 1000)
        online = set(range(8, 25)) - self.OFFLINE_CHARACTERS
        self.assertEqual({i for i in range(4, 25) if save.battle >> i & 1}, online)
        self.assertEqual({i for i in range(9) if save.bgm >> i & 1} | self.OFFLINE_BGM, set(range(9)))
        for i in online:
            self.assertEqual(save.balls >> i * 2 & 3, 3)

    def test_points_open_characters_one_by_one(self):
        body = self.fetch(0)
        save = ClientSave()
        save.result(body, 99)
        self.assertEqual(save.battle, 0xF)
        save.result(body, 100)
        self.assertEqual(save.battle, 0xF | 1 << 11)


class StateFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "accounts.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_damaged_file_is_never_overwritten(self):
        st = model.ServerState(self.path)
        st.add_character("alice", "ALICE")
        model.ServerState(self.path)                 # a clean start keeps a copy
        with open(self.path, "r+b") as f:
            f.truncate(os.path.getsize(self.path) // 2)
        damaged = open(self.path, "rb").read()
        st = model.ServerState(self.path)
        self.assertIn("alice", st.accounts)          # from the copy
        st.add_character("bob", "BOB")
        kept = [p for p in glob.glob(self.path + ".*") if open(p, "rb").read() == damaged]
        self.assertEqual(len(kept), 1)
        self.assertEqual(set(model.ServerState(self.path).accounts), {"alice", "bob"})

    def test_damaged_file_and_no_copy(self):
        with open(self.path, "w") as f:
            f.write('{"accounts": {"alice"')
        st = model.ServerState(self.path)
        st.add_character("bob", "BOB")
        self.assertTrue([p for p in glob.glob(self.path + ".*")
                         if open(p).read() == '{"accounts": {"alice"'])


class LogTest(GateCase):
    def test_a_port_check_leaves_no_log(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = socket.socketpair()
            t = threading.Thread(target=gate.Session(b, ("10.9.9.9", 1), d).run, daemon=True)
            t.start()
            a.close()
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertEqual([f for f in os.listdir(d) if f.startswith("s-")], [])

    def test_a_full_disk_does_not_stop_the_gate(self):
        """No log can be written (here: no such directory): sessions still work."""
        a, b = socket.socketpair()
        a.settimeout(5)
        s = gate.Session(b, ("10.9.9.9", 1), os.path.join(LOGS, "missing", "dir"))
        t = threading.Thread(target=s.run, daemon=True)
        t.start()
        a.sendall(wire.build(0x4003, 1))
        self.assertTrue(a.recv(100))
        a.close()
        t.join(5)


class RelayRetryTest(unittest.TestCase):
    def setUp(self):
        self.relay = relay.Relay(log=lambda *a: None)
        self.srv = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=self.relay.serve_on, args=(self.srv,), daemon=True).start()

    def tearDown(self):
        self.srv.close()

    def test_a_console_is_not_paired_with_its_own_old_connection(self):
        """A sends its first block, times out and dials again before B arrives."""
        self.relay.expect("m", "10.0.0.1")
        self.relay.expect("m", "10.0.0.2")
        ends = []
        for ip in ("10.0.0.1", "10.0.0.1", "10.0.0.2"):
            mine, theirs = socket.socketpair()
            mine.settimeout(3)
            ends.append(mine)
            mine.sendall(ip.encode() + (b"-new" if len(ends) > 1 else b"-old"))
            threading.Thread(target=self.relay.handle, args=(_Tcp(theirs), (ip, 1)), daemon=True).start()
            time.sleep(0.2)
        self.assertEqual(ends[2].recv(100), b"10.0.0.1-new")
        self.assertEqual(ends[1].recv(100), b"10.0.0.2-new")
        for s in ends:
            s.close()

    def test_an_accept_error_does_not_end_the_relay(self):
        class Flaky:
            def __init__(self, srv):
                self.srv, self.failed = srv, False

            def accept(self):
                if not self.failed:
                    self.failed = True
                    raise OSError(24, "Too many open files")
                return self.srv.accept()

            def fileno(self):
                return self.srv.fileno()

        srv = socket.create_server(("127.0.0.1", 0))
        t = threading.Thread(target=self.relay.serve_on, args=(Flaky(srv),), daemon=True)
        t.start()
        s = socket.create_connection(srv.getsockname(), timeout=5)
        self.assertEqual(s.recv(10), b"")            # answered (closed: no match registered)
        self.assertTrue(t.is_alive())
        s.close()
        srv.close()


class _Tcp:
    """A socketpair end that takes the relay's TCP option (AF_UNIX sockets refuse it)."""

    def __init__(self, s):
        self.s = s

    def setsockopt(self, *a):
        pass

    def __getattr__(self, name):
        return getattr(self.s, name)


if __name__ == "__main__":
    unittest.main()
