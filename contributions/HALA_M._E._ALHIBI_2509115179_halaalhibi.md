# Individual Contribution Report

- **Name:** HALA M. E. ALHIBI
- **Student ID:** 2509115179
- **GitHub Username:** halaalhibi
- **Role:** Web Interface (Templates, Styling & Clinical Graph), Display Formatting, Account Registration & Input Validation

## Files & Modules Contributed
- **Web Templates (`web/templates/`):** `base.html`, `_components.html`, `login.html`, `dashboard.html`, `medications.html`, `patient.html`, `error.html`
- **Static Assets (`web/static/`):** `style.css`, `graph.js`
- **Display Formatting (`services/`):** `services/formatter.py` (implementation of the provided skeleton file)
- **Flask Registration Routes (`web/`):** additions to `web/app.py` (`/register` GET and POST routes only; the rest of the file is not claimed)
- **Input Validation:** additions to `domain/models.py` (dose NaN/infinity checks) and `services/prescription_service.py` (override reason, patient ID, and patient name validation)

## Detailed Summary of Contributions
1. **Web Interface (`web/templates/`, `web/static/`) — PR [#4](https://github.com/iLoTeKk/MedGaurd/pull/4):**
   - The team skeleton included empty placeholder files for `base.html`, `login.html`, `dashboard.html`, `patient.html`, `style.css`, and `graph.js`; I wrote their content. I created `_components.html`, `medications.html`, and `error.html` as new files.
   - Built the shared page layout (`base.html`) and reusable Jinja2 macros (`_components.html`), and implemented the dashboard, login, medications, patient chart, and error-page templates.
   - Wrote the stylesheet (`style.css`): page layout, cards, forms, tables, status indicators, and responsive presentation.
   - Implemented the interactive clinical graph (`graph.js`) with `vis-network`: loading graph JSON from `/api/patients/<id>/graph`, classifying and styling Patient/Medication/Ingredient/Condition nodes, rendering relationships, highlighting conflict paths in red, and handling loading, empty-data, and error states.
2. **Follow-up Web Interface Improvements:**
   - Add Patient dialog: selectable checkboxes for conditions and allergies, and decimal values for weight — PR [#7](https://github.com/iLoTeKk/MedGaurd/pull/7).
   - CSS styling and layout for the condition and allergy checkboxes — PR [#8](https://github.com/iLoTeKk/MedGaurd/pull/8).
   - Registration form on the login page, with switching between login and registration modes — PR [#9](https://github.com/iLoTeKk/MedGaurd/pull/9).
3. **Clinical Object Formatting (`services/formatter.py`) — PR [#6](https://github.com/iLoTeKk/MedGaurd/pull/6):**
   - The file skeleton (function signatures with `@singledispatch` and `@overload`) was provided by the team; I wrote the implementation of every function.
   - `format_display`: default fallback (including `None`), `date` as DD/MM/YYYY, `Conflict`, `SafetyReport` (including the no-conflicts case), and `PrescriptionDecision` (safety report, safer alternatives, and next step).
   - `normalize_dose_label`: builds clean dose labels (e.g. `400 mg`) from numbers or text, rejecting booleans, unsupported types, non-positive, NaN, and infinite values with `ValidationError`.
4. **Account Registration (`web/app.py`) — PR [#10](https://github.com/iLoTeKk/MedGaurd/pull/10):**
   - Added the `/register` page and submission routes, validating the username format (3–30 characters), full-name length (max 80), password length (max 128), and password confirmation.
   - Registered the user through the existing `AuthService.register_user`, then started a fresh session for the new user and redirected to the dashboard.
5. **Input & Data Validation:**

   - Dose validation: reject NaN and infinite doses in `PrescriptionRequest` before the dose range checks — PR [#11](https://github.com/iLoTeKk/MedGaurd/pull/11).
   - Prescription and patient validation in `PrescriptionService` — PR [#12](https://github.com/iLoTeKk/MedGaurd/pull/12): override reason limited to 500 characters; patient ID restricted to 1–20 letters, numbers, `-` or `_` (so IDs stay safe inside URLs); patient name limited to 80 characters.

## Pull Request List
| PR | Contribution |
|----|--------------|
| [#4](https://github.com/iLoTeKk/MedGaurd/pull/4) | Web interface, templates, styling, and clinical graph |
| [#6](https://github.com/iLoTeKk/MedGaurd/pull/6) | Clinical object and dosage-label formatting |
| [#7](https://github.com/iLoTeKk/MedGaurd/pull/7) | Dashboard Add Patient form improvements |
| [#8](https://github.com/iLoTeKk/MedGaurd/pull/8) | Styling for condition and allergy checkboxes |
| [#9](https://github.com/iLoTeKk/MedGaurd/pull/9) | Login page registration interface |
| [#10](https://github.com/iLoTeKk/MedGaurd/pull/10) | Registration routes and validation in `web/app.py` |
| [#11](https://github.com/iLoTeKk/MedGaurd/pull/11) | NaN and infinity checks for dose values |
| [#12](https://github.com/iLoTeKk/MedGaurd/pull/12) | Validation for override reason, patient ID, and patient name |

## Verification
- All 8 pull requests listed above were reviewed and merged into `main` by the repository owner (`iLoTeKk`).
- Existing project structure and files supplied by the team (including the original skeletons of the web templates, `services/formatter.py`, and `web/app.py`) are not claimed as my original work. Later changes made by other team members to files I worked on (for example, updates to `base.html` and `dashboard.html`) are also not claimed.
