"""adminport.py - the gate in an OpenLobby admin panel (the panel's admin protocol, olport.py).

Off unless POPN_ADMIN_PORT is set. The panel is then given this address and the token:

  POPN_ADMIN_PORT        the HTTP port, e.g. 5738
  POPN_ADMIN_BIND        default 127.0.0.1; the panel's container reaches the host-networked gate
                         through the Docker bridge, so a host-networked gate binds 172.17.0.1 (a token is then required)
  POPN_ADMIN_TOKEN       the token the panel sends (POL_ADMIN_GAME_POPN_TOKEN on the panel's side)
  POPN_ADMIN_CONTAINERS  the containers its server check covers (comma list), default this
                         compose file's (project "popn")
  POPN_UPDATE_REPO       the GitHub repository whose releases the update notice compares this
                         build with, default PSChuze/popndm; empty turns the notice off

What the panel gets: who is in the lobby and in which room, the rooms, and the totals, all from
live.snapshot (the same dict the boards read from board/live.json). Two actions. Disconnect a
player, which an account's Kick uses: it closes that player's lobby connection the way the gate
already drops a stale session when the same character logs in again, and the gate's own cleanup
tells everyone else the player left (0x4401). Set a new password: the same change as the
website's password reset (gate.link_set_password), 4 to 12 letters and digits.

Both take their player from the panel's picker (@port.players): logins by login id or character
name, the ones online first. A pick's id is the login id.

There is no Announce. The gate sends no system or notice line today: the 0x2001 notice is read
only once, at the first lobby entry, and a 0x4408 chat line from a uid outside the roster would
show as "???". So the panel's maintenance warning does not reach this game.

Two tool pages. Accounts: every login, found by login id or character name, with its
characters, whether it has a password and when it last logged in; one login's own view adds the
password change and, while it is online, Disconnect. The last login is read from the end of the
gate's events.jsonl (POPN_LOG_DIR), the only place the gate keeps it, so a login older than that
tail shows none. pop'n keeps no ban list and no record of which OpenLobby account a login is
linked to (the website holds the link), so the page offers neither. Rankings: the in-game
ranking tables (web.py builds the same ones for the client), drawn from the gate's live state with the login id and online mark beside each
character. Top characters and top attack balls are listed by the client's own numbers (its
names for them are pictures on the disc). The page has no script, as the panel requires.

The account window's player lookup (@port.player) reads the links the panel sends: the pop'n
logins an OpenLobby account's members have proved are theirs on the website (the website's
game link, made through gamelink.py). Their key is the login id itself (gate.link_verify), the
key of model.STATE.accounts. Each of the login's characters is shown with its rank, prefecture
and record, and whether it is in the lobby now. Handles are never matched to character names.
"""
import json
import os
import urllib.parse

from . import events, live, model, olpage, olport, updates, web

PORT = int(os.environ.get("POPN_ADMIN_PORT", "0") or 0)
BIND = os.environ.get("POPN_ADMIN_BIND", "127.0.0.1")
TOKEN = os.environ.get("POPN_ADMIN_TOKEN", "")
CONTAINERS = [c.strip() for c in os.environ.get(
    "POPN_ADMIN_CONTAINERS", "popn-gate-1,popn-web-1").split(",") if c.strip()]
UPDATE_REPO = os.environ.get("POPN_UPDATE_REPO", "PSChuze/popndm").strip()


def _plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def status_doc(lobby):
    """live.snapshot(lobby) in the panel's status shape."""
    snap = live.snapshot(lobby)
    room_names = {r["id"]: r["name"] for r in snap["rooms"]}
    playing = [r for r in snap["rooms"] if r["in_battle"]]
    return {
        "up": True, "online": snap["online"],
        "players": [{"name": p["name"],
                     "where": room_names.get(p["room"], "a room") if p["room"] is not None else "lobby"}
                    for p in snap["players"]],
        "rooms": [{"name": r["name"], "players": len(r["players"]), "max": model.ROOM_CAPACITY,
                   "state": "playing" if r["in_battle"] else "locked" if r["locked"] else "open"}
                  for r in snap["rooms"]],
        "rooms_label": "rooms",
        "summary": "%s playing" % _plural(len(playing), "match") if playing else "",
        "facts": [{"label": "ranked characters", "value": snap["totals"]["characters"]},
                  {"label": "matches played", "value": snap["totals"]["matches"]}],
    }


