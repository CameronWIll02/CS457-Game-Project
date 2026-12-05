# Gen 1 Pokémon Battle Simulator over TCP

**Course:** CS 457 – Computer Networks
**Author:** Cameron Will

**Video walkthrough:** https://drive.google.com/file/d/1Ku5hrIpBtKfnlWedANtR_-k7kAXSOYTo/view?usp=sharing

A two-player, turn-based Pokémon battle game played over TCP. One server and two
terminal clients exchange newline-delimited JSON messages. Each player gets three
random Gen 1 Pokémon at level 50. Both players pick a move every round, and the
round resolves in speed order using a simplified Gen 1 damage formula and the Gen 1
type chart. The server is the single source of truth: it validates every action,
runs the game's state machine, keeps a match record across rematches, and keeps a
game alive for 60 seconds if a player's connection drops so they can rejoin.

The project was deployed on a Cisco CML topology with DHCP and DNS (see
[sprint_4_network_report.md](sprint_4_network_report.md)), where clients reach the
server as `server.will.edu`.

## Requirements

- Python 3 (developed and tested on Python 3.9 on Linux).
- Standard library only. Nothing to install.

## Running

### Server

```bash
python3 server.py -p 8080
```

The server listens on all interfaces (`0.0.0.0`). Its console is a timestamped log of
every connection, every message sent and received, and every FSM transition.

### Clients

Start two clients, each in its own terminal or on its own CML node:

```bash
python3 client.py -i server.will.edu -p 8080   # on the CML client nodes
python3 client.py -i localhost -p 8080         # on the same machine as the server
```

Each client asks for a player name and waits in the lobby. A game starts as soon as
two players are waiting.

- When it is your turn, type the number of a move. If your active Pokémon fainted,
  type the number of a replacement.
- Invalid input is re-prompted locally before anything is sent.
- After a game, both players rejoin the lobby queue (winner first) and a rematch
  starts automatically. A third client that connects during a game waits its turn.
- The match record (wins, losses, draws per name) lasts as long as the server runs.

### Tests

From the repository root:

```bash
python3 -m unittest -v
```

The tests cover NDJSON framing (fragmentation, coalescing, oversize lines), the
battle engine (type chart, speed order, faints, round-cap draw), and the server's
message handling with fake sockets (`GAME_OVER` contents, reconnect, grace expiry,
forfeit, abandon).

## Command-line flags

| Program | Flag | Required | Meaning |
|---|---|---|---|
| `server.py` | `-p PORT`, `--port PORT` | yes | TCP port to listen on, 1024–65535 |
| `client.py` | `-i HOSTNAME`, `--hostname HOSTNAME` | yes | Server hostname, resolved with DNS (`socket.gethostbyname`) |
| `client.py` | `-p PORT`, `--port PORT` | yes | Server TCP port, 1024–65535 |
| both | `-h`, `--help` | no | Show usage and exit |

Bad arguments print a clear message and the usage line, then exit with status 1. If
the hostname cannot be resolved, the client prints a DNS troubleshooting hint
(check the router's `ip dns server` / `ip host` configuration) and exits with
status 1. A refused or timed-out connection also gets a friendly message.

## Leaving, disconnects, and reconnecting

| What happens | Result |
|---|---|
| You type `q` at any prompt | The client sends `DISCONNECT` and exits. If a game is running, you **forfeit immediately**. |
| You press Ctrl-C, close the terminal, or your connection drops | No `DISCONNECT` is sent. The server marks you `TEMPORARILY_DISCONNECTED` and **holds the game for 60 seconds**. Your team, HP, status, active Pokémon, and any move you already locked in are kept. Your opponent sees a notice and may still lock in their move. |
| You re-run `client.py` with the **same name** within 60 seconds | You rejoin your seat. Both players get `STATE_RESUME`, and both screens redraw the battle where it left off. |
| You do not come back within 60 seconds | You lose by forfeit. Your opponent gets `GAME_OVER`, and the match record is updated. |
| Both players drop | The game is abandoned with no record change. |

The client reminds you when it exits: *"Connection closed. Re-run client.py with the
same name within 60 seconds to rejoin your game."*

## Repository layout

```text
.
├── README.md                    this file
├── server.py                    accept loop, worker threads, FSM, game_lock, grace timers
├── client.py                    terminal client
├── protocol.py                  NDJSON framing (send_line, LineBuffer), shared constants
├── game_engine.py               battle rules: stats, damage, PAR/SLP, faints, win/draw
├── pokedex.py                   17 Gen 1 species, moves, Gen 1 type chart
├── tests/
│   ├── test_protocol.py         framing tests
│   ├── test_game_engine.py      engine tests
│   └── test_server.py           server tests with fake sockets (incl. reconnect)
├── sprint_0_sow.md              Sprint 0: statement of work and game rules
├── sprint_1_protocol.md         Sprint 1: message protocol and framing
├── sprint_1_fsm.md              Sprint 1: server state machine
├── sprint_2_concurrency.md      Sprint 2: threading model, locking, race conditions
├── sprint_4_network_report.md   Sprint 4: CML topology, DHCP, DNS, Wireshark
├── sprint_4_topology.yaml       Sprint 4: CML topology export
├── sprint_4_dns_lookup.pcap     Sprint 4: DNS capture
├── sprint_4_images/             Sprint 4: screenshots
└── docs/
    ├── ai_prompts.md            every AI prompt used, with design-ownership notes
    └── Sprint3executionlog*.png Sprint 3: execution log screenshots
```

## Design documents

- [sprint_0_sow.md](sprint_0_sow.md): scope, rules, and win/draw conditions
- [sprint_1_protocol.md](sprint_1_protocol.md): the 10 message types, NDJSON framing,
  connection termination and reconnect
- [sprint_1_fsm.md](sprint_1_fsm.md): server states, per-player readiness, edge cases,
  `TEMPORARILY_DISCONNECTED`
- [sprint_2_concurrency.md](sprint_2_concurrency.md): thread-per-client, the single
  `game_lock`, the grace timer, race conditions, sequence diagrams
- [sprint_4_network_report.md](sprint_4_network_report.md): network deployment
- [docs/ai_prompts.md](docs/ai_prompts.md): AI prompt log
