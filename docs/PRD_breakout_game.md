# Breakout Game PRD

## Overview
The Breakout game is a classic arcade-style game where the player controls a paddle to bounce a ball and destroy rows of bricks. The game is implemented as a single self‑contained HTML file with inline CSS and JavaScript.

## Gameplay Mechanics
- **Paddle**: Controlled by the left/right arrow keys or mouse movement.
- **Ball**: Moves continuously, bouncing off walls, the paddle, and bricks.
- **Bricks**: Arranged in multiple rows; each brick disappears when hit by the ball.
- **Lives**: The player starts with 3 lives; a life is lost when the ball falls below the paddle.
- **Score**: Points are awarded for each brick destroyed.
- **Game Over**: The game ends when all lives are lost.

## Features
1. **Responsive paddle control** via keyboard and mouse.
2. **Dynamic ball physics** with realistic bounce angles.
3. **Multiple brick rows** with varying colors.
4. **Life counter** displayed on screen.
5. **Score counter** displayed on screen.
6. **Game over screen** with final score.
7. **Single file**: All CSS and JavaScript are inline; no external dependencies.

## Technical Requirements
- Plain HTML5, CSS3, and vanilla JavaScript.
- No TypeScript, build steps, or external libraries.
- The final file must be named `games/breakout/index.html`.
- The file must be self‑contained and load correctly in modern browsers.

## Acceptance Criteria
- The game must run without errors in a browser.
- All features listed above must be functional.
- The file must be a single HTML file with inline styles and scripts.
- The PRD must be stored at `docs/PRD_breakout_game.md`.

## Permission Request
I, the Product Manager, request permission to write to the directory `games/breakout/` for the Frontend Engineer to implement the game.
