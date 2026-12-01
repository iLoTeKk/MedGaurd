"""Tests for the MedGaurd app."""

import sys
from io import StringIO
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cli import main as cli_main
from database.memory_repo import InMemoryRepository
from database.seed import seed_database
from domain.alerts import write_safety_receipt
from domain.models import (
    AuthorizationError,
    Conflict,
    PrescriptionDecision,
    PrescriptionRequest,
    SafetyReport,
    ValidationError,
)
from domain.rules import DosageRule
from services.auth_service import AuthService
from services.prescription_service import PrescriptionService
from web.app import create_app


def make_repo():
    """Make a small sample database for the tests."""
    repo = InMemoryRepository()
    seed_database(repo)
    return repo


def test_prescription_rejects_negative_dose():
    with pytest.raises(ValidationError):
        PrescriptionRequest("P1", "IBUPROFEN", -1, 1)


def test_prescription_rejects_bad_date():
    with pytest.raises(ValidationError):
        PrescriptionRequest("P1", "IBUPROFEN", 200, 1, "2026-02-30")


def test_dosage_rule_catches_a_dose_that_is_too_high():
    repo = make_repo()
    request = PrescriptionRequest("P1", "IBUPROFEN", 900, 1)
    medication = repo.get_medication("IBUPROFEN")

    report = DosageRule().evaluate(request, medication, repo)

    assert report.highest_severity == "SEVERE"


def test_ibuprofen_is_blocked_for_patient_taking_warfarin():
    repo = make_repo()
    doctor = AuthService(repo).require_user("dr_sara")

    result = PrescriptionService(repo).prescribe(
        PrescriptionRequest("P1", "IBUPROFEN", 400, 2),
        doctor,
    )

    assert result.status == "BLOCKED"
    assert "PARACETAMOL" in [med.code for med in result.alternatives]


def test_amoxicillin_is_blocked_for_patient_with_penicillin_allergy():
    repo = make_repo()
    doctor = AuthService(repo).require_user("dr_sara")

    result = PrescriptionService(repo).prescribe(
        PrescriptionRequest("P1", "AMOXICILLIN", 500, 2),
        doctor,
    )

    assert result.status == "BLOCKED"


def test_doctor_cannot_override_a_warning():
    repo = make_repo()
    doctor = AuthService(repo).require_user("dr_sara")

    with pytest.raises(AuthorizationError):
        PrescriptionService(repo).prescribe(
            PrescriptionRequest("P1", "OMEPRAZOLE", 20, 1),
            doctor,
            policy_name="override",
            override_reason="I checked this.",
        )


def test_pharmacist_can_override_a_warning_with_a_reason():
    repo = make_repo()
    pharmacist = AuthService(repo).require_user("pharm_ali")

    result = PrescriptionService(repo).prescribe(
        PrescriptionRequest("P3", "IBUPROFEN", 400, 1),
        pharmacist,
        policy_name="override",
        override_reason="I checked the interaction.",
    )

    assert result.status == "OVERRIDDEN"


def test_adding_safety_reports_keeps_both_warnings():
    first = SafetyReport([Conflict("Rule1", "LOW", "First warning")])
    second = SafetyReport([Conflict("Rule2", "SEVERE", "Second warning")])

    result = first + second

    assert len(result.conflicts) == 2
    assert result.highest_severity == "SEVERE"


def test_receipt_can_be_written_to_string_io():
    decision = PrescriptionDecision(
        prescription_id="RX-TEST",
        patient_id="P1",
        med_code="IBUPROFEN",
        status="BLOCKED",
        report=SafetyReport(
            [Conflict("DrugInteractionRule", "SEVERE", "Bleeding risk")]
        ),
    )
    receipt = StringIO()

    write_safety_receipt(receipt, decision)

    assert "RX-TEST" in receipt.getvalue()
    assert "Bleeding risk" in receipt.getvalue()


def test_login_and_patient_graph_work():
    repo = make_repo()
    app = create_app(repo, "test-secret")
    app.config["TESTING"] = True
    client = app.test_client()

    client.post(
        "/login",
        data={"username": "dr_sara", "password": "doctor123"},
    )
    response = client.get("/api/patients/P1/graph")

    assert response.status_code == 200
    assert "P1" in str(response.get_json())


def test_cli_shows_a_message_for_bad_dose(capsys, monkeypatch):
    repo = make_repo()
    monkeypatch.setattr("cli.build_repository", lambda use_memory, config: repo)

    result = cli_main(
        [
            "--memory",
            "prescribe",
            "--user", "dr_sara",
            "--patient", "P1",
            "--med", "IBUPROFEN",
            "--dose", "0",
        ]
    )
    output = capsys.readouterr()
    message = output.out + output.err
    assert result != 0
    assert "Dose must be between 0 and 1,000,000 mg." in message
    assert "Traceback" not in message