def disconnect(lobby, names, actor="", log=print):
    """Close the lobby connection of every player whose character name or login id is in `names`
    (any case). -> the character names disconnected."""
    want = {n.strip().casefold() for n in names if n.strip()}
    hit = []
    with model.STATE.lock:
        for uid, s in list(lobby.items()):
            c = model.STATE.character(uid)
            keys = {(c.name if c else "").casefold(), (s.account_key or "").casefold()} - {""}
            if keys & want:
                hit.append((s, c.name if c else str(uid)))
    for s, name in hit:
        s.note("   disconnected from the admin panel" + (" by %s" % actor if actor else ""))
        s.close()
    if hit:
        log("adminport: %s disconnected %s" % (actor or "panel", ", ".join(n for _s, n in hit)))
    return [n for _s, n in hit]


def player_doc(lobby, who):
    """The panel's player lookup: the characters of every linked pop'n login (who["links"]["popn"],
    keys = login ids), or None when the gate knows none of them. Read under the state lock; never
    the password or the 0x4100 profile (postal code, birthday)."""
    keys = [x.get("key", "") for x in (who.get("links") or {}).get("popn", [])]
    chars = []
    with model.STATE.lock:
        online = set(lobby)
        for key in dict.fromkeys(k for k in keys if k):
            acct = model.STATE.accounts.get(key)    # not STATE.account(): that one creates
            if acct is None:
                continue
            for c in acct.characters:
                s = c.stats
                chars.append({
                    "name": c.name,
                    "detail": "login %s, rank %d, %s" % (key, c.flags[model.RANK],
                                                         web.pref_name(c.flags[model.PREF], "e")),
                    "online": c.id in online,
                    "facts": [{"label": "matches", "value": s[model.PLAYS]},
                              {"label": "won / lost", "value": "%d / %d" % (s[model.WINS], s[model.LOSSES])},
                              {"label": "points", "value": s[model.POINTS]},
                              {"label": "high score", "value": s[model.HISCORE]}]})
            if not acct.characters:
                chars.append({"name": key, "detail": "login %s, no character yet" % key,
                              "online": False, "facts": []})
    return {"characters": chars} if chars else None


# -- accounts -------------------------------------------------------------------------------- #
# Only the end of events.jsonl is read: enough for the recent logins on a small server.
LOG_TAIL = 4 << 20
PAGE_ROWS = 200


def events_path():
    return os.path.join(os.environ.get("POPN_LOG_DIR", os.path.join("data", "logs")), "events.jsonl")


def last_logins(path=None):
    """{login id: "YYYY-MM-DD HH:MM"} of each id's latest accepted login (gate Session.event
    "login", ok true) in the end of events.jsonl. {} without the file."""
    last = {}
    for line in events.tail(path or events_path(), LOG_TAIL):
        if b'"login"' not in line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("kind") != "login" or rec.get("ok") is not True:
            continue
        t, who = str(rec.get("t") or ""), rec.get("id")
        if isinstance(who, str) and len(t) >= 16:
            last[who] = t[:10] + " " + t[11:16]
    return last


def _where(s):
    room = getattr(s, "room", None)
    return "in the room %s" % live._room_name(room) if room is not None else "in the lobby"


def account_rows(lobby, q="", login=None):
    """The accounts matching q (login id or character name, any case; all with no q), or only
    the one login, the online ones first, then the latest login. Read under the state lock;
    never the password itself or the 0x4100 profile."""
    q = (q or "").strip().casefold()
    seen = last_logins()
    out = []
    with model.STATE.lock:
        where = {uid: _where(s) for uid, s in lobby.items()}
        if login is not None:
            accts = [model.STATE.accounts[login]] if login in model.STATE.accounts else []
        else:
            accts = list(model.STATE.accounts.values())
        for a in accts:
            if q and q not in a.key.casefold() and not any(q in c.name.casefold() for c in a.characters):
                continue
            chars = []
            for c in a.characters:
                s, f = c.stats, c.flags
                r = f[model.RANK] if 0 <= f[model.RANK] < len(model.RANK_NAMES) else 0
                chars.append({"name": c.name, "rank": model.RANK_NAMES[r],
                              "pref": web.pref_name(f[model.PREF], "e"), "plays": s[model.PLAYS],
                              "wins": s[model.WINS], "losses": s[model.LOSSES],
                              "points": s[model.POINTS], "hiscore": s[model.HISCORE],
                              "where": where.get(c.id)})
            online = next((c["where"] for c in chars if c["where"]), None)
            out.append({"key": a.key, "password": bool(a.password), "seen": seen.get(a.key, ""),
                        "online": online, "characters": chars})
    out.sort(key=lambda a: a["key"].casefold())
    out.sort(key=lambda a: a["seen"], reverse=True)
    out.sort(key=lambda a: a["online"] is None)
    return out


