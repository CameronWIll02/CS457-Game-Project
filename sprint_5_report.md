# Sprint 5 Report: Link Degradation, Stateful Reconnection & Retrospective

**Course:** CS 457 – Computer Networks
**Project:** Gen 1 Pokémon Battle Simulator over TCP
**Author:** Cameron Will
**Target Server Domain:** `server.will.edu` (192.168.20.100)

| Deliverable | File |
|---|---|
| Combined report | this file |
| Degraded-link capture | [`sprint_5_degraded_network.pcap`](sprint_5_degraded_network.pcap) |
| Video walkthrough | [sprint_5_video_walkthrough.mp4 (Google Drive)](https://drive.google.com/file/d/1Ku5hrIpBtKfnlWedANtR_-k7kAXSOYTo/view?usp=sharing) |
| Screenshots | [`sprint_5_images/`](sprint_5_images/) |

---

# Part A: Impairment & Stateful Reconnection Testing

## A.1 Test Environment

All tests ran on the Sprint 4 CML topology ([`sprint_4_topology.yaml`](sprint_4_topology.yaml)):
one IOSv router (`cw-R1`) connecting three subnets, with the game deployed on the
real nodes rather than localhost.

| Node | Role | Address |
|---|---|---|
| `cw-Server` | `python3 server.py -p 8080` | 192.168.20.100 (static, Subnet C, behind Gi0/3) |
| `cw-Client1` | `python3 client.py -i server.will.edu -p 8080` | 192.168.10.2 (DHCP, Subnet A, behind Gi0/1) |
| `cw-Client2` | `python3 client.py -i server.will.edu -p 8080` | 192.168.11.2 (DHCP, Subnet B, behind Gi0/2) |
| `cw-R1` | Gateway, DHCP, authoritative DNS for `server.will.edu`, NAT to the External Connector | .1 on each subnet |

Both clients resolved `server.will.edu` through R1's DNS, so every game message
crossed the router and the impaired link.

**Deployment fix made during Sprint 5:** the nodes could reach the internet but could
not resolve hostnames, so `apk add git python3` failed with "DNS: transient error".
R1 was forwarding DNS to `8.8.8.8`, which the lab network appears to block. The External
Connector's own resolver (`192.168.255.1`) answered normally, so R1 was changed to:

```
no ip name-server 8.8.8.8
ip name-server 192.168.255.1
```

After this, R1 still answers `server.will.edu` itself and forwards everything else to
`192.168.255.1`.

## A.2 CML Link Condition Parameters

The impairment was applied to the **cw-R1 Gi0/3 ↔ cw-Server** link. Because every
client-server message passes through this link, both players' traffic was degraded.

| Parameter | Value |
|---|---|
| Latency | 150 ms |
| Jitter | 20 ms |
| Packet loss | 10 % |
| Bandwidth | 0 (unlimited) |

![CML link condition on Gi0/3](sprint_5_images/link_condition.png)

## A.3 Wireshark Link Degradation Analysis

**Capture:** [`sprint_5_degraded_network.pcap`](sprint_5_degraded_network.pcap), taken on
the cw-R1 ↔ cw-Server link while two clients played under the conditions above.

### TCP retransmissions (`tcp.analysis.retransmission`)

![TCP retransmissions](sprint_5_images/wireshark_retransmissions.png)

| Frame | Direction | What happened |
|---|---|---|
| 48 | Server 8080 → Client 1 (192.168.10.2) | `[TCP Retransmission]` of `Seq=3087, Len=382` |
| 55 | Server 8080 → Client 1 | `[TCP Retransmission]` of `Seq=3469, Len=335` |

The hex pane for frame 48 shows the payload `{"type": "STATE_UPDATE", "round": 3, ...}`,
so a game state broadcast was dropped by the link and resent by the server's TCP
stack. Nothing in the application had to notice: the newline framing from
[`sprint_1_protocol.md`](sprint_1_protocol.md) reassembled the message once the retransmission
arrived.

### Duplicate ACKs and out-of-order segments (`tcp.analysis.duplicate_ack`)

![TCP duplicate ACK](sprint_5_images/wireshark_duplicate_ack.png)

![Delays, lost and out-of-order segments](sprint_5_images/wireshark_delays_out_of_order.png)

Frames 18–22 in the second screenshot show one loss event from start to finish:

| Frame | Flag | Meaning |
|---|---|---|
| 19 | `[TCP Previous segment not captured]` | Server → Client 2 segment `Seq=1449` arrives, but the segment before it (`Seq=1`, 1448 bytes) was dropped by the link. |
| 20 | `[TCP Out-Of-Order]` | The missing `Seq=1` segment arrives late, after `Seq=1449`. |
| 22 | `[TCP Dup ACK 13#1]` | Client 2 (192.168.11.2) repeats its earlier `Ack=1` and adds a SACK block (`SLE=1449 SRE=2256`), telling the server "I still need byte 1, but I already have 1449–2256". |
| 24 | normal ACK | Client 2 acknowledges `Ack=2256` once the gap is filled. |

### Delays and timeouts

The second screenshot uses **Seconds Since Previous Displayed Packet**:

- **Gaps of 100–180 ms** between a request and its ACK (for example frames 21, 25, 27 and 31: 0.117 s, 0.097 s, 0.098 s and 0.177 s) are the configured 150 ms ± 20 ms latency added on top of the normal sub-millisecond LAN time.
- **Gaps of about 1.5–2.3 s** (frames 15 and 30) are players thinking before choosing a move, not network delay.
- **Retransmission timing:** frames 48 and 55 were most likely resent by the server's retransmission timeout (RTO) rather than fast retransmit. Fast retransmit needs three duplicate ACKs, and a turn-based game rarely has enough data in flight to produce them, so TCP waits for its timer instead.

**Effect on gameplay:** each turn felt slower, but no message was lost, duplicated
or misparsed and the game finished normally. TCP's reliability plus the NDJSON
framing hid the 10 % loss from the application entirely.

## A.4 Stateful Disconnect & Reconnect

### Design

| Event | Server behavior |
|---|---|
| Abrupt drop mid-game (Ctrl+C, closed window, FIN, `ConnectionResetError`, `BrokenPipeError`) | Player marked `TEMPORARILY_DISCONNECTED`. Teams, HP, status, round, turn state and any locked-in move are kept. A 60 s `threading.Timer` starts. The opponent gets a `STATE_UPDATE` with a notice. |
| Same `player_name` sends `CONNECT` within 60 s | New socket attached to the existing seat, timer cancelled, `STATE_RESUME` sent to **both** players. |
| Timer expires | Existing forfeit path: `GAME_OVER` (`FORFEIT`) to the survivor, record updated once, `CLEANUP`. |
| Both players drop | Game abandoned, timers cancelled, no record change. |
| Player types `q` (`DISCONNECT` message) | Intentional quit, immediate forfeit (unchanged). |

The new `STATE_RESUME` message and the `STATE_UPDATE.notice` field are documented in
[`sprint_1_protocol.md`](sprint_1_protocol.md). The new state and transitions are in
[`sprint_1_fsm.md`](sprint_1_fsm.md), and the timer thread's locking rules are in
[`sprint_2_concurrency.md`](sprint_2_concurrency.md).

### Test 1: Reconnect within the grace period (run on CML)

Red (player1, cw-Client1) and Blue (player2, cw-Client2) played two rounds, then Red
was killed with **Ctrl+C** and relaunched with the same name.

**Server log:**

![Server log: disconnect, state preserved, reconnect](sprint_5_images/server_reconnect_log.png)

| Time | Log line | Meaning |
|---|---|---|
| 18:22:13.016 | `EOF from RED (player1)` | Socket closed by Ctrl+C (TCP FIN) |
| 18:22:13.020 | `RED (player1) TEMPORARILY_DISCONNECTED (EOF); game state preserved, grace timer 60s started` | Server did **not** crash or forfeit |
| 18:22:13.031 | `SEND STATE_UPDATE -> BLUE (player2)` | Blue is told Red disconnected |
| 18:22:18.562 | `RECV CONNECT <- 192.168.10.2:55808` | Red relaunches the client |
| 18:22:18.568–574 | `SEND STATE_RESUME -> RED`, `SEND STATE_RESUME -> BLUE` | Saved state sent to both players |
| 18:22:18.582 | `RED RECONNECTED; sent STATE_RESUME (round 3)` | Seat re-attached after 5.5 s |
| 18:22:28.809 | `RECV MOVE <- BLUE (player2)` | Game continues normally |

**Client 1 (Red), after relaunching:**

![Client 1 reconnect](sprint_5_images/client1_reconnect.png)

**Client 2 (Blue), seeing both notices:**

![Client 2 notices](sprint_5_images/client2_notices.png)

**No state was lost.** Both clients show the same state before and after the drop:

| Item | Before the drop | After `STATE_RESUME` |
|---|---|---|
| Round | 3 | 3 |
| Red's active (Machamp) | 112/150 HP | 112/150 HP |
| Blue's active (Rhydon) | 29/165 HP | 29/165 HP |
| Score (Pokémon left) | 3 – 3 | 3 – 3 |
| Roles | Red = player1, Blue = player2 | Red = player1, Blue = player2 |

### Test 2: Grace period expiry (run on CML)

In an earlier run the dropped player did not rejoin within 60 seconds (and then
rejoined under a different name), which exercised the timeout path:

![Server log: grace period expiry](sprint_5_images/server_grace_expiry_log.png)

```
18:18:05.177  player 2 (player2) TEMPORARILY_DISCONNECTED (EOF); game state preserved, grace timer 60s started
18:19:05.179  player 2 (player2) did not reconnect within 60s; grace expired, opponent wins by FORFEIT
18:19:05.188  FSM READINESS -> CLEANUP
18:19:05.192  RECORD {'player1': {'wins': 1, ...}, 'player 2': {..., 'losses': 1, ...}}
18:19:05.202  SEND GAME_OVER -> player1 (player1)
18:19:05.209  FSM CLEANUP -> WAITING_FOR_PLAYERS
```

The timer fired exactly 60.0 s after the drop. The forfeit, record update and
cleanup each happened once, and the server went straight back to the lobby.

### Automated tests

The reconnect paths are also covered by unit tests in `tests/test_server.py` (fake
sockets, short grace value): reconnect within the grace period, timer expiry, an
immediate `DISCONNECT` forfeit, both players dropping, and a timer that fires after a
reconnect. All 26 project tests pass (`python3 -m unittest discover -s tests`).

---

# Part B: Architectural Choices & Project Retrospective

## B.1 Concurrency Model: Threads vs. Selectors

**Choice: one worker thread per client, plus one coarse `threading.Lock` (`game_lock`).**
Full details are in [`sprint_2_concurrency.md`](sprint_2_concurrency.md).

**Why threads:** the Sprint 1 protocol already specified a blocking per-client receive
loop with its own byte buffer and `try`/`except`/`finally` teardown. Thread-per-client
runs that loop unchanged, one thread per socket, so the code reads top to bottom
like the protocol document.

| Factor | Threads (chosen) | `selectors` event loop |
|---|---|---|
| Resource overhead | One OS thread per connection (about 8 MB virtual stack each). Negligible for 2–3 clients. | One thread for every socket. Scales to thousands of connections. |
| Context switching | The OS switches between threads. Most of the time every thread is blocked in `recv()`, so the cost is tiny. | No thread switches; the loop dispatches ready sockets itself. |
| Synchronization | Needs `game_lock`. All state access and every socket write happen under it, and the forfeit path runs after release to avoid re-entering a non-reentrant lock. | No locks needed: only one handler runs at a time. |
| State isolation | Each thread has its own buffer and socket, and shared state is reached only through the lock. | Per-socket buffers kept in a dict; isolation comes from single-threaded execution. |
| Code structure | Straight-line blocking code that matches the protocol doc. | Callbacks plus explicit per-socket state machines. |
| Scalability | Fine for one 2-player game. Would not scale to hundreds of rooms. | Much better at scale. |
| Timers (Sprint 5) | The grace timer is just another thread that takes `game_lock`. | Would need a timer queue checked inside the loop. |

**Trade-off accepted:** a single coarse lock means only one message is processed at a
time. For two players the lock is held for microseconds, and it makes the races from
Sprint 2 (double round resolution, double forfeit, and interleaved bytes on one
socket) impossible by construction. The Sprint 5 grace timer fit the model with
no redesign, since its callback simply takes the same lock.

## B.2 Library Choices & Rationale

The project uses only the Python 3 standard library, so the Alpine CML nodes needed
nothing beyond `python3`.

| Library | Used in | Why |
|---|---|---|
| `socket` | `server.py`, `client.py`, `protocol.py` | TCP sockets (`AF_INET`, `SOCK_STREAM`), `gethostbyname()` for resolving `server.will.edu`, and `socket.gaierror` for the friendly DNS failure message. |
| `threading` | `server.py` | One worker thread per client, `threading.Lock` for `game_lock`, and `threading.Timer` for the 60 s reconnect grace period. |
| `json` | `protocol.py` | Serializes every protocol message as one line of JSON for the newline-delimited framing. |
| `argparse` | `server.py`, `client.py` | `-h`, `-i`, `-p` flags with port validation (1024–65535) and usage messages. |
| `sys` | `server.py`, `client.py` | Exit codes (status 1 on DNS or connection failure) and stdin handling. |
| `logging` | `server.py` | Timestamped server console log of every FSM transition and message, which served as the evidence for Part A. |
| `collections.deque` | `server.py` | FIFO lobby queue for the rematch rotation rule. |
| `random` | `game_engine.py` | Random team assignment and the Gen 1 damage roll. Passed in as a parameter so tests can use a fixed seed. |
| `math` | `game_engine.py` | Rounding in the Gen 1 stat and damage formulas. |
| `unittest` | `tests/` | 26 tests: framing (fragmentation and coalescing), game rules, and server reconnect paths using fake sockets. |

## B.3 Project Retrospective

### What went right

- **Design-first sprints paid off.** Writing the protocol schemas and FSM before any code meant the Sprint 3 implementation had an exact spec, and AI-generated code could be checked against it line by line.
- **Newline-delimited JSON framing was simple and robust.** It handled fragmentation and coalescing in unit tests, and handled the retransmitted and out-of-order segments under 10 % loss in CML with no application changes.
- **Per-player readiness instead of strict turns.** Modeling simultaneous move selection as two independent regions matched how Pokémon battles actually work. It also made the reconnect feature easier: a player who drops simply has an unfinished region, so the round waits for them.
- **One coarse lock.** It removed every race identified in Sprint 2, and the Sprint 5 timer thread fit in with no extra locking design.
- **The network worked as designed.** DHCP, DNS and routing from Sprint 4 needed no changes for the game to run across three subnets.

### What could be improved

- **Rejoining is unauthenticated.** Anyone who connects with a dropped player's name within 60 seconds takes over that seat. A random reconnect token sent in `GAME_START` and required on rejoin would fix this.
- **The client only reads from the socket after the player enters a move.** It is single-threaded and blocks on `input()`, so notices like "Red disconnected" only appear after the other player acts. A reader thread or `selectors` on stdin and the socket would show them immediately.
- **Quitting while the opponent is disconnected.** If the remaining player types `q` during the grace period, they forfeit to a player who isn't connected and never sees the `GAME_OVER`. Cancelling the game instead would be fairer.
- **Match records are in memory only and keyed by display name.** Restarting the server erases them. Saving to a JSON file would make the leaderboard persistent.
- **Only one game at a time.** The server runs a single room. Supporting multiple rooms would mean per-room locks or switching to `selectors`, which is where the event-loop model would start to win.
- **Deployment friction in CML.** DNS forwarding to `8.8.8.8` was blocked on the lab network, which cost time until R1 was pointed at the External Connector's resolver (A.1). Checking upstream DNS during Sprint 4 would have caught this earlier.
- **Status effects are simplified.** Only paralysis and sleep are implemented. Burn, poison and freeze exist in the protocol enum but no move causes them.

---

## Final Documentation Package

| Required file | Location |
|---|---|
| `README.md` | [README.md](README.md) |
| `client.py`, `server.py` + helpers | `client.py`, `server.py`, `protocol.py`, `game_engine.py`, `pokedex.py` |
| `sprint_0_sow.md` | [sprint_0_sow.md](sprint_0_sow.md) |
| `sprint_1_protocol.md` | [sprint_1_protocol.md](sprint_1_protocol.md) |
| `sprint_1_fsm.md` | [sprint_1_fsm.md](sprint_1_fsm.md) |
| `sprint_2_concurrency.md` | [sprint_2_concurrency.md](sprint_2_concurrency.md) |
| `sprint_4_topology.yaml` | [sprint_4_topology.yaml](sprint_4_topology.yaml) |
| AI prompt log | [docs/ai_prompts.md](docs/ai_prompts.md) |
