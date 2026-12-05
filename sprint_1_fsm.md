# FSM Specification

**Course:** CS 457 – Computer Networks
**Project:** Gen 1 Pokémon Battle Simulator over TCP
**Sprint:** 1 – Design
**Author:** Cameron Will

---

## 1. Overview

This document specifies the **server's** finite state machine. The server is the
single source of truth. Clients only render what `STATE_UPDATE` (or, after a rejoin,
`STATE_RESUME`) tells them and send the action named in its `awaiting` field. Message names and schemas are defined in
[sprint_1_protocol.md](sprint_1_protocol.md).

**Key design rule: per-player readiness is tracked independently.**
`AWAITING_MOVES` and `AWAITING_SWITCH` are **not** a single shared "waiting" state.
They are modeled as two **orthogonal (concurrent) regions**, one per player, inside
the per-player readiness container. Each player moves through their own region at
their own pace. For example, player 2 can be in `AWAITING_SWITCH` after a faint
while player 1 is already in `AWAITING_MOVES` and has locked in their next move.
The round resolves only when **both** regions have finished.

"For rubric alignment: READINESS (containing the per-player AWAITING_MOVES/AWAITING_SWITCH regions) corresponds to the rubric's PLAYER_TURN state, and EVALUATE_ROUND corresponds to EVALUATE_MOVE."

---

## 2. State Diagram

```mermaid
stateDiagram-v2
    [*] --> INIT
    INIT --> WAITING_FOR_PLAYERS : server socket bound and listening

    WAITING_FOR_PLAYERS --> WAITING_FOR_PLAYERS : 1st CONNECT, send LOBBY_WAIT
    WAITING_FOR_PLAYERS --> WAITING_FOR_PLAYERS : MOVE or SWITCH, send ERROR OUT_OF_TURN
    WAITING_FOR_PLAYERS --> GAME_START : 2nd CONNECT

    GAME_START --> READINESS : GAME_START sent to both, STATE_UPDATE round 1

    state "Per-player readiness (orthogonal regions)" as READINESS {
        state "AWAITING_SWITCH" as P1_SWITCH
        state "AWAITING_MOVES" as P1_MOVES
        [*] --> P1_SWITCH : player1 active fainted
        [*] --> P1_MOVES : player1 active healthy
        P1_SWITCH --> P1_SWITCH : bad SWITCH or any MOVE, ERROR to player1 only
        P1_SWITCH --> P1_MOVES : valid SWITCH, broadcast STATE_UPDATE
        P1_MOVES --> P1_MOVES : bad MOVE or any SWITCH, ERROR to player1 only
        P1_MOVES --> [*] : valid MOVE, player1 locked in
        --
        state "AWAITING_SWITCH" as P2_SWITCH
        state "AWAITING_MOVES" as P2_MOVES
        [*] --> P2_SWITCH : player2 active fainted
        [*] --> P2_MOVES : player2 active healthy
        P2_SWITCH --> P2_SWITCH : bad SWITCH or any MOVE, ERROR to player2 only
        P2_SWITCH --> P2_MOVES : valid SWITCH, broadcast STATE_UPDATE
        P2_MOVES --> P2_MOVES : bad MOVE or any SWITCH, ERROR to player2 only
        P2_MOVES --> [*] : valid MOVE, player2 locked in
    }

    READINESS --> EVALUATE_ROUND : both players locked in
    EVALUATE_ROUND --> CHECK_FAINT : speed order, damage and status applied
    CHECK_FAINT --> CHECK_WIN_DRAW : fainted actives marked FNT
    CHECK_WIN_DRAW --> READINESS : both sides have a usable Pokemon, round++, broadcast STATE_UPDATE
    CHECK_WIN_DRAW --> GAME_OVER : one side out of usable Pokemon (WIN), or both out / round cap reached (DRAW)

    GAME_START --> CLEANUP : DISCONNECT message, opponent wins by FORFEIT
    READINESS --> CLEANUP : DISCONNECT message, opponent wins by FORFEIT
    EVALUATE_ROUND --> CLEANUP : DISCONNECT message, opponent wins by FORFEIT
    CHECK_FAINT --> CLEANUP : DISCONNECT message, opponent wins by FORFEIT
    CHECK_WIN_DRAW --> CLEANUP : DISCONNECT message, opponent wins by FORFEIT

    state "TEMPORARILY_DISCONNECTED (one player, 60s grace)" as TEMPORARILY_DISCONNECTED
    READINESS --> TEMPORARILY_DISCONNECTED : abrupt drop (FIN, RST, failed send), state held, grace timer started, notice to opponent
    TEMPORARILY_DISCONNECTED --> TEMPORARILY_DISCONNECTED : opponent MOVE or SWITCH accepted, round resolves if both locked in
    TEMPORARILY_DISCONNECTED --> READINESS : CONNECT with same player_name, STATE_RESUME to both
    TEMPORARILY_DISCONNECTED --> GAME_OVER : round resolved during grace decides the game
    TEMPORARILY_DISCONNECTED --> CLEANUP : grace timer expired, opponent wins by FORFEIT
    TEMPORARILY_DISCONNECTED --> CLEANUP : opponent sends DISCONNECT, dropped player wins by FORFEIT
    TEMPORARILY_DISCONNECTED --> CLEANUP : opponent also drops, game abandoned, no record change

    GAME_OVER --> CLEANUP : GAME_OVER broadcast
    CLEANUP --> WAITING_FOR_PLAYERS : game state reset, rematch
```