def player_picks(lobby, q, limit):
    """The panel's player picker: logins by login id or character name, online ones first. The
    id is the login id, which Disconnect and Set a new password take."""
    out = []
    for a in account_rows(lobby, q)[:limit]:
        names = ", ".join(c["name"] for c in a["characters"])
        out.append({"id": a["key"], "label": a["key"],
                    "detail": names or "no character yet", "online": a["online"] is not None})
    return out


PASSWORD_ERRORS = {"bad_new_password": "A password is 4 to 12 letters and digits.",
                   "no_account": "There is no such login."}


def set_password(login, password):
    """The website's password change (gate.link_set_password) for one login id. -> (ok, message)"""
    from . import gate          # gate imports this module
    login = str(login or "").strip()
    if login not in model.STATE.accounts:
        return False, PASSWORD_ERRORS["no_account"]
    out = gate.link_set_password({"account": login, "password": str(password or "")})
    if not out.get("ok"):
        return False, PASSWORD_ERRORS.get(out.get("error"), "The password was not changed.")
    return True, "New password set for %s. It works from the next login." % login


def _href(**kw):
    return "?" + urllib.parse.urlencode(kw)


def _mono(v):
    return olpage.Raw('<span class="mono">%s</span>' % olpage.esc(v))


def _link(text, href):
    return olpage.Raw('<a href="%s">%s</a>' % (olpage.esc(href), olpage.esc(text)))


ONLINE = olpage.Raw('<span class="pill">online</span>')


def accounts_list_page(lobby, q):
    rows = account_rows(lobby, q)
    total = len(model.STATE.accounts)
    none = olpage.Raw('<span class="muted">none yet</span>')
    table = olpage.table(
        ["Login id", "Characters", "Last login", ""],
        [[_link(a["key"], _href(login=a["key"])),
          ", ".join(c["name"] for c in a["characters"]) or none,
          a["seen"], ONLINE if a["online"] else ""] for a in rows[:PAGE_ROWS]],
        empty="No login matches." if q else "No one has logged in yet.")
    search = olpage.Raw('<form method=get class="row"><label>Login id or character name'
                        '<input name="q" value="%s" autocomplete=off></label>'
                        '<button type=submit class="act">Search</button></form>' % olpage.esc(q))
    return olpage.page(
        "Accounts", olpage.panel("", search), olpage.panel("Logins", table),
        sub="%s. Showing %s, the ones online first, then the latest login."
            % (_plural(total, "login"), "the matches" if q else "up to %d" % PAGE_ROWS))


def account_page(lobby, login, note=None):
    rows = account_rows(lobby, login=login)
    back = olpage.Raw('<p>%s</p>' % _link("All logins", "?"))
    if not rows:
        return olpage.page("Accounts", olpage.panel("", olpage.Raw(
            '<p class="muted">There is no such login.</p>'), back), note=note)
    a = rows[0]
    facts = olpage.kv([("Login id", _mono(a["key"])),
                       ("Password", "set" if a["password"] else "none yet"),
                       ("Last login", a["seen"] or "not in the recent log"),
                       ("Now", "online, %s" % a["online"] if a["online"] else "offline")])
    chars = olpage.table(
        ["Character", "Rank", "Prefecture", "Matches", "Won / lost", "Points", "High score", ""],
        [[c["name"], c["rank"], c["pref"], c["plays"], "%d / %d" % (c["wins"], c["losses"]),
          c["points"], c["hiscore"], ONLINE if c["where"] else ""] for c in a["characters"]],
        empty="This login has no character yet.")
    parts = [back, olpage.panel(a["key"], facts), olpage.panel("Characters", chars),
             olpage.panel("New password", olpage.form(
                 [("password", "New password", "")], "Set password", hidden={"do": "password"}))]
    if a["online"]:
        parts.append(olpage.panel("Disconnect", olpage.form(
            [], "Disconnect", hidden={"do": "kick"}, danger=True,
            confirm="Closes the player's lobby connection. They can log in again at once.")))
    return olpage.page("Accounts", *parts, note=note)


