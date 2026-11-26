# Prompt Template: "Mate in 1" Speed Puzzle Game

> **How to use this template:** Replace every `{{PLACEHOLDER}}` with your choice (defaults are given in brackets), delete any section you don't need, and give the whole document to the coding agent.

---

## Role

You are an experienced game developer who knows chess well. Build a small, polished, playable game. In it, the player gets a series of **mate-in-1 chess puzzles** and must find the checkmating move as fast as possible.

## Goal

Ship a working game that a player can open and enjoy right away. Correctness comes first: the move rules, mate detection and puzzle data must be right. Fast, responsive interaction is second, and visual polish is third.

## Tech Constraints

- **Platform:** `{{PLATFORM}}` [default: browser, a single self-contained `index.html` with inline CSS/JS]
- **Stack:** `{{STACK}}` [default: vanilla JS, no build step]
- **Allowed dependencies:** `{{DEPENDENCIES}}` [default: `chess.js` for move generation and validation is allowed, loaded from a CDN or bundled. No other libraries]
- **Board rendering:** `{{BOARD_RENDERING}}` [default: your own board built with CSS grid and Unicode chess glyphs or inline SVG pieces. No copyrighted piece sets]
- **Target devices:** `{{DEVICES}}` [default: desktop and mobile, with touch support]

## Core Gameplay

1. The player sees a board position in which the side to move has **at least one** move that delivers immediate checkmate.
2. A clear indicator shows whose turn it is ("White to move" / "Black to move"). The board is **oriented from the side to move**.
3. The player makes a move by:
   - **click-to-move**: click a piece, legal destinations are highlighted, then click the target square, **and**
   - **drag-and-drop**, including on touch screens.
4. Pawn promotion shows a small picker for queen, rook, bishop or knight. Underpromotion mates must be supported.
5. The move is checked with **real mate detection**: the move must be legal *and* leave the opponent in checkmate. **Never** compare against a single stored answer string. Some puzzles have several mating moves, and every one of them counts as correct.
6. **Correct:** show a short success animation on the mated king's square, record the solve time, and go to the next puzzle after `{{AUTO_ADVANCE_DELAY}}` [default: 600 ms].
7. **Wrong (legal but not mate):** `{{WRONG_MOVE_RULE}}` [default: shake the board, add one error, snap the piece back, and let the player try again].
8. **Illegal move:** the piece snaps back with no penalty.
9. Each game is 2 minutes long, pause the time for the short period in between a solved puzzle and rendering a new one. The puzzles should get harder the more you solve.
10. Three errors or time is up, end the game. Total score is the number of solved puzzles.

## Game Modes

Implement the modes marked ✅:

- ✅ **Time Attack** – solve as many puzzles as possible in `{{TIME_LIMIT}}` [default: 120 s].
- ✅ **Sprint** – solve `{{SPRINT_COUNT}}` [default: 10] puzzles as fast as possible; the score is total time including penalties.
- ⬜ **Survival** – the run ends after `{{LIVES}}` [default: 3] wrong moves.
- ⬜ **Zen** – no timer, practice only.

## Scoring & Stats

- Show a large live timer with hundreth-of-a-second precision, plus the puzzle counter and the current streak.
- End-of-run screen: score, average solve time, fastest solve, accuracy %, and a "Play again" button.
- Save personal bests per mode in `localStorage`. Wrap every storage call in `try/catch` and fall back to in-memory storage.
- Optional, `{{SHOW_SOLUTION}}` [default: on]: when the time limit runs out mid-puzzle, briefly show the mating move with an arrow.

## Puzzle Data

- **Source:** `{{PUZZLE_SOURCE}}` [default: a hard-coded array of at least 50 FEN positions you write and verify yourself].
  - Alternative: load from `{{PUZZLE_FILE_OR_URL}}`, for example a CSV export of the Lichess puzzle database (CC0) filtered by theme `mateIn1`. If you use the Lichess format, remember that the first move in `Moves` is the opponent's setup move. Apply it to the FEN before showing the position.
- **Format per puzzle:** `{ id, fen, difficulty? }`. The solution is computed at runtime, not stored.
- **Validation (required):** when the game loads, or in a build or test script, check every puzzle:
  - The FEN parses and the position is legal.
  - The side to move has **≥ 1** mate-in-1 move.
  - The position is not *already* checkmate or stalemate.
  - Drop or log any puzzle that fails these checks.
- **Variety:** include both colors to move, and mix the mating patterns: back-rank, smothered, queen-and-king, discovered, double check, promotion, en passant mate (if you can construct one), and castling mate (rare, but nice to have).
- **Ordering:** `{{ORDERING}}` [default: shuffled, never repeating within a run, with difficulty slowly rising if difficulty data exists].

## UI / UX Requirements

- One screen with this layout: header (mode, timer, score), the board centered and as large as fits, and a status line below it.
- Highlights: the selected piece, legal target squares, the last move, and the checked king.
- Show coordinates (a–h, 1–8) on the board edge.
- Keyboard: `Esc` deselects, `R` restarts the run, `Space` starts the next run from the end screen.
- Sound effects `{{SOUND}}` [default: on, with a mute toggle]. Generate short tones with the Web Audio API. No audio files.
- Accessibility: good contrast, visible focus outlines, `aria-label` on each square (for example "e4, white knight"), and support for `prefers-reduced-motion`.
- Theme: `{{THEME}}` [default: calm wood or green board with a dark UI, both light and dark modes].
- Performance: input to feedback in under 50 ms, and no layout shift when puzzles change.

## Out of Scope

- Playing full games or adding a chess engine
- Accounts, backends or online leaderboards (unless `{{ONLINE_LEADERBOARD}}` is set)
- Multi-move puzzles

## Code Quality

- Keep these concerns separate: puzzle data, game state (a small state machine: `menu → playing → feedback → next | ended`), board rendering, and input handling.
- No global mutable state outside one `game` object.
- Comment the validation and mate-detection logic.
- Include a small self-test, run with `?test=1` or as a separate script, that:
  1. validates every puzzle as described above,
  2. checks that a known non-mating legal move is rejected,
  3. checks that each alternative mate in a multi-solution puzzle is accepted.

## Deliverables

1. The playable game: `{{OUTPUT_FILES}}` [default: `index.html`].
2. A short `README.md` covering how to run the game, how to add puzzles, and where the puzzle data comes from and its license.
3. A summary in your final message: what you built, how many puzzles passed validation, and any known limitations.

## Acceptance Criteria (verify before finishing)

- [ ] Every puzzle in the set passes validation, and the self-test passes.
- [ ] Every mating move in a puzzle is accepted. Non-mating moves get the penalty, and illegal moves snap back.
- [ ] The board flips correctly when Black is to move.
- [ ] Click-to-move and drag-and-drop both work with mouse and touch.
- [ ] Promotion mates work through the picker.
- [ ] The timer, penalties, the end screen and saved bests all work in every enabled mode.
- [ ] The game works with no console errors in a current Chrome, Firefox and Safari, and on a 375 px wide mobile viewport.
- [ ] You actually played at least one full run of each enabled mode, using a browser or a headless test.

## Process

1. Briefly plan the file structure and state machine.
2. Build and validate the puzzle set **first**.
3. Build the board and input, then the game loop, then modes and scoring, then polish.
4. Run the self-test and fix every failure before polishing anything.
5. Report back using the Deliverables summary.