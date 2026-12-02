# Individual Contribution Report

- **Name:** Nada Hany Mahmoud Abdelati
- **Student ID:** 2509115192
- **GitHub Username:** nadahany2004-hub
- **Role:** Application Service Layer (Prescription Workflow Orchestration)

## Files & Modules Contributed
- **Prescription Service (`services/`):** `services/prescription_service.py` (implementation of the provided skeleton file)

## Detailed Summary of Contributions
1. **Prescription Service (`services/prescription_service.py`) — PR [#1](https://github.com/iLoTeKk/MedGaurd/pull/1):**
   - The file skeleton (class and method signatures with docstrings) was provided by the team; I wrote the implementation of every method, building on the team's `domain/` and `database/` code.
   - **Service setup (`__init__`):** dependency injection of the repository, safety rules, and alert channels, defaulting to the four clinical rules (`DosageRule`, `DuplicateIngredientRule`, `DrugInteractionRule`, `AllergyConditionRule`) when none are given.
   - **`prescribe()` end-to-end workflow:**
     1. Verifies that the patient and medication exist (`NotFoundError`) and that the clinician may access the patient (`AuthorizationError`).
     2. Runs every `SafetyRule` polymorphically and combines the results into one report using `SafetyReport.__add__`.
     3. Chooses the final status through the Strategy-pattern policies via `get_policy()` (`strict` / `override`).
     4. Looks up conflict-free alternatives in the same therapeutic class when the status is `BLOCKED` or `NEEDS_OVERRIDE`.
     5. Builds a `SafetyAlert` for non-approved outcomes and saves the prescription and alert together in one repository transaction.
     6. Dispatches the alert to every configured `AlertChannel` only after the data is saved, so a failing channel cannot undo a stored prescription.
     7. Returns a complete `PrescriptionDecision` with a clear next-step message for each status (`APPROVED`, `OVERRIDDEN`, `NEEDS_OVERRIDE`, `BLOCKED`).
   - **Patient access control:** private helper `_get_accessible_patient` so doctors can only open their own patients, while pharmacists can review patients for overrides.
   - **`list_patients_for_user()`** and **`get_patient_overview()`:** the overview returns the patient profile, conditions, prescription history, graph data, and the medication list used by the prescribe form.
   - **`register_patient()`:** validates patient ID, name, age (0–130), and weight (0–500 kg), safely converts form string values, rejects duplicate patient IDs, cleans condition codes, and saves the patient under the logged-in clinician.

## Pull Request List
| PR | Contribution |
|----|--------------|
| [#1](https://github.com/iLoTeKk/MedGaurd/pull/1) | Implementation of `services/prescription_service.py` |

## Verification
- Tested the service end-to-end with `InMemoryRepository` and the team's seed data before opening the PR: Ibuprofen for a Warfarin patient is `BLOCKED` with Paracetamol suggested, Amoxicillin for a penicillin-allergic patient is `BLOCKED` with Azithromycin suggested, overdoses are `BLOCKED`, a pharmacist override with a reason becomes `OVERRIDDEN`, and doctor overrides, missing reasons, unknown medications, and access to other doctors' patients are rejected cleanly.
- PR #1 was reviewed and merged into `main` by the repository owner (`iLoTeKk`).
- The original skeleton of `services/prescription_service.py` is not claimed as my work. Later changes made by other team members to this file (input hardening by `iLoTeKk` and `halaalhibi`, and the pharmacist patient-listing update) are also not claimed.