def accounts_tool(lobby, method, query, body, actor, log=print):
    """The Accounts page: the list with its search, or one login (?login=) and its forms."""
    q = dict(urllib.parse.parse_qsl(query or "", keep_blank_values=True))
    login = q.get("login")
    if login is None:
        if method != "GET":
            return 405, "text/plain; charset=utf-8", b"Open a login to change it."
        return 200, olpage.CTYPE, accounts_list_page(lobby, q.get("q", "").strip()[:40]).encode("utf-8")
    note = None
    if method == "POST":
        f = olpage.posted(body)
        if f.get("do") == "password":
            note = set_password(login, f.get("password", ""))
            if note[0]:
                log("adminport: %s set a new password for %s" % (actor or "panel", login))
        elif f.get("do") == "kick":
            gone = disconnect(lobby, [login], actor, log)
            note = (True, "Disconnected %s." % ", ".join(gone)) if gone else (False, "Not online.")
    return 200, olpage.CTYPE, account_page(lobby, login, note).encode("utf-8")


# (category, table title, value heading) of the tables that list players
RANKING_TABLES = (("dan", "Rank", "Points"), ("point", "Points", "Points"), ("kati", "Wins", "Wins"),
                  ("lose", "Losses", "Losses"), ("pwin", "Win rate", "Win rate"),
                  ("play", "Matches played", "Matches"), ("chain", "Max chain", "Chain"),
                  ("dtama", "Balls cleared", "Balls"),
                  ("score", "High score", "Score"))
assert {t[0] for t in RANKING_TABLES} == set(web.CHARACTER_CATEGORIES)


def ranking_tables(lobby):
    """({category: [(place, name, login id, value, rank, prefecture index, online)]},
    [(place, prefecture index, points, players)], {"chara"/"attack": web.pick_standings}),
    read under the state lock."""
    with model.STATE.lock:
        login = {c.id: a.key for a in model.STATE.accounts.values() for c in a.characters}
        chars = [c for a in model.STATE.accounts.values() for c in a.characters]
        online = set(lobby)
        tables = {cat: [(place, c.name, login[c.id], value, c.flags[model.RANK],
                         c.flags[model.PREF], c.id in online)
                        for place, c, value in web.character_standings(cat, chars)]
                  for cat in web.CHARACTER_CATEGORIES}
        division = web.division_standings(chars)
        picks = {cat: web.pick_standings(getattr(model.STATE, cat)) for cat in web.PICK_CATEGORIES}
    return tables, division, picks


