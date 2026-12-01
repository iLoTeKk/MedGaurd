"""In-memory implementation of PrescriptionRepository.

Stores clinical entities, relationships, prescriptions, and alerts in plain
Python dictionaries and lists so automated tests and offline runs can exercise
the full business logic without a running Neo4j server.
"""

from database.base import PrescriptionRepository
from domain.models import (
    Condition,
    Conflict,
    Ingredient,
    Medication,
    Patient,
    PrescriptionRequest,
    SafetyAlert,
    User,
    ValidationError,
)


class InMemoryRepository(PrescriptionRepository):
    """Concrete repository backed by in-memory Python data structures."""

    def __init__(self) -> None:
        """Initialize fresh per-instance collections for entities and relationships."""
        self._users: dict[str, User] = {}
        self._patients: dict[str, Patient] = {}
        self._patient_owner: dict[str, str] = {}
        self._patient_conditions: dict[str, set[str]] = {}
        self._conditions: dict[str, Condition] = {}
        self._ingredients: dict[str, Ingredient] = {}
        self._medications: dict[str, Medication] = {}
        self._med_ingredients: dict[str, set[str]] = {}
        self._interactions: dict[tuple[str, str], tuple[str, str]] = {}
        self._contraindications: dict[tuple[str, str], tuple[str, str]] = {}
        self._prescriptions: list[dict] = []
        self._alerts: list[tuple[str, SafetyAlert]] = []

    def _active_med_codes(self, patient_id: str) -> list[str]:
        """Return unique medication codes from APPROVED or OVERRIDDEN prescriptions."""
        seen: list[str] = []
        for rx in self._prescriptions:
            if rx["patient_id"] == patient_id and rx["status"] in ("APPROVED", "OVERRIDDEN"):
                if rx["med_code"] not in seen:
                    seen.append(rx["med_code"])
        return seen

    # --- Lifecycle -----------------------------------------------------------

    def init_schema(self) -> None:
        """No-op schema initialization for the in-memory store."""

    def close(self) -> None:
        """No-op close for the in-memory store."""

    # --- Users ---------------------------------------------------------------

    def get_user(self, username: str) -> User | None:
        """Return a stored User by username, or None if not found."""
        return self._users.get(username)

    def create_user(self, user: User) -> None:
        """Store a new User in memory, rejecting duplicate usernames."""
        if user.username in self._users:
            raise ValidationError(f"Username '{user.username}' already exists.")
        self._users[user.username] = user

    # --- Patients & Medications ----------------------------------------------

    def list_patients(self, owner_username: str | None = None) -> list[Patient]:
        """Return stored patients for owner_username, or all patients when owner_username is None."""
        if owner_username is None:
            patients = list(self._patients.values())
        else:
            patients = [
                patient
                for pid, patient in self._patients.items()
                if self._patient_owner.get(pid) == owner_username
            ]
        return sorted(patients, key=lambda p: p.id)

    def is_patient_managed_by(self, patient_id: str, owner_username: str) -> bool:
        """Return True if patient_id is linked to owner_username in memory."""
        return self._patient_owner.get(patient_id) == owner_username

    def get_patient(self, patient_id: str) -> Patient | None:
        """Return a stored Patient by ID, or None if not found."""
        return self._patients.get(patient_id)

    def get_patient_conditions(self, patient_id: str) -> list[Condition]:
        """Return all Condition objects linked to the given patient."""
        codes = self._patient_conditions.get(patient_id, set())
        items = [self._conditions[c] for c in codes if c in self._conditions]
        return sorted(items, key=lambda c: c.name)

    def get_patient_prescriptions(self, patient_id: str) -> list[dict]:
        """Return prescription history records for the given patient, newest first."""
        rows = [rx for rx in self._prescriptions if rx["patient_id"] == patient_id]
        return list(reversed(rows))

    def add_patient(
        self,
        patient: Patient,
        condition_codes: list[str],
        owner_username: str,
    ) -> None:
        """Store or update a patient, link their conditions, and record owner_username."""
        self._patients[patient.id] = patient
        self._patient_owner[patient.id] = owner_username
        existing = self._patient_conditions.setdefault(patient.id, set())
        for code in condition_codes:
            if code in self._conditions:
                existing.add(code)

    def list_medications(self) -> list[Medication]:
        """Return all stored medications sorted by name."""
        return sorted(self._medications.values(), key=lambda m: m.name)

    def get_medication(self, med_code: str) -> Medication | None:
        """Return a stored Medication by code, or None if not found."""
        return self._medications.get(med_code)

    # --- Clinical Safety Queries ---------------------------------------------

    def find_duplicate_ingredients(self, patient_id: str, med_code: str) -> list[Conflict]:
        """Check active prescriptions in memory for shared ingredients with med_code."""
        new_med = self._medications.get(med_code)
        if new_med is None:
            return []
        new_ings = self._med_ingredients.get(med_code, set())
        conflicts: list[Conflict] = []

        for active_code in self._active_med_codes(patient_id):
            active_med = self._medications.get(active_code)
            if active_med is None:
                continue
            shared = new_ings & self._med_ingredients.get(active_code, set())
            for ing_code in sorted(shared):
                ing = self._ingredients[ing_code]
                conflicts.append(
                    Conflict(
                        rule_name="DuplicateIngredientRule",
                        severity="MODERATE",
                        message=(
                            f"Patient already takes {active_med.name} containing active ingredient "
                            f"{ing.name} (also in {new_med.name})."
                        ),
                        path_nodes=[
                            patient_id,
                            f"MED:{active_code}",
                            f"ING:{ing_code}",
                            f"MED:{med_code}",
                        ],
                    )
                )
        return conflicts

    def find_drug_interactions(self, patient_id: str, med_code: str) -> list[Conflict]:
        """Check ingredient interaction pairs between active meds and med_code."""
        new_med = self._medications.get(med_code)
        if new_med is None:
            return []
        new_ings = self._med_ingredients.get(med_code, set())
        conflicts: list[Conflict] = []

        for active_code in self._active_med_codes(patient_id):
            active_med = self._medications.get(active_code)
            if active_med is None:
                continue
            for i1 in sorted(self._med_ingredients.get(active_code, set())):
                for i2 in sorted(new_ings):
                    pair = tuple(sorted((i1, i2)))
                    if pair in self._interactions:
                        severity, reason = self._interactions[pair]
                        ing1 = self._ingredients[i1]
                        ing2 = self._ingredients[i2]
                        conflicts.append(
                            Conflict(
                                rule_name="DrugInteractionRule",
                                severity=severity,
                                message=(
                                    f"{active_med.name} ({ing1.name}) interacts with "
                                    f"{new_med.name} ({ing2.name}): {reason}"
                                ),
                                path_nodes=[
                                    patient_id,
                                    f"MED:{active_code}",
                                    f"ING:{i1}",
                                    f"ING:{i2}",
                                    f"MED:{med_code}",
                                ],
                            )
                        )
        return conflicts

    def find_condition_contraindications(self, patient_id: str, med_code: str) -> list[Conflict]:
        """Check contraindications between med_code's ingredients and patient conditions."""
        new_med = self._medications.get(med_code)
        if new_med is None:
            return []
        cond_codes = self._patient_conditions.get(patient_id, set())
        conflicts: list[Conflict] = []

        for ing_code in sorted(self._med_ingredients.get(med_code, set())):
            for cond_code in sorted(cond_codes):
                key = (ing_code, cond_code)
                if key in self._contraindications:
                    severity, reason = self._contraindications[key]
                    ing = self._ingredients[ing_code]
                    cond = self._conditions[cond_code]
                    conflicts.append(
                        Conflict(
                            rule_name="AllergyConditionRule",
                            severity=severity,
                            message=(
                                f"{new_med.name} ({ing.name}) is contraindicated for "
                                f"{cond.name}: {reason}"
                            ),
                            path_nodes=[
                                patient_id,
                                f"COND:{cond_code}",
                                f"ING:{ing_code}",
                                f"MED:{med_code}",
                            ],
                        )
                    )
        return conflicts

    def find_safe_alternatives(
        self,
        patient_id: str,
        therapeutic_class: str,
        exclude_med_code: str,
    ) -> list[Medication]:
        """Return conflict-free medications in the same therapeutic class."""
        candidates = [
            med
            for med in self._medications.values()
            if med.therapeutic_class == therapeutic_class and med.code != exclude_med_code
        ]
        safe: list[Medication] = []
        for med in candidates:
            has_conflict = (
                bool(self.find_duplicate_ingredients(patient_id, med.code))
                or bool(self.find_drug_interactions(patient_id, med.code))
                or bool(self.find_condition_contraindications(patient_id, med.code))
            )
            if not has_conflict:
                safe.append(med)
        return sorted(safe, key=lambda m: m.name)

    # --- Transactions, Graph Visualization & Alerts --------------------------

    def save_prescription_transaction(
        self,
        prescription_id: str,
        request: PrescriptionRequest,
        username: str,
        status: str,
        override_reason: str,
        alert: SafetyAlert | None,
    ) -> None:
        """Save a prescription record and optional safety alert in memory."""
        med = self._medications[request.med_code]
        self._prescriptions.append(
            {
                "id": prescription_id,
                "patient_id": request.patient_id,
                "med_code": request.med_code,
                "med_name": med.name,
                "dose_mg": request.dose_mg,
                "frequency_per_day": request.frequency_per_day,
                "prescribed_on": request.prescribed_on.isoformat(),
                "status": status,
                "override_reason": override_reason,
                "issued_by": username,
            }
        )
        if alert is not None:
            owner = self._patient_owner.get(request.patient_id, username)
            self._alerts.append((owner, alert))

    def get_patient_graph(self, patient_id: str) -> dict:
        """Build a nodes-and-edges dictionary for interactive graph rendering."""
        patient = self._patients.get(patient_id)
        if patient is None:
            return {"nodes": [], "edges": []}

        nodes: dict[str, dict] = {
            patient.id: {"id": patient.id, "label": patient.name, "group": "patient"}
        }
        edges: list[dict] = []

        for cond in self.get_patient_conditions(patient_id):
            cid = f"COND:{cond.code}"
            group = "allergy" if cond.kind == "allergy" else "condition"
            nodes[cid] = {"id": cid, "label": cond.name, "group": group}
            edges.append({"from": patient.id, "to": cid, "label": "HAS_CONDITION"})

        for med_code in self._active_med_codes(patient_id):
            med = self._medications[med_code]
            mid = f"MED:{med.code}"
            nodes[mid] = {"id": mid, "label": med.name, "group": "medication"}
            edges.append({"from": patient.id, "to": mid, "label": "TAKES"})
            for ing_code in sorted(self._med_ingredients.get(med.code, set())):
                ing = self._ingredients[ing_code]
                iid = f"ING:{ing.code}"
                nodes[iid] = {"id": iid, "label": ing.name, "group": "ingredient"}
                edges.append({"from": mid, "to": iid, "label": "CONTAINS"})

        return {"nodes": list(nodes.values()), "edges": edges}

    def list_alerts(self, limit: int = 20, owner_username: str | None = None) -> list[SafetyAlert]:
        """Return the most recent safety alerts, optionally scoped to owner_username's patients."""
        items = [
            alert
            for owner, alert in reversed(self._alerts)
            if owner_username is None or owner == owner_username
        ]
        return items[: int(limit)]

    # --- Knowledge Graph Setup (Seeding) -------------------------------------

    def upsert_condition(self, condition: Condition) -> None:
        """Store or update a Condition by code."""
        self._conditions[condition.code] = condition

    def upsert_ingredient(self, ingredient: Ingredient) -> None:
        """Store or update an Ingredient by code."""
        self._ingredients[ingredient.code] = ingredient

    def upsert_medication(self, medication: Medication, ingredient_codes: list[str]) -> None:
        """Store or update a Medication and its ingredient code links."""
        self._medications[medication.code] = medication
        self._med_ingredients[medication.code] = set(ingredient_codes)

    def add_interaction(self, ing_a: str, ing_b: str, severity: str, reason: str) -> None:
        """Record a bidirectional interaction rule between two ingredients."""
        pair = tuple(sorted((ing_a, ing_b)))
        self._interactions[pair] = (severity, reason)

    def add_contraindication(
        self,
        ing_code: str,
        cond_code: str,
        severity: str,
        reason: str,
    ) -> None:
        """Record a contraindication rule from an ingredient to a condition."""
        self._contraindications[(ing_code, cond_code)] = (severity, reason)