def test_prescription_rejects_nan_and_inf_dose():
    with pytest.raises(ValidationError):
        PrescriptionRequest("P1", "IBUPROFEN", float("nan"), 1)
    with pytest.raises(ValidationError):
        PrescriptionRequest("P1", "IBUPROFEN", float("inf"), 1)
    with pytest.raises(ValidationError):
        PrescriptionRequest("P1", "IBUPROFEN", True, 1)


def test_security_malicious_inputs_and_cross_user_access(capsys, monkeypatch):
    repo = make_repo()
    app = create_app(repo, "test-secret")
    app.config["TESTING"] = True
    client = app.test_client()

    # Login as dr_sara (owns P1, P2 — must NOT access pharm_ali's P3 or see P3's alerts)
    pharm = AuthService(repo).require_user("pharm_ali")
    PrescriptionService(repo).prescribe(
        PrescriptionRequest("P3", "IBUPROFEN", 400, 1),
        pharm,
        policy_name="strict",
    )
    client.post("/login", data={"username": "dr_sara", "password": "doctor123"})
    forbidden = client.get("/api/patients/P3/graph")
    assert forbidden.status_code == 403
    sara_alerts = client.get("/alerts")
    assert sara_alerts.status_code == 200
    assert b"Zeynep Demir" not in sara_alerts.data

    # Cypher-injection-like patient ID rejected cleanly
    bad_pt = client.post(
        "/patients",
        data={
            "patient_id": "P9'}) MATCH (n) DETACH DELETE n //",
            "name": "<script>alert(1)</script>",
            "age": "30",
            "weight_kg": "70",
        },
        follow_redirects=True,
    )
    assert bad_pt.status_code == 200
    assert b"<script>alert(1)</script>" not in bad_pt.data

    # CLI blocks receipt path traversal cleanly without traceback
    monkeypatch.setattr("cli.build_repository", lambda use_memory, config: repo)
    exit_code = cli_main(
        [
            "--memory",
            "prescribe",
            "--user", "dr_sara",
            "--patient", "P1",
            "--med", "PARACETAMOL",
            "--dose", "500",
            "--receipt", "../../escape.txt",
        ]
    )
    out = capsys.readouterr()
    assert exit_code != 0
    assert "Traceback" not in (out.out + out.err)


def test_register_medications_and_404_routes():
    repo = make_repo()
    app = create_app(repo, "test-secret")
    app.config["TESTING"] = True
    client = app.test_client()

    res = client.post(
        "/register",
        data={
            "full_name": "Dr. New Clinician",
            "username": "dr_new",
            "role": "DOCTOR",
            "password": "password123",
            "confirm_password": "password123",
        },
        follow_redirects=True,
    )
    assert res.status_code == 200
    assert repo.get_user("dr_new") is not None

    meds_res = client.get("/medications")
    assert meds_res.status_code == 200
    assert b"Ibuprofen" in meds_res.data

    patients_res = client.get("/patients")
    assert patients_res.status_code == 200
    assert b"Patients" in patients_res.data

    alerts_res = client.get("/alerts")
    assert alerts_res.status_code == 200
    assert b"Safety alerts" in alerts_res.data

    not_found = client.get("/this-page-does-not-exist")
    assert not_found.status_code == 404
    assert b"404" in not_found.data


def test_pharmacist_can_review_and_override_doctors_patient():
    repo = make_repo()
    app = create_app(repo, "test-secret")
    app.config["TESTING"] = True
    client = app.test_client()

    # Doctor prescribes OMEPRAZOLE for P1 (Warfarin) -> NEEDS_OVERRIDE
    client.post("/login", data={"username": "dr_sara", "password": "doctor123"})
    doc_res = client.post(
        "/patients/P1/prescribe",
        data={
            "med_code": "OMEPRAZOLE",
            "dose_mg": "20",
            "frequency_per_day": "1",
            "policy": "strict",
        },
    )
    assert doc_res.status_code == 200
    assert b"Needs pharmacist review" in doc_res.data

    # Pharmacist logs in, sees P1 in alerts and patient chart, and overrides with reason
    client.post("/logout")
    client.post("/login", data={"username": "pharm_ali", "password": "pharma123"})

    alerts_res = client.get("/alerts")
    assert alerts_res.status_code == 200
    assert b"Ali Kaya" in alerts_res.data

    chart_res = client.get("/patients/P1")
    assert chart_res.status_code == 200
    assert b"Ali Kaya" in chart_res.data

    override_res = client.post(
        "/patients/P1/prescribe",
        data={
            "med_code": "OMEPRAZOLE",
            "dose_mg": "20",
            "frequency_per_day": "1",
            "policy": "override",
            "override_reason": "Gastroprotection required; INR monitored weekly.",
        },
    )
    assert override_res.status_code == 200
    assert b"Approved by pharmacist" in override_res.data
