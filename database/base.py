"""Abstract repository contract for MedGaurd persistence.

Defines PrescriptionRepository so domain rules and services can operate
identically against Neo4j in production or an in-memory store in tests.
"""

from abc import ABC, abstractmethod

from domain.models import (
    Condition,
    Conflict,
    Ingredient,
    Medication,
    Patient,
    PrescriptionRequest,
    SafetyAlert,
    User,
)


class PrescriptionRepository(ABC):
    """Abstract base class defining all storage operations required by MedGaurd."""

    # --- Lifecycle -----------------------------------------------------------

    @abstractmethod
    def init_schema(self) -> None:
        """Create required database constraints and indexes."""
        pass

    @abstractmethod
    def close(self) -> None:
        """Release underlying database connections cleanly."""
        pass

    # --- Users ---------------------------------------------------------------

    @abstractmethod
    def get_user(self, username: str) -> User | None:
        """Fetch a clinician account by unique username, or None if not found."""
        pass

    @abstractmethod
    def create_user(self, user: User) -> None:
        """Persist a new clinician account with a unique username."""
        pass

    # --- Patients & Medications ----------------------------------------------

    @abstractmethod
    def list_patients(self, owner_username: str | None = None) -> list[Patient]:
        """Return patients managed by owner_username, or all patients when None."""
        pass

    @abstractmethod
    def is_patient_managed_by(self, patient_id: str, owner_username: str) -> bool:
        """Return True if the given user owns/manages the specified patient."""
        pass

    @abstractmethod
    def get_patient(self, patient_id: str) -> Patient | None:
        """Fetch a single patient by ID, or None if not found."""
        pass

    @abstractmethod
    def get_patient_conditions(self, patient_id: str) -> list[Condition]:
        """Return all allergies and chronic diseases linked to a patient."""
        pass

    @abstractmethod
    def get_patient_prescriptions(self, patient_id: str) -> list[dict]:
        """Return prescription history records for a patient, newest first."""
        pass

    @abstractmethod
    def add_patient(
        self,
        patient: Patient,
        condition_codes: list[str],
        owner_username: str,
    ) -> None:
        """Create or update a patient node, link their conditions, and assign ownership."""
        pass

    @abstractmethod
    def list_medications(self) -> list[Medication]:
        """Return all available medications ordered by name."""
        pass

    @abstractmethod
    def get_medication(self, med_code: str) -> Medication | None:
        """Fetch a single medication by code, or None if not found."""
        pass

    # --- Clinical Safety Queries ---------------------------------------------

    @abstractmethod
    def find_duplicate_ingredients(self, patient_id: str, med_code: str) -> list[Conflict]:
        """Find active prescriptions for this patient sharing an ingredient with med_code."""
        pass

    @abstractmethod
    def find_drug_interactions(self, patient_id: str, med_code: str) -> list[Conflict]:
        """Find multi-hop ingredient interactions between active meds and med_code."""
        pass

    @abstractmethod
    def find_condition_contraindications(self, patient_id: str, med_code: str) -> list[Conflict]:
        """Find contraindications between med_code's ingredients and the patient's conditions."""
        pass

    @abstractmethod
    def find_safe_alternatives(
        self,
        patient_id: str,
        therapeutic_class: str,
        exclude_med_code: str,
    ) -> list[Medication]:
        """Find conflict-free medications in the same therapeutic class for this patient."""
        pass

    # --- Transactions, Graph Visualization & Alerts --------------------------

    @abstractmethod
    def save_prescription_transaction(
        self,
        prescription_id: str,
        request: PrescriptionRequest,
        username: str,
        status: str,
        override_reason: str,
        alert: SafetyAlert | None,
    ) -> None:
        """Atomically save a prescription record, clinician link, and optional alert."""
        pass

    @abstractmethod
    def get_patient_graph(self, patient_id: str) -> dict:
        """Return nodes and edges describing a patient's clinical graph for UI rendering."""
        pass

    @abstractmethod
    def list_alerts(self, limit: int = 20, owner_username: str | None = None) -> list[SafetyAlert]:
        """Return the most recent safety alerts, optionally scoped to one clinician's patients."""
        pass

    # --- Knowledge Graph Setup (Seeding) -------------------------------------

    @abstractmethod
    def upsert_condition(self, condition: Condition) -> None:
        """Insert or update a condition/allergy node."""
        pass

    @abstractmethod
    def upsert_ingredient(self, ingredient: Ingredient) -> None:
        """Insert or update an active ingredient node."""
        pass

    @abstractmethod
    def upsert_medication(self, medication: Medication, ingredient_codes: list[str]) -> None:
        """Insert or update a medication node and link its active ingredients."""
        pass

    @abstractmethod
    def add_interaction(self, ing_a: str, ing_b: str, severity: str, reason: str) -> None:
        """Create or update an interaction relationship between two ingredients."""
        pass

    @abstractmethod
    def add_contraindication(
        self,
        ing_code: str,
        cond_code: str,
        severity: str,
        reason: str,
    ) -> None:
        """Create or update a contraindication link from an ingredient to a condition."""
        pass
