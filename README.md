# Mate in 1: Speed Puzzles

A small browser game: you get a series of chess positions where the side to move
can checkmate in one move, and you find the mate as fast as you can.

The game is one self-contained file, `index.html` (HTML, CSS and JavaScript,
with [chess.js](https://github.com/jhlywa/chess.js) bundled inside). There is no
build step.

There are two ways to play:

| | Open `index.html` directly | Run `server.py` |
|---|---|---|
| Players | Local players on this browser | Accounts with a username and password |
| Leaderboard | This device only | Shared by everyone on the server |
| Personal stats page, achievements | No | Yes |
| Needs | Nothing | Python 3.9+ (standard library only) |

## How to run

**Offline:** open `index.html` in a current browser (Chrome, Firefox, Safari or
Edge, desktop or mobile). Double-clicking the file works. Any static web server
works too, for example `python3 -m http.server 8000`.

**With accounts:**

```sh
python3 server.py                  # then open http://127.0.0.1:8000/
python3 server.py --host 0.0.0.0   # let other devices on your network play
```

The server stores everything in `data/mate-in-1.sqlite3`, which it creates
next to `server.py`. Use `--db PATH` to put it somewhere else, and back that
file up. `python3 server.py --help` lists every option. If a player forgets
their password, run `python3 server.py --reset-password NAME`. It asks for a
new password and signs that player out everywhere. There's no email, so there's
no self-service reset.

To put the game on the internet, run the server behind a reverse proxy that
handles HTTPS, such as Caddy or nginx. Start it with
`--trust-proxy --secure-cookies`, and keep `--host 127.0.0.1` so only the proxy
can reach it.

**Tests:**
- `python3 -m unittest discover -s tests` runs the server tests (standard
  library only).
- **Self-test:** open `index.html?test=1`. The page validates every puzzle and runs
the move-judging checks, then shows a pass/fail report. The result is also logged
to the console and stored in `window.__selfTest`.

## How to play

- The board is shown from the side to move. The chip under the board says
  "White to move" or "Black to move".
- Move by **click-to-move** (click a piece, then a highlighted square) or by
  **drag-and-drop**, with a mouse or on a touch screen.
- A promotion opens a picker for queen, rook, bishop or knight. Underpromotion
  mates are included.
- **Mate:** success animation, then the next puzzle after 600 ms. The clock is
  paused during that gap.
- **Legal but not mate:** the board shakes, you get one error, the piece goes
  back and you try again.
- **Illegal move:** the piece snaps back. No penalty.
- **Three errors**, or the 2-minute limit, ends the run. If a run ends
  mid-puzzle, an arrow briefly shows a mating move.
- Puzzles get harder the more you solve.

### Modes

| Mode | Goal | Score |
|---|---|---|
| **Time Attack** | Solve as many as possible in 2:00 | Puzzles solved |
| **Sprint** | Solve 10 as fast as possible | Total time, plus 5 s per error |

Both modes follow the general rules: three errors end the run, and no run lasts
longer than 2 minutes. A Sprint that ends early (three errors, or 2:00 including
penalties) is recorded as "did not finish" and does not set a best.

### Players and leaderboard (offline)

This section is about playing from the file. With `server.py`, see the
accounts section below.

On first launch the game asks **who's playing**. Every finished run is recorded
for the current player. **Switch** on the menu opens the player list, where you
can choose, add, rename or delete players. Deleting asks first and removes that
player's results. Typing a name that already exists selects that player, and
leaving the name empty creates "Player N".

The **leaderboard** opens from the menu or the end screen and has a tab for each
mode. Each player appears once, ranked by their best:

| Mode | Ranked by | Other columns |
|---|---|---|
| **Time Attack** | most solved | average solved per run, runs played |
| **Sprint** | lowest total time | finished Sprints out of those started, runs played |

A tie goes to whoever reached the score first. The current player's row is
highlighted, and their last five runs in that mode are listed below the table.
The end screen shows your rank, for example "Alice · #2 of 4 on the leaderboard".

A run counts once it ends: by time, by three errors or by completing a Sprint.
A run abandoned with `R` or the menu button isn't recorded. A Time Attack run
with 0 solved, or a Sprint that didn't finish, counts as a run but never as a
best.

**Saving.** Players, bests and the last 500 runs are kept in `localStorage`
under `mate-in-1/v1`. The leaderboard is still there after you reload, close
the browser or restart the computer. The data belongs to that browser on that
device, so it isn't shared between devices or browsers, and clearing site data
deletes it.
- If two tabs are open, results from one appear in the other's menu or
  leaderboard straight away. Each save reads the latest data first, so neither
  tab overwrites the other.
- A save from an earlier version of the game (bests only) becomes a player named
  "Player 1" with those bests. You can rename it.
- Damaged saved data is cleaned up on load rather than breaking the game.
- If storage is unavailable, for example in some private modes, everything is
  kept in memory for the session.

### Accounts, stats and achievements (with `server.py`)

When the page comes from `server.py`, the menu offers **Sign in** and
**Create account**. You can also play as a guest, whose runs aren't saved. If
you finish a run as a guest and then sign in or create an account from the end
screen, that run is saved to the account.

- **Usernames:** 3–20 letters, digits, dots, dashes or underscores, and unique
  regardless of letter case.
- **Passwords:** at least 8 characters.

Signed in, every finished run goes to the server. The end screen shows your
rank and any newly unlocked achievements. The leaderboard has the same layout
as the offline one, but lists every account on the server: the top 50 per
mode, plus your own row if you're further down.

**My stats** (on the menu) opens a full page with:

- **Overview:** puzzles solved and seen, runs, accuracy, average and fastest
  solve, best streak, time played and achievements earned.
- **Personal bests:** your best and leaderboard rank in each mode.
- **Progress:**
  - A column chart of Time Attack scores over your last 30 runs.
  - A line chart of Sprint times over your last 30 finished Sprints.
  - Both charts label your best and latest values and show each run's value
    on hover, or with the arrow keys after focusing the chart.
  - Each chart can also be shown as a table.
- **By difficulty:** how often you solve easy, medium and hard puzzles on the
  first try, with your average solve times.
- **Mate patterns:** your strongest patterns and the ones that need practice,
  among patterns you've seen at least 3 times.
- **Achievements:** all 17, with the date you earned each one, or a progress
  bar for those you haven't.
- **Recent runs.**
- **Account:** change password (this signs out your other devices), sign out,
  or delete your account (this needs your password and removes all your data).

**Achievements**

| Achievement | Goal |
|---|---|
| First mate | Solve your first puzzle |
| Century / Mate machine | Solve 100 / 500 puzzles |
| Regular | Play 25 runs |
| Double digits / Twenty in two / Blitz master | Solve 10 / 20 / 30 in one Time Attack |
| Sprinter | Finish a Sprint |
| Under a minute / Lightning | Finish a Sprint in under 1:00 / 0:30 |
| Flawless | Finish a Sprint without an error |
| On fire / Unstoppable | Solve 15 / 30 in a row without an error |
| Hard case | Solve 25 hard puzzles |
| Snap | Solve a hard puzzle in under 3 seconds |
| Pattern collector | Solve 15 different mate patterns |
| Rule lawyer | Solve an en passant, a castling and an underpromotion mate |

**If the connection drops:**
- A run that can't be uploaded is kept in the browser and sent on your next
  visit. The end screen says so.
- If your session has expired, the end screen asks you to sign in again and
  then saves the run.
- A resent run is only counted once.

**How a run is scored.** The game sends one record per puzzle shown: the puzzle,
whether you solved it, your wrong moves and the time you took. The server works
out the score and checks it against the game's rules:
- the puzzles exist;
- only the last puzzle can be unsolved;
- three errors, and only three errors, end a run;
- the time limit includes Sprint penalties;
- a Sprint finishes only after 10 solves.

The server reads the puzzle list and `CONFIG` from `index.html`, so the two
can't drift apart.

**Security**
- **Passwords:** hashed with scrypt, with a random salt per user. They are never
  stored or logged. Unknown usernames take the same time to check as real ones.
- **Sessions:** a random 256-bit token in an `HttpOnly`, `SameSite=Strict`
  cookie, valid for 30 days. Only a SHA-256 hash of the token is stored.
- **Protection against cross-site requests:** every change must be a
  same-origin JSON `POST` with an `X-Mate-In-1` header, which other sites can't
  send.
- **Rate limits:** on failed sign-ins (per IP and per username), and on
  sign-ups per IP.
- **Content-Security-Policy:** the page is served with one that allows only its
  own inline scripts, by hash (computed from `index.html` at start-up), and
  requests to its own server.
- **What gets served:** `/` and `/api/*` only. No other file in the folder can
  be downloaded.

### Keys

| Key | Action |
|---|---|
| Arrow keys + `Enter`/`Space` | Move around the board and select or move pieces |
| `Esc` | Deselect, cancel the promotion picker, or leave the leaderboard or player list |
| `R` | Restart the run |
| `Space` | Start the next run from the end screen |

`R`, `M` and `Space` do nothing while you're typing a name.
| `M` | Mute or unmute |

The header also has buttons for sound, light/dark theme (the default follows
your system) and the mode menu.

## How the puzzles are judged

Solutions are **not stored**. When you make a move, the game plays it with
chess.js and asks whether the opponent is now checkmated (in check with no
legal reply). If not, the move is taken back. So every mating move counts,
including in positions with several mates (one puzzle has 11).

## Puzzle data

There are **1,012 puzzles**: 62 written by hand for this game (ids 1–62) and
950 taken from the [Lichess puzzle database](https://database.lichess.org/#puzzles)
(ids 63–1012).

**Lichess puzzles (ids 63–1012).** The Lichess puzzle database is released under
CC0 (public domain). The 950 puzzles are real-game positions tagged `mateIn1`.
Each has a well-established rating (rating deviation ≤ 85, at least 800 plays,
popularity ≥ 85), and its first mate is the one Lichess gives. The colour to
move is the one that mates. Each puzzle has at most two mating moves, and most
have exactly one. No two come from the same game, and no position appears twice
(in either orientation). They were picked to spread evenly across the rating
range, in 25-point steps, and across 32 mate patterns:
- **Named mates:** Opera, Pillsbury, epaulette, hook, corner, swallow's tail,
  blind swine, Morphy, dovetail, triangle, kill box, Vukovic, Balestra, Arabian,
  Anastasia, Boden, double-bishop, smothered and back-rank (each 14–37 times).
- **Special moves:** discovered and double check, pins, promotion, three
  underpromotions, six en passant mates and a castling mate.
- **By mating piece:** plain queen, rook, bishop, knight, pawn and king mates.

They were added in two batches: ids 63–212 first, then 213–1012. Each entry
keeps:

- `src`: the Lichess puzzle id, so `lichess:32VDZ` is
  `https://lichess.org/training/32VDZ`.
- `rating`: the Lichess rating its difficulty tier comes from.
- `last`: the opponent's move that led to the position. The game highlights it
  and says "Black just played c7–g3", as Lichess does.

**Hand-written puzzles (ids 1–62)** are part of this project, under the same
terms as the rest of it. They include:

- **Pattern mates:** back-rank, smothered, Arabian, Anastasia, Boden, epaulette,
  Opera, Greco, Morphy, swallow's tail, corridor, pawn mate, plus queen, rook and
  knight mates with different kinds of support.
- **Special moves:** discovered mate, double-check mate, a mate made by a king
  move, a pin, promotion, two knight-underpromotion mates, two en passant mates
  and a castling mate (O-O-O#).
- **Famous games and opening traps:** Scholar's mate, Fool's mate, Légal's mate,
  the Blackburne–Shilling, Englund, Budapest, Siberian and From's Gambit traps,
  the Caro-Kann smothered mate (6.Nd6#), Réti–Tartakower 1910, Morphy's Opera
  Game 1858, Anderssen's Immortal Game 1851 and Lasker–Thomas 1912 (Kd2# or
  O-O-O#). These positions are well-known historical facts and are not under
  copyright.

During play, each puzzle may be shown with **colours reversed**: the board is
flipped top to bottom and the colours swapped. This gives 2,024 positions and
balances White and Black to move. Each run shows every puzzle once (in one of
its two orientations) before any reversed twin appears.

Difficulty runs from 1 (easy) to 3 (hard): 337 easy, 337 medium and 338 hard.
For the Lichess puzzles the tier comes from the puzzle rating:

| Tier | Rating | Lichess puzzles | Ratings in the set |
|---|---|---|---|
| Easy | below 1000 | 311 | 461–999 |
| Medium | 1000–1399 | 314 | 1000–1396 |
| Hard | 1400 and up | 325 | 1400–2397 |

The next
puzzle is picked so that its difficulty tracks the number solved so far, with a
little randomness.

### Validation

Every puzzle and its reversed twin is checked, and any position that fails is
dropped and logged to the console. The legality checks (first two below) run
for the whole set at load, which takes a few milliseconds. The mate search runs
for each puzzle the first time it is picked, which takes about 1 ms during the
pause before the puzzle appears. This way start-up time doesn't grow with the
size of the set. The checks are:

- The FEN parses (chess.js `validateFen` plus loading).
- The position is legal: the side not to move is not in check, there are at most
  8 pawns and 16 pieces per side, extra pieces are covered by missing pawns
  (promotions), there are at most two checking pieces, castling rights match a
  king and rook on their home squares, and an en passant square matches a pawn
  that has just moved two squares.
- The position is not already checkmate or stalemate.
- The side to move has at least one mate in 1.

`?test=1` runs all of this, and also checks the following:

- A non-mating legal move in every puzzle is rejected and leaves the position
  unchanged.
- Illegal moves are reported as illegal.
- Every mating move in every puzzle is accepted: 2,112 moves across both
  orientations, including the 30 puzzles that have more than one mate.
- The fast mate search finds exactly the same mates as playing every legal move
  and asking chess.js whether it mates. The fast search reads the `#` that
  chess.js puts on mating moves. Replaying is about 5× slower, so this check
  uses a fixed sample of 556 positions:
  - every hand-written puzzle;
  - every special-move puzzle;
  - every 8th Lichess puzzle, in both orientations.

  A move wrongly flagged as mate would still be caught, because every flagged
  mate in every position is played and checked (above). The whole self-test
  takes about 7 s on a desktop browser.
- There are at least 1,000 puzzles, ids are unique and each difficulty tier has
  at least 300.
- Every recorded `last` move fits its position in both orientations: the start
  square is empty, and the end square holds a piece of the side that just moved.
- Special cases: c8=Q and c8=R mate but c8=B does not; f8=N mates but f8=Q does
  not; e.p. capture; O-O-O mates but Rd1 does not; both double-check mates.
- The validator rejects deliberately broken positions.
- Players and leaderboard, run on throwaway data so real saves are untouched:
  - Migrating an old save.
  - Cleaning up damaged data.
  - Name rules: trimming, duplicates and renaming.
  - How bests are set in each mode, and how players are ranked.
  - Deleting a player.
  - The 500-run history cap.
  - Loading a saved store back unchanged.

### Adding puzzles

Add an entry to the `PUZZLES` array near the top of the script in `index.html`:

```js
{ id: 1013, fen: "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", difficulty: 1, theme: "back-rank" },
```

- `id`: a unique number.
- `fen`: the position, with the side to move having a mate in 1. For an en passant
  mate, set the e.p. square; the game then highlights the opponent's double pawn
  push as the last move.
- `difficulty` (optional, 1–3, default 2) and `theme` (optional, shown after the
  solve).
- `last` (optional): the opponent's previous move in UCI form, such as `"e7e5"`
  or `"b2b1q"`, highlighted when the puzzle appears. Give it from the side of the
  `fen`; the reversed twin gets the mirrored move automatically.
- `src` and `rating` (optional): where the puzzle came from. The game doesn't use
  them.

For a Lichess puzzle, the CSV's `FEN` is the position *before* the opponent's
move. Play the first move in `Moves` on it to get the puzzle's `fen`. That first
move is `last`, and the second move is a mate.

Then open `index.html?test=1`. A bad position is listed with the reason (for
example "no mate in 1 for the side to move" or "side not to move is in check"),
and it is dropped from play.

## Code layout

The script in `index.html` is split into sections:

1. **Puzzle data:** `PUZZLES`.
2. **Config and modes:** `CONFIG` (time limit, penalties, delays) and `MODES`.
3. **Validation and mate detection:** pure functions (`positionProblems`,
   `findMatingMoves`, `validatePuzzle`, `evaluateMove`, `mirrorFen`), used by
   both the game and the self-test.
4. **Storage, players and audio:** `localStorage` with an in-memory fallback.
   It includes pure functions for the player data (`normalizeStore`,
   `addPlayer`, `renamePlayer`, `deletePlayer`, `applyRun`, `leaderboard`),
   which the self-test checks on throwaway data. It also plays Web Audio tones
   (no audio files).
5. **Board rendering:** 64 buttons, updated in place. No layout changes between
   puzzles.
6. **Input handling:** pointer events (one code path for mouse, pen and touch)
   and the keyboard.
7. **Game state machine:** `menu → playing → feedback → next | ended`. Each
   run also keeps a record for every puzzle shown (`run.attempts`).
8. **Self-test.**

Online accounts (section 4c) cover:
- finding out whether the page came from `server.py` (`GET api/me`);
- the `api()` helper;
- uploading runs, and the queue for runs that couldn't be uploaded.

The screens for signing in, stats and the leaderboard sit next to the menu
code.

All mutable state lives in a single `game` object.

`server.py` is the server:
- **HTTP:** standard library `ThreadingHTTPServer`.
- **Storage:** SQLite, with tables `users`, `sessions`, `runs`, `attempts` and
  `achievements`.
- **`score_run()`:** a pure function that checks and scores a run.
- **Queries:** the leaderboard, stats and achievements.

Its tests are in `tests/test_server.py`.

## Accessibility

- Every square is a button with an `aria-label` such as "e4, white knight", and
  the label notes when a square is selected, a legal move or in check.
- The board can be played fully from the keyboard, and focus outlines are
  visible.
- Status messages are announced through an `aria-live` region.
- With `prefers-reduced-motion`, the shake and bounce animations become colour
  flashes.

## Credits and licences

- **chess.js** v1.4.0 by Jeff Hlywa, BSD-2-Clause. It is bundled in
  `index.html`, and its licence text is reproduced there.
- **Chess piece artwork** was drawn for this game as simple SVG shapes. No
  third-party piece set is used.
- **Puzzles:** ids 1–62 are original to this project. Ids 63–1012 are from the
  [Lichess puzzle database](https://database.lichess.org/#puzzles), released
  under CC0. See [Puzzle data](#puzzle-data).

## Known limitations

- Offline, the leaderboard covers the players on one browser and device. Run
  `server.py` for a shared one.
- **Scores can be faked.** The game runs in the player's browser, so a
  determined player could send a made-up record that fits the rules (for example,
  impossibly fast solves). The server rejects anything that breaks the rules but
  can't prove a human played. Fixing this would need the server to hand out the
  puzzles and time each move itself.
- There's no email, so there's no password recovery for players. The server's
  admin can use `--reset-password`.
- A player can be locked out of signing in for 15 minutes if someone keeps
  guessing their password. That's the price of the brute-force limit.
- `server.py` is a single process using Python's built-in HTTP server and
  SQLite. That's fine for a club, a classroom or a group of friends, not for
  thousands of players at once.
- Time Attack pauses the clock while the browser tab is hidden, so you don't
  lose time to a tab you aren't looking at.
- The board is centred and scales to fit the window. Below about 320 px wide the
  header gets crowded.
- Sound starts after your first click or key press, as browsers require. If the
  device has no audio output, the game stays silent.
