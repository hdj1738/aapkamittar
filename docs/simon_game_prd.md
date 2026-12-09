# Simon Says Memory Game Product Requirements Document

## 1. Overview
The Simon Says game is a single‑player memory game where the system presents an increasing sequence of colored button presses. The player must repeat the sequence exactly. The game ends on a mistake or timeout, and the player can restart.

## 2. Functional Requirements
| ID | Requirement | Description |
|----|-------------|-------------|
| FR-01 | Sequence Generation | The system generates a random sequence of colors (red, green, blue, yellow) that grows by one element each round. |
| FR-02 | Visual Cue | Each color button lights up (changes appearance) for a short duration to indicate the sequence. |
| FR-03 | Player Input | The player can click any of the four buttons to input their response. |
| FR-04 | Input Validation | After each click, the system checks if the input matches the expected sequence element. |
| FR-05 | Round Counter | The UI displays the current round number, starting at 1. |
| FR-06 | Timeout | If the player does not click within 5 seconds after the sequence ends, the game ends. |
| FR-07 | Game Over State | On mistake or timeout, the UI shows a “Game Over” message and a “Restart” button. |
| FR-08 | Restart | Clicking “Restart” resets the sequence, round counter, and starts a new game. |

## 3. UI Layout
- **Game Area**: A 2x2 grid of large colored buttons (red, green, blue, yellow). Each button occupies 50% width and height of the game area.
- **Round Counter**: A text element above the grid displaying “Round: X”.
- **Game Over Overlay**: When the game ends, a semi‑transparent overlay covers the grid, showing “Game Over” and a centered “Restart” button.

## 4. Gameplay Flow
1. **Start**: Player opens the game page. The round counter shows 1. The system generates a 1‑element sequence and lights up the corresponding button.
2. **Player Turn**: Player clicks buttons to repeat the sequence. After each click, the system validates the input.
3. **Success**: If the player completes the sequence correctly, the round counter increments, a new element is added to the sequence, and the system lights up the new sequence.
4. **Failure**: If the player clicks a wrong button or fails to click within 5 seconds, the game enters the Game Over state.
5. **Restart**: Player clicks the Restart button to reset the game.

## 5. Acceptance Criteria
- The PRD file `docs/simon_game_prd.md` exists.
- The PRD contains sections: Overview, Functional Requirements, UI Layout, Gameplay Flow, Acceptance Criteria.
- Each functional requirement is clearly numbered and described.
- UI layout describes button colors, positions, and the round counter.
- Gameplay flow outlines the exact sequence of events from start to restart.
- Acceptance criteria list matches the verification rules.