**Reading the diagram:**

- The two halves of the readiness container, separated by the dashed line, are
  the **player 1 region** and the **player 2 region**. They run **concurrently and
  independently**.
- On each entry into the container, each region picks its own start state. It starts in
  `AWAITING_SWITCH` if **that** player's active Pokémon fainted and in `AWAITING_MOVES`
  otherwise. Either, both, or neither player may start in `AWAITING_SWITCH`.
- A region's final marker means "this player has locked in a valid `MOVE` for the
  round". The container is exited to `EVALUATE_ROUND` only when **both** regions
  have reached it.
- The three termination paths in
  [sprint_1_protocol.md §5](sprint_1_protocol.md#5-connection-termination) are
  split (Sprint 5). A **`DISCONNECT` message** forfeits immediately (the `→ CLEANUP`
  edges). An **abrupt drop** is a 0-byte `recv()` (FIN), `ConnectionResetError` /
  `BrokenPipeError` / `ConnectionAbortedError` (RST or dead socket), or a failed
  send. It moves to `TEMPORARILY_DISCONNECTED` instead and keeps the game state.
- Drops are processed inside `game_lock` critical sections, and every critical
  section leaves the machine in `READINESS` (or `WAITING_FOR_PLAYERS`). So a drop
  noticed during `GAME_START`, `EVALUATE_ROUND`, `CHECK_FAINT`, or `CHECK_WIN_DRAW`
  (a failed broadcast) is applied right after, from `READINESS`.
- `TEMPORARILY_DISCONNECTED` is a **per-player flag** layered on the running game,
  not a reset. While it is set, the readiness regions, the round counter, and
  any locked-in move stay exactly as they were. The connected opponent can keep
  acting, and a round still resolves only when both players are locked in.

---

## 3. Edge-Case Transitions

| Trigger | From | Action | Result state |
|---|---|---|---|
| Invalid `MOVE` (not in the active Pokémon's moveset) | player's `AWAITING_MOVES` | `ERROR INVALID_MOVE` to **that client only** | unchanged; only that client re-prompts |
| `MOVE` while a switch is required | player's `AWAITING_SWITCH` | `ERROR OUT_OF_TURN` to that client only | unchanged |
| `SWITCH` when nothing fainted | player's `AWAITING_MOVES` | `ERROR OUT_OF_TURN` to that client only | unchanged |
| Second `MOVE` after locking in | player's region already final | `ERROR OUT_OF_TURN` to that client only | unchanged; the first move stands |
| `SWITCH` to a fainted Pokémon | player's `AWAITING_SWITCH` | `ERROR FAINTED_POKEMON_SELECTED` to that client only | unchanged |
| `SWITCH` to a species not on the team | player's `AWAITING_SWITCH` | `ERROR INVALID_MOVE` to that client only | unchanged |
| Unparseable line or bad keys | any state | `ERROR MALFORMED_MESSAGE` to that client only | unchanged |
| `MOVE` / `SWITCH` before a game exists | `WAITING_FOR_PLAYERS` | `ERROR OUT_OF_TURN` | unchanged |
| `DISCONNECT` message | any state from `GAME_START` through `CHECK_WIN_DRAW` | `GAME_OVER` (`result: "FORFEIT"`, `winner:` the opponent) to the survivor | `CLEANUP` |
| Abrupt drop (FIN, RST, or failed send) | in-game, opponent connected | mark the player `TEMPORARILY_DISCONNECTED`, keep all game state, close the socket, start the 60 s grace timer, `STATE_UPDATE` with `notice` to the opponent only | `TEMPORARILY_DISCONNECTED` |
| `CONNECT` with the dropped player's `player_name` | `TEMPORARILY_DISCONNECTED` | cancel the timer, attach the new socket, clear the flag, `STATE_RESUME` to both | `READINESS` (round, HP, readiness, locked-in move unchanged) |
| Grace timer expires | `TEMPORARILY_DISCONNECTED` | `GAME_OVER` (`FORFEIT`, `winner:` the opponent) to the opponent, match record updated once | `CLEANUP` |
| Opponent also drops abruptly | `TEMPORARILY_DISCONNECTED` | cancel timers, abandon the game, no `GAME_OVER`, no match-record change | `CLEANUP` |
| Opponent sends `DISCONNECT` | `TEMPORARILY_DISCONNECTED` | opponent forfeits, so the dropped player wins (its `GAME_OVER` cannot be delivered) | `CLEANUP` |
| Disconnect (any kind) | `WAITING_FOR_PLAYERS`, or waiting in the lobby during a game | remove the player from the lobby | unchanged |
| `GAME_OVER` sent | `GAME_OVER` | none | `CLEANUP` → `WAITING_FOR_PLAYERS` |

An error never moves the machine or touches the other player's region. For example,
if player 1 sends a bad `SWITCH`, player 2's already-locked-in move is kept.

---

## 4. State Walkthrough

### `INIT`
- **Entry:** the server process starts.
- **Work:** load the curated species and move data, then create, bind, and listen on the server socket.
- **Exit:** → `WAITING_FOR_PLAYERS` once the socket is listening.

### `WAITING_FOR_PLAYERS`
- **Entry:** from `INIT`, or from `CLEANUP` after a game ends.
- **Work:** accept connections and read `CONNECT`. The first player gets `LOBBY_WAIT`.
  When the server re-enters this state from `CLEANUP`, still-connected players are
  kept and each is sent `LOBBY_WAIT`. A lobby player who disconnects is dropped.
  `MOVE`/`SWITCH` here return `ERROR OUT_OF_TURN`.
- **Lobby rotation:** the lobby is a FIFO queue ordered by arrival. A newly
  connected player joins at the back. Players returning from `CLEANUP` re-enter at
  the back in the order described under `CLEANUP`.
- **Exit:** → `GAME_START` when two players are in the lobby. The **first two
  players in the queue** start the next game.

### `GAME_START`
- **Entry:** the second player joins.
- **Work:** assign `player1`/`player2` roles and randomly assign each player a fixed
  team. Send each client a personalized `GAME_START` with its role, its own team, and the
  opponent's full team. Set `round = 1`, then broadcast `STATE_UPDATE` with
  `awaiting: {"player1": "MOVE", "player2": "MOVE"}`.
- **Exit:** → the per-player readiness container, with both regions starting in `AWAITING_MOVES`.
  A `DISCONNECT` message → `CLEANUP` (forfeit). An abrupt drop → `TEMPORARILY_DISCONNECTED`.

### `AWAITING_MOVES` (per player)
- **Entry:** at the start of each round for a player whose active Pokémon is healthy,
  or right after that player's valid `SWITCH`.
- **Work:** wait for this player's `MOVE`. Validate `move_name` against the active
  Pokémon's moveset. Store the valid move as this player's pending action. Its
  contents are not shown to the opponent yet.
- **Exit:** a valid `MOVE` → this region is final (locked in). An invalid or out-of-turn
  action → `ERROR` to this player and stay in this state.

### `AWAITING_SWITCH` (per player)
- **Entry:** at the start of a round for a player whose active Pokémon fainted in the
  previous round and who still has at least one usable Pokémon.
- **Work:** wait for this player's `SWITCH`. Validate that `switch_to` is on the team
  and not fainted. On success, set the new active Pokémon and broadcast
  `STATE_UPDATE` with `awaiting[player] = "MOVE"`. The opponent sees the new active
  Pokémon before the round resolves.
- **Exit:** a valid `SWITCH` → this player's `AWAITING_MOVES`. An invalid action → `ERROR`,
  stay. Meanwhile the **other** player's region keeps going. They may already be in
  `AWAITING_MOVES`, or locked in.

### `TEMPORARILY_DISCONNECTED` (per player, Sprint 5)
- **Entry:** an in-game player drops without sending `DISCONNECT`: a 0-byte `recv()`
  (FIN), `ConnectionResetError` / `BrokenPipeError` / `ConnectionAbortedError`, or a
  failed send. The opponent must still be connected.
- **Work:** under `game_lock`, set the player's flag and keep their role, team, HP,
  status, active Pokémon, readiness region, and any locked-in move. Close the dead
  socket and start a `RECONNECT_GRACE_SECONDS = 60` `threading.Timer`. Send the
  opponent a `STATE_UPDATE` with `notice: "<name> disconnected. Waiting up to 60s for
  them to reconnect..."`. Broadcasts skip the dropped player while the flag is set.
  The opponent may still `SWITCH` and lock in a `MOVE`. If the dropped player had
  already locked in, the round resolves normally.
- **Exit:**
  - `CONNECT` with the same `player_name` → cancel the timer, attach the new socket,
    clear the flag, send `STATE_RESUME` to both players, back to `READINESS` with
    nothing reset.
  - Grace timer fires while still disconnected → forfeit: `GAME_OVER` `FORFEIT` to the
    opponent, match record updated once, then `CLEANUP`.
  - The opponent also drops → abandon: cancel timers, no `GAME_OVER`, no record
    change, then `CLEANUP`.
  - The opponent sends `DISCONNECT` → the opponent forfeits, so the dropped player
    is recorded as the winner, then `CLEANUP`.
  - A round resolved during the grace period ends the game → `GAME_OVER` (sent to the
    connected player only).

### `EVALUATE_ROUND`
- **Entry:** both regions are final, so both moves are locked in.
- **Work:** resolve the round with Gen 1 rules. Order actions by speed, check accuracy,
  and apply damage and status effects. Append each outcome to the round's `events`
  log. If the first attacker's move knocks out the target, the fainted Pokémon's
  move is skipped.
- **Exit:** → `CHECK_FAINT`. This state and the two after it run synchronously without
  reading from sockets, so a disconnect that happens here is detected at the next
  read or broadcast. An abrupt drop found this way (a failed broadcast) is handled
  after the critical section, as a move to `TEMPORARILY_DISCONNECTED`.

### `CHECK_FAINT`
- **Entry:** round resolution is finished.
- **Work:** mark any active Pokémon at 0 HP as `FNT` and add "X fainted!" events.
  Record, **per player**, whether that player will need to switch next round.
- **Exit:** → `CHECK_WIN_DRAW`.

### `CHECK_WIN_DRAW`
- **Entry:** faint processing is finished.
- **Work:** count each side's non-fainted Pokémon.
  - Both sides at zero → `DRAW`.
  - One side at zero → `WIN` for the other side.
  - Both sides still have a usable Pokémon and the round that just resolved
    is round 50 (the round cap, `ROUND_CAP`) → `DRAW`, `winner: null`.
  - Otherwise the game continues.

  This check runs **before** any switch prompt, because a player whose last
  Pokémon fainted has nothing to switch to.
- **Exit:**
  - Game continues → increment `round` and broadcast `STATE_UPDATE`, with `awaiting` set per player to `"SWITCH"` or `"MOVE"`. Then re-enter the readiness container, where each region picks its own start state.
  - Game decided → `GAME_OVER`.

### `GAME_OVER`
- **Entry:** `CHECK_WIN_DRAW` found a `WIN` or `DRAW`.
- **Work:** broadcast `GAME_OVER` with `result`, `winner` (`null` for a draw), and `final_state`.
- **Exit:** → `CLEANUP`.

### `CLEANUP`
- **Entry:** from `GAME_OVER`, from any in-game state on a `DISCONNECT` message, or
  from `TEMPORARILY_DISCONNECTED` on grace expiry or abandonment.
- **Work:**
  - **On a forfeit** (`DISCONNECT` message, or grace expiry): send the surviving player `GAME_OVER` with `result: "FORFEIT"` and `winner:` the survivor, then close the departed player's socket.
  - **On an abandon** (both players dropped): send nothing and leave the match record unchanged.
  - **Always:** cancel any grace timers, clear the `TEMPORARILY_DISCONNECTED` flags, and clear the teams, pending actions, round counter, and per-player region state.
  - **Lobby rotation:** the players who just finished and are still connected
    re-enter the **back** of the lobby queue, **winner first, then loser**. On a
    `DRAW` the order is `player1`, then `player2`. After a forfeit only the
    survivor is still connected, so only the survivor re-enters. After an abandon,
    or for a player still `TEMPORARILY_DISCONNECTED` when the game ends, nobody
    re-enters.
- **Exit:** → `WAITING_FOR_PLAYERS`, keeping any still-connected clients in the lobby for a rematch.

---

## 5. Example Trace: Asymmetric Readiness

| Step | Event | player1 region | player2 region |
|---|---|---|---|
| 1 | Round 3 resolves, player2's Alakazam faints (player2 still has Gengar) | — | — |
| 2 | `CHECK_WIN_DRAW`: continue, round → 4, `STATE_UPDATE awaiting {p1: MOVE, p2: SWITCH}` | `AWAITING_MOVES` | `AWAITING_SWITCH` |
| 3 | player1 sends `MOVE Flamethrower` | locked in | `AWAITING_SWITCH` |
| 4 | player2 sends `SWITCH Alakazam` | locked in | `AWAITING_SWITCH` (`ERROR FAINTED_POKEMON_SELECTED`) |
| 5 | player2 sends `SWITCH Gengar`, `STATE_UPDATE awaiting {p1: null, p2: MOVE}` | locked in | `AWAITING_MOVES` |
| 6 | player2 sends `MOVE Hypnosis` | locked in | locked in |
| 7 | Both regions final | → `EVALUATE_ROUND` (round 4) | |
