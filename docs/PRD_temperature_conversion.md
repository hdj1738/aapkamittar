# Temperature Conversion Feature

## Overview
The Temperature Conversion feature allows users to convert temperatures between Celsius, Fahrenheit, and Kelvin. The feature is exposed through both a user interface (UI) component and a RESTful API endpoint.

## Supported Units
- **Celsius (°C)**
- **Fahrenheit (°F)**
- **Kelvin (K)**

## Conversion Formulas
| From \ To | Celsius (°C) | Fahrenheit (°F) | Kelvin (K) |
|-----------|--------------|-----------------|------------|
| Celsius (°C) | 1 | (°C × 9/5) + 32 | °C + 273.15 |
| Fahrenheit (°F) | (°F − 32) × 5/9 | 1 | ((°F − 32) × 5/9) + 273.15 |
| Kelvin (K) | K − 273.15 | (K − 273.15) × 9/5 + 32 | 1 |

## UI Behavior
1. **Input Field** – Users enter a numeric value.
2. **Unit Selector** – Two dropdowns: one for the source unit, one for the target unit.
3. **Convert Button** – Triggers conversion.
4. **Result Display** – Shows the converted value with the target unit symbol.
5. **Validation** – Non‑numeric input shows an inline error message.
6. **Accessibility** – All controls are keyboard navigable and have appropriate ARIA labels.

## API Endpoint
- **POST** `/api/temperature/convert`
  - **Request Body**:
    ```json
    {
      "value": 100,
      "fromUnit": "Celsius",
      "toUnit": "Fahrenheit"
    }
    ```
  - **Response**:
    ```json
    {
      "convertedValue": 212,
      "fromUnit": "Celsius",
      "toUnit": "Fahrenheit"
    }
    ```
  - **Error Responses**: 400 for invalid units or missing fields.

## Acceptance Criteria
### UI
- [ ] Input field accepts numeric values only.
- [ ] Selecting source and target units updates the conversion result correctly.
- [ ] Invalid input displays an error message.
- [ ] Result is displayed with correct unit symbol.
- [ ] Component is fully accessible (keyboard, ARIA).

### API
- [ ] POST `/api/temperature/convert` returns correct conversion for all unit pairs.
- [ ] Response status 200 on success.
- [ ] Response status 400 with meaningful error message for invalid input.
- [ ] API is documented in OpenAPI format.

## Non‑Functional Requirements
- **Performance**: Conversion logic executes in O(1) time.
- **Security**: Input is validated to prevent injection attacks.
- **Internationalization**: Unit symbols and error messages are localizable.
- **Testing**: Unit tests cover all conversion formulas and edge cases.
