"""GameServer message tests with fake sockets (no network)."""

import logging
import random
import time
import unittest

from game_engine import Battle, Pokemon
from protocol import LineBuffer
from server import Client, GameServer

logging.disable(logging.CRITICAL)


class FakeConn:
    """Records everything sent to it."""

    def __init__(self):
        self.buffer = LineBuffer()
        self.received = []
        self.closed = False

    def sendall(self, data):
        if self.closed:
            raise BrokenPipeError()
        self.received.extend(self.buffer.feed(data))

    def shutdown(self, how):
        self.closed = True

    def of_type(self, mtype):
        return [m for m in self.received if m["type"] == mtype]

    def last(self, mtype):
        return self.of_type(mtype)[-1]


class GameOverEventsTest(unittest.TestCase):
    def setUp(self):
        self.server = GameServer(rng=random.Random(0))
        self.server.start()
        self.red = Client(FakeConn(), ("127.0.0.1", 1))
        self.blue = Client(FakeConn(), ("127.0.0.1", 2))
        for client, name in ((self.red, "Red"), (self.blue, "Blue")):
            self.server.run_locked(self.server._handle, client,
                                   {"type": "CONNECT", "player_name": name})

    def test_final_round_events_reach_both_clients(self):
        # One-Pokemon teams; Alakazam outspeeds and KOs a 1 HP Gengar.
        teams = {"player1": [Pokemon("Alakazam")],
                 "player2": [Pokemon("Gengar")]}
        teams["player2"][0].hp = 1
        self.server.battle = Battle(rng=random.Random(0), teams=teams)
        for client, move in ((self.red, "Psychic"), (self.blue, "Lick")):
            self.server.run_locked(self.server._handle, client,
                                   {"type": "MOVE", "move_name": move})
        over_red = self.red.conn.last("GAME_OVER")
        over_blue = self.blue.conn.last("GAME_OVER")
        self.assertEqual(over_red, over_blue)
        self.assertEqual(over_red["result"], "WIN")
        self.assertEqual(over_red["winner"], "player1")
        self.assertEqual(over_red["events"][-1], "Gengar fainted!")
        self.assertTrue(over_red["events"][0].startswith(
            "Alakazam used Psychic!"))

    def test_forfeit_has_empty_events(self):
        self.server.on_player_left(self.blue)
        over = self.red.conn.last("GAME_OVER")
        self.assertEqual(over["result"], "FORFEIT")
        self.assertEqual(over["winner"], "player1")
        self.assertEqual(over["events"], [])


class ReconnectTest(unittest.TestCase):
    GRACE = 0.2  # short grace period so the tests run fast

    def setUp(self):
        self.server = GameServer(rng=random.Random(0),
                                 grace_seconds=self.GRACE)
        self.server.start()
        self.red = Client(FakeConn(), ("127.0.0.1", 1))
        self.blue = Client(FakeConn(), ("127.0.0.1", 2))
        for client, name in ((self.red, "Red"), (self.blue, "Blue")):
            self.connect(client, name)

    def tearDown(self):
        for timer in list(self.server.timers.values()):
            timer.cancel()

    def connect(self, client, name):
        self.server.run_locked(self.server._handle, client,
                               {"type": "CONNECT", "player_name": name})

    def move(self, client, role):
        name = self.server.battle.active_pokemon(role).moves[0]
        self.server.run_locked(self.server._handle, client,
                               {"type": "MOVE", "move_name": name})

    def test_reconnect_within_grace_resumes_game(self):
        self.server.battle.teams["player1"][0].hp = 50
        self.move(self.red, "player1")            # Red locks in round 1
        self.server.on_player_dropped(self.red, "EOF")
        self.assertEqual(self.server.disconnected, {"player1"})
        notice = self.blue.conn.last("STATE_UPDATE")["notice"]
        self.assertTrue(notice.startswith("Red disconnected."))

        new_red = Client(FakeConn(), ("127.0.0.1", 3))
        self.connect(new_red, "Red")
        resume_red = new_red.conn.last("STATE_RESUME")
        resume_blue = self.blue.conn.last("STATE_RESUME")
        self.assertEqual(resume_red["role"], "player1")
        self.assertEqual(resume_blue["role"], "player2")
        self.assertEqual(resume_red["your_team"][0]["hp"], 50)
        self.assertEqual(resume_red["round"], 1)
        # Red's locked-in move was kept: only Blue still has to act.
        self.assertEqual(resume_red["awaiting"],
                         {"player1": None, "player2": "MOVE"})
        self.assertEqual(resume_red["notice"],
                         "Red reconnected. Resuming round 1.")
        self.assertEqual(self.server.disconnected, set())
        self.assertEqual(self.server.timers, {})

        self.move(self.blue, "player2")           # round 1 now resolves
        self.assertEqual(new_red.conn.last("STATE_UPDATE")["round"], 2)
        self.assertEqual(self.blue.conn.last("STATE_UPDATE")["round"], 2)
        time.sleep(self.GRACE * 2)                # cancelled timer is inert
        self.assertEqual(self.blue.conn.of_type("GAME_OVER"), [])

    def test_grace_expiry_forfeits(self):
        self.server.on_player_dropped(self.red, "EOF")
        timer = self.server.timers["player1"]
        timer.join(self.GRACE * 10)
        over = self.blue.conn.last("GAME_OVER")
        self.assertEqual(over["result"], "FORFEIT")
        self.assertEqual(over["winner"], "player2")
        self.assertEqual(over["record"]["Blue"]["wins"], 1)
        self.assertEqual(over["record"]["Red"]["losses"], 1)
        self.assertEqual(self.server.state, "WAITING_FOR_PLAYERS")
        self.assertEqual(list(self.server.lobby), [self.blue])

    def test_disconnect_message_still_forfeits_immediately(self):
        self.server.on_player_left(self.red)
        over = self.blue.conn.last("GAME_OVER")
        self.assertEqual(over["result"], "FORFEIT")
        self.assertEqual(over["winner"], "player2")
        self.assertEqual(self.server.timers, {})

    def test_both_drop_abandons_game(self):
        self.server.on_player_dropped(self.red, "EOF")
        self.server.on_player_dropped(self.blue, "ConnectionResetError()")
        self.assertEqual(self.server.state, "WAITING_FOR_PLAYERS")
        self.assertEqual(self.server.record, {})
        self.assertEqual(self.server.timers, {})
        self.assertEqual(self.blue.conn.of_type("GAME_OVER"), [])
        self.assertEqual(list(self.server.lobby), [])

    def test_timer_firing_after_reconnect_is_ignored(self):
        """Race: the timer fires just as the reconnect takes game_lock."""
        self.server.on_player_dropped(self.red, "EOF")
        stale_timer = self.server.timers["player1"]
        self.connect(Client(FakeConn(), ("127.0.0.1", 3)), "Red")
        self.server.run_locked(self.server._grace_expired, "player1",
                               stale_timer)
        self.assertEqual(self.blue.conn.of_type("GAME_OVER"), [])
        self.assertEqual(self.server.state, "READINESS")


if __name__ == "__main__":
    unittest.main()
