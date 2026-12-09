# Simon Says Memory Game Product Requirements Document

## Overview
Simon Says is a single‑player memory game where the player must repeat an increasingly long sequence of colored button presses. The game is implemented as a self‑contained `index.html` file with inline CSS and JavaScript, requiring no external libraries or frameworks.

## Functional Requirements
1. **Game Initialization** – On page load, the game displays four colored buttons (red, green, blue, yellow) arranged in a 2x2 grid.
2. **Sequence Generation** – The game randomly selects one of the four buttons to start the sequence. With each successful round, a new random button is appended to the sequence.
3. **Playback** – The current sequence is highlighted (buttons light up) with a short delay between each button to allow the player to observe the pattern.
4. **Player Input** – After playback, the player clicks the buttons to repeat the sequence. Input is accepted only after playback completes.
5. **Round Counter** – A visible counter displays the current round number, starting at 1.
6. **Error Handling** – If the player clicks an incorrect button or fails to respond within a configurable timeout (e.g., 5 seconds per input), the game ends.
7. **Game Over State** – Upon error, the game displays a “Game Over” message, the final round reached, and a “Restart” button.
8. **Restart Behavior** – Clicking the “Restart” button resets the sequence, round counter, and starts a new game.

## UI Specification
- **Buttons**: Four square buttons, each 100px × 100px, colored red, green, blue, and yellow. Buttons have a subtle border and a hover effect.
- **Sequence Highlight**: When a button is part of the sequence, it briefly changes to a lighter shade or adds a glow effect for 300 ms.
- **Round Counter**: A text element positioned above the grid, e.g., “Round: 3”.
- **Game Over Overlay**: A semi‑transparent overlay covering the grid, displaying “Game Over – Round 3” and a centered “Restart” button.
- **Accessibility**: Buttons have `aria-label` attributes (e.g., “Red button”) and support keyboard focus.

## Gameplay Flow
1. **Start** – Page loads; round counter shows 1.
2. **Sequence Playback** – The first button lights up; after a pause, the sequence ends.
3. **Player Turn** – Player clicks buttons in order. Each click is validated immediately.
4. **Success** – If the sequence is correctly reproduced, increment round counter, append a new random button, and repeat from step 2.
5. **Failure** – On incorrect click or timeout, transition to Game Over state.
6. **Restart** – Player clicks Restart; game resets to initial state.

## Error Conditions
- **Incorrect Input**: Player clicks a button that does not match the expected sequence.
- **Timeout**: Player does not click the next button within the allotted time.
- **Unexpected Input**: Any other interaction that violates the game rules (e.g., clicking during playback).

## Acceptance Criteria
- The document file `docs/PRD_SimonSays.md` exists.
- The file contains the headings: Overview, Functional Requirements, UI Specification, Gameplay Flow, Error Conditions, Acceptance Criteria.
- All sections are present and formatted with Markdown headings (`#`, `##`).
- No placeholder text (e.g., TODO, TBD) is present.
- The document is concise yet complete, suitable for guiding implementation.
