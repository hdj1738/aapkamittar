# 2048 Puzzle Game Product Requirements Document

## 1. Overview
The 2048 puzzle game is a single‑page web application that can be delivered as a single self‑contained HTML file. The game uses only plain HTML, CSS, and JavaScript – no external libraries, frameworks, or build steps. The file is intended to be dropped into a folder such as `games/puzzle2048/index.html` and opened directly in a browser.

## 2. Functional Requirements

| Feature | Description |
|---------|-------------|
| **Game Board** | 4x4 grid of tiles. Each tile displays a number (2, 4, 8, …). Empty cells are blank. |
| **Tile Generation** | At game start and after each successful move, a new tile (value 2 or 4) appears in a random empty cell. |
| **Arrow‑Key Controls** | Up, Down, Left, Right keys slide tiles in the corresponding direction. |
| **Tile Merging** | When two tiles of the same value collide during a move, they merge into a single tile with double the value. The merge occurs only once per move per tile. |
| **Score Tracking** | The score is the sum of all merged tile values. It is displayed prominently above or below the board. |
| **Game Over Detection** | The game ends when no empty cells remain and no adjacent tiles can merge. A modal or overlay displays “Game Over” and the final score. |
| **Restart Button** | A button to reset the board to the initial state. |
| **Responsive Layout** | The board scales to fit the viewport while maintaining square tiles. |
| **Accessibility** | Tiles have `aria-label` attributes describing their value. The board has appropriate roles (`grid`, `gridcell`). |

## 3. UI Behavior

1. **Initial Load** – Two tiles appear at random positions. The score is 0.
2. **Key Press** – Tiles slide as far as possible in the pressed direction. If a merge occurs, the resulting tile’s value is added to the score.
3. **After Move** – If the board changed, a new tile is added. If the board did not change, no new tile is added.
4. **Game Over** – When no moves are possible, a modal overlay appears with the final score and a “Restart” button.
5. **Restart** – Clears the board, resets the score, and generates two new tiles.

## 4. Score Handling

- The score starts at 0.
- Each merge adds the new tile’s value to the score.
- The score is updated immediately after a move.
- The score is displayed in a dedicated `<div id="score">` element.

## 5. Game Over Conditions

- No empty cells **and** no adjacent tiles with equal values.
- The game over state is detected after each move.
- A modal overlay with the message “Game Over” and the final score is shown.
- The overlay blocks further key input until the user clicks “Restart”.

## 6. Non‑Functional Requirements

- **Self‑contained**: All CSS and JavaScript must be inline within the single HTML file.
- **No external dependencies**: The file must run in any modern browser without network access.
- **Performance**: Rendering and move logic must execute in < 50 ms on typical hardware.
- **Accessibility**: Use semantic HTML and ARIA attributes to support screen readers.
- **Maintainability**: Code should be modular with clear separation of concerns (model, view, controller) even though it is in a single file.

## 7. Acceptance Criteria

1. `docs/PRD_2048_game.md` exists.
2. The document contains sections: Overview, Functional Requirements, UI Behavior, Score Handling, Game Over Conditions, Non‑Functional Requirements, and Acceptance Criteria.
3. Each section clearly describes the corresponding feature or behavior.
4. The document is written in Markdown and is human‑readable.

---

*Prepared by the Product Manager.*