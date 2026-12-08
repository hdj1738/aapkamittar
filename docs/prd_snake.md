# Snake Game Product Requirements Document

## Overview
The Snake game is a classic arcade-style game where the player controls a snake that moves around a grid, eating food to grow longer while avoiding collisions with walls or itself. The goal is to achieve the highest possible score before the game ends.

## Gameplay
- The snake moves continuously in one of four directions (up, down, left, right).
- Food appears at random positions on the grid.
- Each time the snake eats food, it grows by one segment and the score increases.
- The game ends when the snake collides with the grid boundaries or with its own body.

## Controls
- **Arrow keys** or **WASD** to change the snake’s direction.
- **Spacebar** to pause/resume the game.
- **Esc** to exit to the main menu.

## Scoring
- Each food item eaten awards **10 points**.
- The current score is displayed in the top-left corner of the screen.
- A high‑score leaderboard is maintained locally.

## Acceptance Criteria
1. The snake moves smoothly and responds instantly to direction changes.
2. Food spawns at random, non‑occupied grid cells.
3. The score increments correctly and is displayed.
4. The game ends on collision with walls or self, showing a game‑over screen.
5. Controls work as specified on all supported platforms.
6. The PRD file `docs/prd_snake.md` exists and contains the sections listed above.
