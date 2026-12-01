"""Core clinical prescription workflow service.

Orchestrates safety rule evaluation, policy decisions, safe alternative
lookup, transactional persistence, and alert dispatch for both Flask and CLI.
"""

import math
import re
from datetime import datetime, timezone
from uuid import uuid4

from database.base import PrescriptionRepository
from domain.alerts import AlertChannel
from domain.models import (
    AuthorizationError,
    NotFoundError,
    Patient,
    PrescriptionDecision,
    PrescriptionRequest,
    SafetyAlert,
    SafetyReport,
    User,
    ValidationError,
)
from domain.policies import get_policy
from domain.rules import (
    AllergyConditionRule,
    DosageRule,
    DrugInteractionRule,
    DuplicateIngredientRule,
    SafetyRule,
)


class PrescriptionService:
    """Coordinates prescription safety checks, persistence, and alert delivery."""

    # Statuses that mean the prescription was not simply approved.
    _ALERT_STATUSES = {"BLOCKED", "NEEDS_OVERRIDE", "OVERRIDDEN"}

    _NEXT_STEPS = {
        "APPROVED": "Prescription approved and saved. It can be dispensed.",
        "OVERRIDDEN": "Pharmacist override recorded. Monitor the patient closely.",
        "NEEDS_OVERRIDE": "Moderate risk found. A pharmacist must review and override with a reason, or choose an alternative.",
        "BLOCKED": "Severe risk found. Do not prescribe; choose one of the safe alternatives.",
    }

    def __init__(
        self,
        repo: PrescriptionRepository,
        rules: list[SafetyRule] | None = None,
        alert_channels: list[AlertChannel] | None = None,
    ) -> None:
        """Configure the service with a repository, safety rules, and alert channels."""
        self._repo = repo
        self._rules: list[SafetyRule] = (
            list(rules)
            if rules is not None
            else [
                DosageRule(),
                DuplicateIngredientRule(),
                DrugInteractionRule(),
                AllergyConditionRule(),
            ]
        )
        self._alert_channels: list[AlertChannel] = list(alert_channels or [])

    # ------------------------------------------------------------------ helpers

    def _get_accessible_patient(self, patient_id: str, user: User) -> Patient:
        """Return the patient, enforcing ownership for doctors while allowing pharmacist review."""
        patient = self._repo.get_patient(patient_id)
        if patient is None:
            raise NotFoundError(f"Patient '{patient_id}' was not found.")
        if user.role != "PHARMACIST" and not self._repo.is_patient_managed_by(patient_id, user.username):
            raise AuthorizationError(f"You do not have access to patient '{patient_id}'.")
        return patient

    def _evaluate_rules(self, request: PrescriptionRequest, medication) -> SafetyReport:
        """Run every rule and combine all findings into one SafetyReport using '+'."""
        report = SafetyReport()
        for rule in self._rules:
            report = report + rule.evaluate(request, medication, self._repo)
        return report

    def _build_alert(self, status: str, report: SafetyReport, patient: Patient, medication) -> SafetyAlert:
        """Create a SafetyAlert describing why the prescription was not simply approved."""
        details = "; ".join(c.message for c in report.conflicts) or "No details"
        channels = ", ".join(type(ch).__name__ for ch in self._alert_channels) or "system"
        return SafetyAlert(
            id=f"AL-{uuid4().hex[:8].upper()}",
            severity=report.highest_severity,
            message=f"{medication.name} for {patient.name} ({patient.id}) {status}: {details}",
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            channel=channels,
        )

    def _dispatch_alert(self, alert: SafetyAlert) -> None:
        """Send the alert to every channel. A failing channel must not undo a saved prescription."""
        for channel in self._alert_channels:
            try:
                channel.send(alert)
            except OSError:
                continue

    # ------------------------------------------------------------- public API

    def prescribe(
        self,
        request: PrescriptionRequest,
        user: User,
        policy_name: str = "strict",
        override_reason: str = "",
    ) -> PrescriptionDecision:
        """Evaluate a prescription request end-to-end and persist the outcome atomically.

        Steps:
        1. Verify the patient and medication exist.
        2. Evaluate every SafetyRule and combine results into one SafetyReport.
        3. Determine final status using the selected policy strategy.
        4. Query conflict-free alternatives when BLOCKED or NEEDS_OVERRIDE.
        5. Persist the prescription and optional alert in one transaction.
        6. Dispatch alerts to configured AlertChannel instances.
        """
        # 1. Patient and medication must exist (and the doctor must own the patient)
        patient = self._get_accessible_patient(request.patient_id, user)
        medication = self._repo.get_medication(request.med_code)
        if medication is None:
            raise NotFoundError(f"Medication '{request.med_code}' was not found.")

        # 2. Run all safety rules
        report = self._evaluate_rules(request, medication)

        # 3. Decide the status with the chosen policy (strategy pattern)
        clean_reason = (override_reason or "").strip()
        if len(clean_reason) > 500:
            raise ValidationError("Override reason must be at most 500 characters.")
        policy = get_policy(policy_name)
        status = policy(report, user, clean_reason)

        # 4. Suggest safer medications from the same therapeutic class
        alternatives = []
        if status in ("BLOCKED", "NEEDS_OVERRIDE"):
            alternatives = self._repo.find_safe_alternatives(
                patient.id, medication.therapeutic_class, medication.code
            )

        # 5. Save prescription + alert together in one transaction
        alert = self._build_alert(status, report, patient, medication) if status in self._ALERT_STATUSES else None
        prescription_id = f"RX-{uuid4().hex[:8].upper()}"
        self._repo.save_prescription_transaction(
            prescription_id,
            request,
            user.username,
            status,
            clean_reason,
            alert,
        )

        # 6. Notify only after the data is safely stored
        if alert is not None:
            self._dispatch_alert(alert)

        return PrescriptionDecision(
            prescription_id=prescription_id,
            patient_id=patient.id,
            med_code=medication.code,
            status=status,
            report=report,
            alternatives=alternatives,
            alert=alert,
            next_step=self._NEXT_STEPS.get(status, ""),
        )

    def list_patients_for_user(self, user: User) -> list[Patient]:
        """Return all patients for pharmacists, or only managed patients for doctors."""
        owner = None if user.role == "PHARMACIST" else user.username
        return self._repo.list_patients(owner)

    def get_patient_overview(self, patient_id: str, user: User) -> dict:
        """Verify ownership, then return the patient's profile, conditions, history, and graph."""
        patient = self._get_accessible_patient(patient_id, user)
        return {
            "patient": patient,
            "conditions": self._repo.get_patient_conditions(patient_id),
            "prescriptions": self._repo.get_patient_prescriptions(patient_id),
            "graph": self._repo.get_patient_graph(patient_id),
            "medications": self._repo.list_medications(),  # for the prescribe form dropdown
        }

    def register_patient(
        self,
        patient_id: str,
        name: str,
        age: int,
        weight_kg: float,
        condition_codes: list[str],
        user: User,
    ) -> Patient:
        """Validate patient details and persist a new patient owned by the given clinician."""
        patient_id = (patient_id or "").strip()
        name = (name or "").strip()
        if not patient_id:
            raise ValidationError("Patient ID is required.")
        if not name:
            raise ValidationError("Patient name is required.")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", patient_id):
            raise ValidationError("Patient ID must be 1-20 letters, numbers, '-' or '_'.")
        if len(name) > 80:
            raise ValidationError("Patient name must be at most 80 characters.")

        # Form values arrive as strings, so convert safely
        if isinstance(age, bool) or isinstance(weight_kg, bool):
            raise ValidationError("Age and weight must be numeric values.")
        try:
            age = int(age)
            weight_kg = float(weight_kg)
        except (TypeError, ValueError):
            raise ValidationError("Age must be a whole number and weight must be a number.") from None
        if math.isnan(weight_kg) or math.isinf(weight_kg):
            raise ValidationError("Weight must be a real number.")
        if not 0 <= age <= 130:
            raise ValidationError("Age must be between 0 and 130.")
        if not 0 < weight_kg <= 500:
            raise ValidationError("Weight must be between 0 and 500 kg.")

        if self._repo.get_patient(patient_id) is not None:
            raise ValidationError(f"Patient ID '{patient_id}' already exists.")

        codes = [c.strip() for c in (condition_codes or []) if c and c.strip()]
        patient = Patient(id=patient_id, name=name, age=age, weight_kg=weight_kg)
        self._repo.add_patient(patient, codes, user.username)
        return patient