def _pick_name(cat, i):
    """An id of the chara / attack tables in words: both are character number * 2 + 0 or 1."""
    return "Character %d, %s" % (i // 2 + 1, ("colour %d" if cat == "chara" else "ball %d") % (i % 2 + 1))


def _value(cat, v):
    return "%.2f%%" % (v / 100.0) if cat in ("pwin",) + web.PICK_CATEGORIES else v


def rankings_page(lobby):
    tables, division, picks = ranking_tables(lobby)
    mono = lambda v: olpage.Raw('<span class="mono">%s</span>' % olpage.esc(v))
    on = olpage.Raw('<span class="pill">online</span>')
    panels = []
    for cat, title, heading in RANKING_TABLES:
        rows = [[place, name, mono(key), _value(cat, value), rank, web.pref_name(pref, "e"),
                 on if online else ""]
                for place, name, key, value, rank, pref, online in tables[cat]]
        panels.append(olpage.panel(title, olpage.table(
            ["#", "Character", "Login id", heading, "Rank", "Prefecture", ""], rows,
            empty="No one has played yet.")))
    panels.append(olpage.panel("Prefectures", olpage.table(
        ["#", "Prefecture", "Points", "Players"],
        [[place, web.pref_name(p, "e"), pts, n] for place, p, pts, n in division],
        empty="No one has played yet.")))
    for cat, title, heading in (("chara", "Top characters", "Character"),
                                ("attack", "Top attack balls", "Attack ball")):
        panels.append(olpage.panel(title, olpage.table(
            ["#", heading, "Usage", "Picks"],
            [[place, _pick_name(cat, i), _value(cat, rate), n] for place, i, rate, n in picks[cat]],
            empty="No one has played yet.")))
    return olpage.page(
        "Rankings", *panels,
        sub="The ranking pages the game shows, top %d each, as they stand now. Only characters "
            "that have played are listed." % web.MAX_ROWS)


def update_check():
    """The update notice's check (updates.py), or None with POPN_UPDATE_REPO empty."""
    if not UPDATE_REPO:
        return None
    return updates.UpdateCheck(UPDATE_REPO, *updates.running())


def build(lobby, log=print, check=None):
    """The AdminPort for the gate's LOBBY (gate.LOBBY); not started. `check` is the update
    notice's check, by default update_check()."""
    check = update_check() if check is None else check
    port = olport.AdminPort(
        "popn", "pop'n Puzzle-dama Online", short="pop'n", platform="PS2 HDD",
        about="Lobby, two-player rooms and ranked matches; battles run console to console "
              "through the relay.",
        token=TOKEN, bind=BIND, port=PORT,
        services=[{"name": "pop'n Puzzle-dama Online", "containers": CONTAINERS,
                   "ports": {"5731": "game", "5730": "battle relay", "5732": "rankings"},
                   "warning": "Everyone in pop'n is disconnected, a match in progress too."}])

    @port.status
    def status():
        doc = status_doc(lobby)
        if check:
            doc["update"] = check.get()
        return doc

    @port.player
    def player(who):
        return player_doc(lobby, who)

    @port.players
    def players(q, limit):
        return player_picks(lobby, q, limit)

    @port.action("kick", "Disconnect a player", kind="kick", danger=True,
                 fields=[{"id": "name", "label": "Player", "type": "player"}],
                 about="Closes the player's lobby connection, as the gate does to a stale "
                       "session. They can log in again at once.")
    def kick(params, actor):
        # from the panel's form a character name or login id; from an account's Kick its handles
        names = str(params.get("name") or params.get("handles") or "").split(",")
        if not any(n.strip() for n in names):
            return False, "No player named."
        gone = disconnect(lobby, names, actor, log)
        if not gone:
            return False, "Not online."
        return True, "Disconnected %s." % ", ".join(gone)

    @port.action("password", "Set a new password",
                 fields=[{"id": "player", "label": "Player", "type": "player"},
                         {"id": "password", "label": "New password", "type": "text"}],
                 about="4 to 12 letters and digits. It works from the player's next login.")
    def password(params, actor):
        ok, msg = set_password(params.get("player"), params.get("password"))
        if ok:
            log("adminport: %s set a new password for %s" % (actor or "panel", params.get("player")))
        return ok, msg

    @port.tool("accounts", "Accounts", "accounts",
               about="Every login with its characters and last login.")
    def accounts(method, sub, query, body, actor):
        return accounts_tool(lobby, method, query, body, actor, log)

    @port.tool("rankings", "Rankings", "rankings",
               about="The in-game ranking tables, with each character's login id.")
    def rankings(method, sub, query, body, actor):
        if method != "GET":
            return 405, "text/plain; charset=utf-8", b"This page only shows the rankings."
        return 200, olpage.CTYPE, rankings_page(lobby).encode("utf-8")

    return port


def start(lobby, log=print):
    """Start the admin port if POPN_ADMIN_PORT is set. Never raises: a bad setting is logged and
    the gate runs on without it."""
    if not PORT:
        return None
    try:
        port = build(lobby, log)
        host, n = port.start()
    except (OSError, ValueError) as ex:
        log("adminport: not started (%s)" % ex)
        return None
    log("adminport: OpenLobby admin protocol on %s:%d" % (host, n) + ("" if TOKEN else " (no token)"))
    return port
