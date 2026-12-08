# Product Requirements Document

## Overview
The 2048 puzzle game is a single‑player sliding tile game played on a 4x4 grid. Tiles with the same number merge when they collide, doubling the number. The goal is to create a tile with the value 2048.

## Gameplay
- The board starts with two tiles (2 or 4) placed randomly.
- The player moves tiles using the arrow keys.
- All tiles slide as far as possible in the chosen direction.
- When two tiles of the same value collide, they merge into a single tile with the summed value.
- After each move, a new tile (2 or 4) appears in a random empty cell.
- The game ends when no moves are possible (no empty cells and no adjacent equal tiles).

## Controls
- **Arrow Up**: Move tiles up.
- **Arrow Down**: Move tiles down.
- **Arrow Left**: Move tiles left.
- **Arrow Right**: Move tiles right.

## Scoring
- The score is the sum of all merged tile values during the game.
- The score is displayed prominently above the board.

## Game Over
- The game over state is triggered when no legal moves remain.
- A modal or overlay displays "Game Over" and the final score.
- The player can restart the game from this state.

## Acceptance Criteria
1. The game board renders correctly with a 4x4 grid.
2. Arrow key input moves tiles as specified.
3. Tiles merge correctly and the score updates.
4. A new tile appears after each move.
5. The game over condition is detected and displayed.
6. The PRD file exists in `docs/prd.md` and contains all required sections.
