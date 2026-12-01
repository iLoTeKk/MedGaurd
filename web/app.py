"""Flask application factory and web route definitions for MedGaurd.

Handles HTTP requests, clinician login sessions, HTML template rendering,
and the JSON graph endpoint while delegating all business logic to services.
"""

import re
from io import StringIO

from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from database.base import PrescriptionRepository
from domain.alerts import ConsoleAlert, write_safety_receipt
from domain.models import (
    AuthorizationError,
    DatabaseConnectionError,
    MedGaurdError,
    NotFoundError,
    PrescriptionRequest,
    ValidationError,
)
from services.auth_service import AuthService
from services.prescription_service import PrescriptionService


def create_app(repo: PrescriptionRepository, secret_key: str) -> Flask:
    """Create and configure the Flask web application bound to a repository."""
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.secret_key = secret_key
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    @app.after_request
    def _set_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    auth_service = AuthService(repo)
    rx_service = PrescriptionService(repo, alert_channels=[ConsoleAlert()])

    def _current_user():
        """Return the currently logged-in User from the Flask session, or None."""
        username = session.get("username")
        if not username:
            return None
        user = repo.get_user(username)
        if user is None:
            session.clear()
        return user

    @app.get("/login")
    def login_page():
        """Render the clinician login page."""
        if _current_user() is not None:
            return redirect(url_for("dashboard"))
        return render_template("login.html")

    @app.post("/login")
    def login_submit():
        """Authenticate username and password via AuthService and start a session."""
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        try:
            user = auth_service.authenticate(username, password)
        except AuthorizationError as err:
            flash(str(err), "error")
            return render_template("login.html", username=username), 401
        session.clear()
        session["username"] = user.username
        flash(f"Welcome, {user.full_name} ({user.role}).", "success")
        return redirect(url_for("dashboard"))

    USERNAME_PATTERN = re.compile(r"[a-z0-9_.-]{3,30}")

    @app.get("/register")
    def register_page():
        """Render the clinician sign-up form (same page as login, in register mode)."""
        if _current_user() is not None:
            return redirect(url_for("dashboard"))
        return render_template("login.html", mode="register", form={})

    @app.post("/register")
    def register_submit():
        """Create a Doctor or Pharmacist account via AuthService, then sign the new user in."""
        form = {
            "username": request.form.get("username", "").strip().lower(),
            "full_name": request.form.get("full_name", "").strip(),
            "role": request.form.get("role", "").strip().upper(),
        }
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        try:
            if not USERNAME_PATTERN.fullmatch(form["username"]):
                raise ValidationError(
                    "Username must be 3-30 characters: lowercase letters, numbers, '.', '_' or '-'."
                )
            if len(form["full_name"]) > 80:
                raise ValidationError("Full name must be at most 80 characters.")
            if len(password) > 128:
                raise ValidationError("Password must be at most 128 characters.")
            if password != confirm:
                raise ValidationError("Passwords do not match.")
            user = auth_service.register_user(
                username=form["username"],
                full_name=form["full_name"],
                role=form["role"],
                password=password,
            )
        except ValidationError as err:
            flash(str(err), "error")
            return render_template("login.html", mode="register", form=form), 400

        session.clear()
        session["username"] = user.username
        flash(f"Account created. Welcome, {user.full_name} ({user.role}).", "success")
        return redirect(url_for("dashboard"))

    @app.post("/logout")
    def logout():
        """Clear the active clinician session and redirect to the login page."""
        session.clear()
        flash("You have been signed out.", "info")
        return redirect(url_for("login_page"))

    @app.get("/")
    def dashboard():
        """Render the main dashboard showing managed patients and recent safety alerts."""
        user = _current_user()
        if user is None:
            return redirect(url_for("login_page"))

        patients = rx_service.list_patients_for_user(user)
        patient_rows = [
            {"patient": p, "conditions": repo.get_patient_conditions(p.id)}
            for p in patients
        ]
        alert_owner = None if user.role == "PHARMACIST" else user.username
        alerts = repo.list_alerts(limit=10, owner_username=alert_owner)
        return render_template(
            "dashboard.html",
            user=user,
            patient_rows=patient_rows,
            alerts=alerts,
        )

    @app.get("/medications")
    def medications_page():
        """Render the pharmacy shelf listing all medications and safe dose limits."""
        user = _current_user()
        if user is None:
            return redirect(url_for("login_page"))
        return render_template(
            "medications.html",
            user=user,
            medications=repo.list_medications(),
        )

    @app.get("/patients")
    def patients_page():
        """Render the dedicated directory of patients managed by the logged-in clinician."""
        user = _current_user()
        if user is None:
            return redirect(url_for("login_page"))
        patients = rx_service.list_patients_for_user(user)
        patient_rows = [
            {"patient": p, "conditions": repo.get_patient_conditions(p.id)}
            for p in patients
        ]
        return render_template(
            "patients.html",
            user=user,
            patient_rows=patient_rows,
        )

    @app.get("/alerts")
    def alerts_page():
        """Render the dedicated clinical safety alerts audit page."""
        user = _current_user()
        if user is None:
            return redirect(url_for("login_page"))
        alert_owner = None if user.role == "PHARMACIST" else user.username
        alerts = repo.list_alerts(limit=50, owner_username=alert_owner)
        return render_template(
            "alerts.html",
            user=user,
            alerts=alerts,
        )

    @app.post("/patients")
    def add_patient():
        """Create a new patient record from form input via PrescriptionService."""
        user = _current_user()
        if user is None:
            return redirect(url_for("login_page"))

        patient_id = request.form.get("patient_id", "")
        name = request.form.get("name", "")
        age = request.form.get("age", "")
        weight_kg = request.form.get("weight_kg", "")
        condition_codes = request.form.getlist("condition_codes")

        patient = rx_service.register_patient(
            patient_id=patient_id,
            name=name,
            age=age,
            weight_kg=weight_kg,
            condition_codes=condition_codes,
            user=user,
        )
        flash(f"Patient {patient.name} ({patient.id}) registered.", "success")
        return redirect(url_for("patient_detail", patient_id=patient.id))

    @app.get("/patients/<patient_id>")
    def patient_detail(patient_id: str):
        """Render a patient's clinical chart, prescription form, and interactive graph."""
        user = _current_user()
        if user is None:
            return redirect(url_for("login_page"))

        overview = rx_service.get_patient_overview(patient_id, user)
        return render_template(
            "patient.html",
            user=user,
            patient=overview["patient"],
            conditions=overview["conditions"],
            prescriptions=overview["prescriptions"],
            medications=overview["medications"],
            decision=None,
            highlighted_nodes=[],
        )

    @app.post("/patients/<patient_id>/prescribe")
    def prescribe_submit(patient_id: str):
        """Evaluate a prescription form submission and render the safety decision and alternatives."""
        user = _current_user()
        if user is None:
            return redirect(url_for("login_page"))

        med_code = request.form.get("med_code", "")
        dose_mg = request.form.get("dose_mg", "")
        frequency_per_day = request.form.get("frequency_per_day", "1")
        prescribed_on = request.form.get("prescribed_on", "") or None
        policy_name = request.form.get("policy", "strict")
        override_reason = request.form.get("override_reason", "")

        req = PrescriptionRequest(
            patient_id=patient_id,
            med_code=med_code,
            dose_mg=dose_mg,
            frequency_per_day=frequency_per_day,
            prescribed_on=prescribed_on,
        )
        decision = rx_service.prescribe(
            request=req,
            user=user,
            policy_name=policy_name,
            override_reason=override_reason,
        )

        highlighted: list[str] = []
        for conflict in decision.report.conflicts:
            for node_id in conflict.path_nodes:
                if node_id not in highlighted:
                    highlighted.append(node_id)

        receipt_stream = StringIO()
        write_safety_receipt(receipt_stream, decision)

        overview = rx_service.get_patient_overview(patient_id, user)
        return render_template(
            "patient.html",
            user=user,
            patient=overview["patient"],
            conditions=overview["conditions"],
            prescriptions=overview["prescriptions"],
            medications=overview["medications"],
            decision=decision,
            highlighted_nodes=highlighted,
            receipt=receipt_stream.getvalue(),
            form={
                "med_code": med_code,
                "dose_mg": dose_mg,
                "frequency_per_day": frequency_per_day,
                "prescribed_on": prescribed_on or "",
                "policy": policy_name,
                "override_reason": override_reason,
            },
        )

    @app.get("/api/patients/<patient_id>/graph")
    def patient_graph_api(patient_id: str):
        """Return JSON nodes and edges for interactive vis-network graph rendering."""
        user = _current_user()
        if user is None:
            return jsonify({"error": "Authentication required."}), 401

        overview = rx_service.get_patient_overview(patient_id, user)
        return jsonify(overview["graph"])

    @app.errorhandler(MedGaurdError)
    def handle_domain_error(err: MedGaurdError):
        """Catch domain exceptions cleanly and return JSON for APIs or flash a message for HTML."""
        status_code = 400
        if isinstance(err, AuthorizationError):
            status_code = 403
        elif isinstance(err, NotFoundError):
            status_code = 404
        elif isinstance(err, DatabaseConnectionError):
            status_code = 503

        if request.path.startswith("/api/"):
            return jsonify({"error": str(err)}), status_code

        flash(str(err), "error")
        referrer = request.referrer
        if referrer and referrer.startswith(request.host_url):
            return redirect(referrer)
        return redirect(url_for("dashboard" if _current_user() else "login_page"))

    @app.errorhandler(404)
    def handle_not_found(_err):
        """Render a friendly 404 page for HTML routes or JSON for API routes."""
        if request.path.startswith("/api/"):
            return jsonify({"error": "Endpoint not found."}), 404
        return render_template("error.html", code=404, user=_current_user()), 404

    @app.errorhandler(405)
    def handle_method_not_allowed(_err):
        """Render a friendly 405 error when an unsupported HTTP method is used."""
        if request.path.startswith("/api/"):
            return jsonify({"error": "Method not allowed."}), 405
        return (
            render_template(
                "error.html",
                code=405,
                title="Method not allowed",
                message="That action must be submitted through its form button.",
                user=_current_user(),
            ),
            405,
        )

    @app.errorhandler(500)
    def handle_server_error(_err):
        """Render a friendly 500 error page without exposing stack traces."""
        if request.path.startswith("/api/"):
            return jsonify({"error": "Internal server error."}), 500
        return render_template("error.html", code=500, user=_current_user()), 500

    return app
