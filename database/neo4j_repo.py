"""Neo4j graph database implementation of PrescriptionRepository.

Encapsulates all Cypher queries, schema constraints, and ACID write
transactions so the rest of the application stays database-agnostic.
"""

from neo4j import GraphDatabase
from neo4j.exceptions import ConstraintError, Neo4jError, ServiceUnavailable

from database.base import PrescriptionRepository
from domain.models import (
    Condition,
    Conflict,
    DatabaseConnectionError,
    Ingredient,
    Medication,
    Patient,
    PrescriptionRequest,
    SafetyAlert,
    User,
    ValidationError,
)


class Neo4jRepository(PrescriptionRepository):
    """Concrete repository backed by a local Neo4j graph database."""

    def __init__(
        self,
        uri: str,
        user: str,
        password: str,
        database: str = "neo4j",
    ) -> None:
        """Initialize the Neo4j driver and verify connectivity."""
        self._database = database
        try:
            self._driver = GraphDatabase.driver(uri, auth=(user, password))
            self._driver.verify_connectivity()
        except (ServiceUnavailable, Neo4jError, OSError) as exc:
            raise DatabaseConnectionError(
                f"Unable to connect to Neo4j at {uri}. Check that Neo4j is running and .env credentials are valid."
            ) from exc

    def _execute_read(self, tx_func, *args, **kwargs):
        """Run a read transaction and translate Neo4j errors into DatabaseConnectionError."""
        try:
            with self._driver.session(database=self._database) as session:
                return session.execute_read(tx_func, *args, **kwargs)
        except (ServiceUnavailable, Neo4jError) as exc:
            raise DatabaseConnectionError(f"Neo4j read error: {exc}") from exc

    def _execute_write(self, tx_func, *args, **kwargs):
        """Run an ACID write transaction and translate Neo4j errors cleanly."""
        try:
            with self._driver.session(database=self._database) as session:
                return session.execute_write(tx_func, *args, **kwargs)
        except ConstraintError as exc:
            raise ValidationError(f"Database uniqueness rule violated: {exc}") from exc
        except (ServiceUnavailable, Neo4jError) as exc:
            raise DatabaseConnectionError(f"Neo4j write error: {exc}") from exc

    # --- Lifecycle -----------------------------------------------------------

    def init_schema(self) -> None:
        """Create UNIQUE constraints for all primary clinical and staff node identifiers."""
        constraints = [
            "CREATE CONSTRAINT user_username_unique IF NOT EXISTS FOR (u:User) REQUIRE u.username IS UNIQUE",
            "CREATE CONSTRAINT patient_id_unique IF NOT EXISTS FOR (p:Patient) REQUIRE p.id IS UNIQUE",
            "CREATE CONSTRAINT med_code_unique IF NOT EXISTS FOR (m:Medication) REQUIRE m.code IS UNIQUE",
            "CREATE CONSTRAINT ing_code_unique IF NOT EXISTS FOR (i:Ingredient) REQUIRE i.code IS UNIQUE",
            "CREATE CONSTRAINT cond_code_unique IF NOT EXISTS FOR (c:Condition) REQUIRE c.code IS UNIQUE",
            "CREATE CONSTRAINT rx_id_unique IF NOT EXISTS FOR (r:Prescription) REQUIRE r.id IS UNIQUE",
            "CREATE CONSTRAINT alert_id_unique IF NOT EXISTS FOR (a:SafetyAlert) REQUIRE a.id IS UNIQUE",
        ]

        def _create_all(tx):
            for stmt in constraints:
                tx.run(stmt)

        self._execute_write(_create_all)

    def close(self) -> None:
        """Close the Neo4j driver and release pooled connections."""
        if self._driver is not None:
            self._driver.close()

    # --- Users ---------------------------------------------------------------

    def get_user(self, username: str) -> User | None:
        """Fetch a :User node by username using a parameterized Cypher query."""

        def _tx(tx):
            rec = tx.run(
                """
                MATCH (u:User {username: $username})
                RETURN u.username AS username, u.full_name AS full_name,
                       u.role AS role, u.password_hash AS password_hash
                """,
                username=username,
            ).single()
            if rec is None:
                return None
            return User(
                username=rec["username"],
                full_name=rec["full_name"],
                role=rec["role"],
                password_hash=rec["password_hash"],
            )

        return self._execute_read(_tx)

    def create_user(self, user: User) -> None:
        """Create a :User node with hashed credentials in Neo4j."""

        def _tx(tx):
            tx.run(
                """
                CREATE (u:User {
                    username: $username,
                    full_name: $full_name,
                    role: $role,
                    password_hash: $password_hash
                })
                """,
                username=user.username,
                full_name=user.full_name,
                role=user.role,
                password_hash=user.password_hash,
            )

        self._execute_write(_tx)

    # --- Patients & Medications ----------------------------------------------

    def list_patients(self, owner_username: str | None = None) -> list[Patient]:
        """Query :Patient nodes for owner_username, or all patients when owner_username is None."""

        def _tx(tx):
            if owner_username is None:
                rows = tx.run(
                    """
                    MATCH (p:Patient)
                    RETURN p.id AS id, p.name AS name, p.age AS age, p.weight_kg AS weight_kg
                    ORDER BY p.id
                    """
                )
            else:
                rows = tx.run(
                    """
                    MATCH (:User {username: $owner})-[:MANAGES]->(p:Patient)
                    RETURN p.id AS id, p.name AS name, p.age AS age, p.weight_kg AS weight_kg
                    ORDER BY p.id
                    """,
                    owner=owner_username,
                )
            return [
                Patient(
                    id=r["id"],
                    name=r["name"],
                    age=int(r["age"]),
                    weight_kg=float(r["weight_kg"]),
                )
                for r in rows
            ]

        return self._execute_read(_tx)

    def is_patient_managed_by(self, patient_id: str, owner_username: str) -> bool:
        """Check whether (:User {username})-[:MANAGES]->(:Patient {id}) exists."""

        def _tx(tx):
            rec = tx.run(
                """
                RETURN EXISTS {
                    (:User {username: $owner})-[:MANAGES]->(:Patient {id: $pid})
                } AS ok
                """,
                owner=owner_username,
                pid=patient_id,
            ).single()
            return bool(rec["ok"]) if rec else False

        return self._execute_read(_tx)

    def get_patient(self, patient_id: str) -> Patient | None:
        """Fetch a single :Patient node by ID."""

        def _tx(tx):
            rec = tx.run(
                """
                MATCH (p:Patient {id: $pid})
                RETURN p.id AS id, p.name AS name, p.age AS age, p.weight_kg AS weight_kg
                """,
                pid=patient_id,
            ).single()
            if rec is None:
                return None
            return Patient(
                id=rec["id"],
                name=rec["name"],
                age=int(rec["age"]),
                weight_kg=float(rec["weight_kg"]),
            )

        return self._execute_read(_tx)

    def get_patient_conditions(self, patient_id: str) -> list[Condition]:
        """Follow (:Patient)-[:HAS_CONDITION]->(:Condition) links for a patient."""

        def _tx(tx):
            rows = tx.run(
                """
                MATCH (:Patient {id: $pid})-[:HAS_CONDITION]->(c:Condition)
                RETURN c.code AS code, c.name AS name, c.kind AS kind
                ORDER BY c.name
                """,
                pid=patient_id,
            )
            return [Condition(code=r["code"], name=r["name"], kind=r["kind"]) for r in rows]

        return self._execute_read(_tx)

    def get_patient_prescriptions(self, patient_id: str) -> list[dict]:
        """Fetch a patient's prescription history along with medication and issuer details."""

        def _tx(tx):
            rows = tx.run(
                """
                MATCH (:Patient {id: $pid})-[:HAS_PRESCRIPTION]->(rx:Prescription)
                      -[:FOR_MEDICATION]->(m:Medication)
                OPTIONAL MATCH (u:User)-[:ISSUED]->(rx)
                RETURN rx.id AS id, m.code AS med_code, m.name AS med_name,
                       rx.dose_mg AS dose_mg, rx.frequency_per_day AS frequency_per_day,
                       rx.prescribed_on AS prescribed_on, rx.status AS status,
                       rx.override_reason AS override_reason,
                       coalesce(u.username, 'system') AS issued_by
                ORDER BY rx.prescribed_on DESC, rx.id DESC
                """,
                pid=patient_id,
            )
            return [dict(r) for r in rows]

        return self._execute_read(_tx)

    def add_patient(
        self,
        patient: Patient,
        condition_codes: list[str],
        owner_username: str,
    ) -> None:
        """Merge a :Patient node, attach [:HAS_CONDITION] links, and link [:MANAGES] from owner."""

        def _tx(tx):
            tx.run(
                """
                MATCH (u:User {username: $owner})
                MERGE (p:Patient {id: $pid})
                SET p.name = $name, p.age = $age, p.weight_kg = $weight_kg
                MERGE (u)-[:MANAGES]->(p)
                """,
                owner=owner_username,
                pid=patient.id,
                name=patient.name,
                age=patient.age,
                weight_kg=patient.weight_kg,
            )
            for code in condition_codes:
                tx.run(
                    """
                    MATCH (p:Patient {id: $pid}), (c:Condition {code: $code})
                    MERGE (p)-[:HAS_CONDITION]->(c)
                    """,
                    pid=patient.id,
                    code=code,
                )

        self._execute_write(_tx)

    def list_medications(self) -> list[Medication]:
        """Query all :Medication nodes ordered alphabetically by name."""

        def _tx(tx):
            rows = tx.run(
                """
                MATCH (m:Medication)
                RETURN m.code AS code, m.name AS name, m.therapeutic_class AS therapeutic_class,
                       m.min_dose_mg AS min_dose_mg, m.max_dose_mg AS max_dose_mg,
                       m.daily_max_mg AS daily_max_mg
                ORDER BY m.name
                """
            )
            return [
                Medication(
                    code=r["code"],
                    name=r["name"],
                    therapeutic_class=r["therapeutic_class"],
                    min_dose_mg=float(r["min_dose_mg"]),
                    max_dose_mg=float(r["max_dose_mg"]),
                    daily_max_mg=float(r["daily_max_mg"]),
                )
                for r in rows
            ]

        return self._execute_read(_tx)

    def get_medication(self, med_code: str) -> Medication | None:
        """Fetch a single :Medication node by code."""

        def _tx(tx):
            rec = tx.run(
                """
                MATCH (m:Medication {code: $code})
                RETURN m.code AS code, m.name AS name, m.therapeutic_class AS therapeutic_class,
                       m.min_dose_mg AS min_dose_mg, m.max_dose_mg AS max_dose_mg,
                       m.daily_max_mg AS daily_max_mg
                """,
                code=med_code,
            ).single()
            if rec is None:
                return None
            return Medication(
                code=rec["code"],
                name=rec["name"],
                therapeutic_class=rec["therapeutic_class"],
                min_dose_mg=float(rec["min_dose_mg"]),
                max_dose_mg=float(rec["max_dose_mg"]),
                daily_max_mg=float(rec["daily_max_mg"]),
            )

        return self._execute_read(_tx)

    # --- Clinical Safety Queries ---------------------------------------------

    def find_duplicate_ingredients(self, patient_id: str, med_code: str) -> list[Conflict]:
        """Traverse active prescriptions to detect shared :Ingredient nodes with med_code."""

        def _tx(tx):
            rows = tx.run(
                """
                MATCH (p:Patient {id: $pid})-[:HAS_PRESCRIPTION]->(rx:Prescription)
                      -[:FOR_MEDICATION]->(active_med:Medication)-[:CONTAINS]->(ing:Ingredient)
                      <-[:CONTAINS]-(new_med:Medication {code: $med_code})
                WHERE rx.status IN ['APPROVED', 'OVERRIDDEN']
                RETURN DISTINCT active_med.code AS active_code, active_med.name AS active_name,
                       ing.code AS ing_code, ing.name AS ing_name, new_med.name AS new_name
                """,
                pid=patient_id,
                med_code=med_code,
            )
            return [
                Conflict(
                    rule_name="DuplicateIngredientRule",
                    severity="MODERATE",
                    message=(
                        f"Patient already takes {r['active_name']} containing active ingredient "
                        f"{r['ing_name']} (also in {r['new_name']})."
                    ),
                    path_nodes=[
                        patient_id,
                        f"MED:{r['active_code']}",
                        f"ING:{r['ing_code']}",
                        f"MED:{med_code}",
                    ],
                )
                for r in rows
            ]

        return self._execute_read(_tx)

    def find_drug_interactions(self, patient_id: str, med_code: str) -> list[Conflict]:
        """Traverse Patient -> Prescription -> Medication -> Ingredient <-> Ingredient <- Medication."""

        def _tx(tx):
            rows = tx.run(
                """
                MATCH (p:Patient {id: $pid})-[:HAS_PRESCRIPTION]->(rx:Prescription)
                      -[:FOR_MEDICATION]->(active_med:Medication)-[:CONTAINS]->(i1:Ingredient)
                      -[rel:INTERACTS_WITH]-(i2:Ingredient)<-[:CONTAINS]-(new_med:Medication {code: $med_code})
                WHERE rx.status IN ['APPROVED', 'OVERRIDDEN']
                RETURN DISTINCT active_med.code AS active_code, active_med.name AS active_name,
                       i1.code AS i1_code, i1.name AS i1_name,
                       i2.code AS i2_code, i2.name AS i2_name,
                       new_med.name AS new_name, rel.severity AS severity, rel.reason AS reason
                """,
                pid=patient_id,
                med_code=med_code,
            )
            return [
                Conflict(
                    rule_name="DrugInteractionRule",
                    severity=r["severity"],
                    message=(
                        f"{r['active_name']} ({r['i1_name']}) interacts with "
                        f"{r['new_name']} ({r['i2_name']}): {r['reason']}"
                    ),
                    path_nodes=[
                        patient_id,
                        f"MED:{r['active_code']}",
                        f"ING:{r['i1_code']}",
                        f"ING:{r['i2_code']}",
                        f"MED:{med_code}",
                    ],
                )
                for r in rows
            ]

        return self._execute_read(_tx)

    def find_condition_contraindications(self, patient_id: str, med_code: str) -> list[Conflict]:
        """Traverse Patient -> Condition <-[:CONTRAINDICATED_FOR]- Ingredient <- Medication."""

        def _tx(tx):
            rows = tx.run(
                """
                MATCH (p:Patient {id: $pid})-[:HAS_CONDITION]->(c:Condition)
                      <-[rel:CONTRAINDICATED_FOR]-(ing:Ingredient)
                      <-[:CONTAINS]-(new_med:Medication {code: $med_code})
                RETURN DISTINCT c.code AS cond_code, c.name AS cond_name,
                       ing.code AS ing_code, ing.name AS ing_name,
                       new_med.name AS new_name, rel.severity AS severity, rel.reason AS reason
                """,
                pid=patient_id,
                med_code=med_code,
            )
            return [
                Conflict(
                    rule_name="AllergyConditionRule",
                    severity=r["severity"],
                    message=(
                        f"{r['new_name']} ({r['ing_name']}) is contraindicated for "
                        f"{r['cond_name']}: {r['reason']}"
                    ),
                    path_nodes=[
                        patient_id,
                        f"COND:{r['cond_code']}",
                        f"ING:{r['ing_code']}",
                        f"MED:{med_code}",
                    ],
                )
                for r in rows
            ]

        return self._execute_read(_tx)

    def find_safe_alternatives(
        self,
        patient_id: str,
        therapeutic_class: str,
        exclude_med_code: str,
    ) -> list[Medication]:
        """Find medications in the same therapeutic class with zero conflicts for this patient."""

        def _tx(tx):
            rows = tx.run(
                """
                MATCH (p:Patient {id: $pid}), (alt:Medication {therapeutic_class: $tclass})
                WHERE alt.code <> $exclude
                  AND NOT EXISTS {
                      MATCH (p)-[:HAS_PRESCRIPTION]->(rx:Prescription)-[:FOR_MEDICATION]->(:Medication)
                            -[:CONTAINS]->(i1:Ingredient)-[:INTERACTS_WITH]-(i2:Ingredient)
                            <-[:CONTAINS]-(alt)
                      WHERE rx.status IN ['APPROVED', 'OVERRIDDEN']
                  }
                  AND NOT EXISTS {
                      MATCH (p)-[:HAS_PRESCRIPTION]->(rx:Prescription)-[:FOR_MEDICATION]->(:Medication)
                            -[:CONTAINS]->(ing:Ingredient)<-[:CONTAINS]-(alt)
                      WHERE rx.status IN ['APPROVED', 'OVERRIDDEN']
                  }
                  AND NOT EXISTS {
                      MATCH (p)-[:HAS_CONDITION]->(c:Condition)<-[:CONTRAINDICATED_FOR]-(:Ingredient)
                            <-[:CONTAINS]-(alt)
                  }
                RETURN alt.code AS code, alt.name AS name, alt.therapeutic_class AS therapeutic_class,
                       alt.min_dose_mg AS min_dose_mg, alt.max_dose_mg AS max_dose_mg,
                       alt.daily_max_mg AS daily_max_mg
                ORDER BY alt.name
                """,
                pid=patient_id,
                tclass=therapeutic_class,
                exclude=exclude_med_code,
            )
            return [
                Medication(
                    code=r["code"],
                    name=r["name"],
                    therapeutic_class=r["therapeutic_class"],
                    min_dose_mg=float(r["min_dose_mg"]),
                    max_dose_mg=float(r["max_dose_mg"]),
                    daily_max_mg=float(r["daily_max_mg"]),
                )
                for r in rows
            ]

        return self._execute_read(_tx)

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
        """Persist :Prescription, relationships, and optional :SafetyAlert in one ACID transaction."""

        def _tx(tx):
            tx.run(
                """
                MATCH (p:Patient {id: $pid}), (m:Medication {code: $med_code}), (u:User {username: $username})
                CREATE (rx:Prescription {
                    id: $rx_id,
                    dose_mg: $dose_mg,
                    frequency_per_day: $freq,
                    prescribed_on: $prescribed_on,
                    status: $status,
                    override_reason: $override_reason
                })
                CREATE (u)-[:ISSUED]->(rx)
                CREATE (p)-[:HAS_PRESCRIPTION]->(rx)
                CREATE (rx)-[:FOR_MEDICATION]->(m)
                """,
                pid=request.patient_id,
                med_code=request.med_code,
                username=username,
                rx_id=prescription_id,
                dose_mg=request.dose_mg,
                freq=request.frequency_per_day,
                prescribed_on=request.prescribed_on.isoformat(),
                status=status,
                override_reason=override_reason,
            )
            if alert is not None:
                tx.run(
                    """
                    MATCH (rx:Prescription {id: $rx_id})
                    CREATE (a:SafetyAlert {
                        id: $alert_id,
                        severity: $severity,
                        message: $message,
                        created_at: $created_at,
                        channel: $channel
                    })
                    CREATE (rx)-[:TRIGGERED_ALERT]->(a)
                    """,
                    rx_id=prescription_id,
                    alert_id=alert.id,
                    severity=alert.severity,
                    message=alert.message,
                    created_at=alert.created_at,
                    channel=alert.channel,
                )

        self._execute_write(_tx)

    def get_patient_graph(self, patient_id: str) -> dict:
        """Return nodes and edges around a patient for interactive browser visualization."""

        def _tx(tx):
            nodes: dict[str, dict] = {}
            edges: list[dict] = []
            seen_edges: set[tuple[str, str, str]] = set()

            def _add_node(nid: str, label: str, group: str):
                if nid not in nodes:
                    nodes[nid] = {"id": nid, "label": label, "group": group}

            def _add_edge(src: str, dst: str, label: str):
                key = (src, dst, label)
                if key not in seen_edges:
                    seen_edges.add(key)
                    edges.append({"from": src, "to": dst, "label": label})

            pt = tx.run(
                "MATCH (p:Patient {id: $pid}) RETURN p.id AS id, p.name AS name",
                pid=patient_id,
            ).single()
            if pt is None:
                return {"nodes": [], "edges": []}
            _add_node(pt["id"], pt["name"], "patient")

            for r in tx.run(
                """
                MATCH (p:Patient {id: $pid})-[:HAS_CONDITION]->(c:Condition)
                RETURN c.code AS code, c.name AS name, c.kind AS kind
                """,
                pid=patient_id,
            ):
                cid = f"COND:{r['code']}"
                group = "allergy" if r["kind"] == "allergy" else "condition"
                _add_node(cid, r["name"], group)
                _add_edge(patient_id, cid, "HAS_CONDITION")

            for r in tx.run(
                """
                MATCH (p:Patient {id: $pid})-[:HAS_PRESCRIPTION]->(rx:Prescription)
                      -[:FOR_MEDICATION]->(m:Medication)-[:CONTAINS]->(i:Ingredient)
                WHERE rx.status IN ['APPROVED', 'OVERRIDDEN']
                RETURN m.code AS med_code, m.name AS med_name, i.code AS ing_code, i.name AS ing_name
                """,
                pid=patient_id,
            ):
                mid = f"MED:{r['med_code']}"
                iid = f"ING:{r['ing_code']}"
                _add_node(mid, r["med_name"], "medication")
                _add_node(iid, r["ing_name"], "ingredient")
                _add_edge(patient_id, mid, "TAKES")
                _add_edge(mid, iid, "CONTAINS")

            return {"nodes": list(nodes.values()), "edges": edges}

        return self._execute_read(_tx)

    def list_alerts(self, limit: int = 20, owner_username: str | None = None) -> list[SafetyAlert]:
        """Query the latest :SafetyAlert nodes, optionally scoped to owner_username's patients."""

        def _tx(tx):
            if owner_username is not None:
                rows = tx.run(
                    """
                    MATCH (:User {username: $owner})-[:MANAGES]->(:Patient)
                          -[:HAS_PRESCRIPTION]->(:Prescription)-[:TRIGGERED_ALERT]->(a:SafetyAlert)
                    RETURN a.id AS id, a.severity AS severity, a.message AS message,
                           a.created_at AS created_at, a.channel AS channel
                    ORDER BY a.created_at DESC
                    LIMIT $limit
                    """,
                    owner=owner_username,
                    limit=int(limit),
                )
            else:
                rows = tx.run(
                    """
                    MATCH (a:SafetyAlert)
                    RETURN a.id AS id, a.severity AS severity, a.message AS message,
                           a.created_at AS created_at, a.channel AS channel
                    ORDER BY a.created_at DESC
                    LIMIT $limit
                    """,
                    limit=int(limit),
                )
            return [
                SafetyAlert(
                    id=r["id"],
                    severity=r["severity"],
                    message=r["message"],
                    created_at=r["created_at"],
                    channel=r["channel"],
                )
                for r in rows
            ]

        return self._execute_read(_tx)

    # --- Knowledge Graph Setup (Seeding) -------------------------------------

    def upsert_condition(self, condition: Condition) -> None:
        """MERGE a :Condition node by code."""

        def _tx(tx):
            tx.run(
                """
                MERGE (c:Condition {code: $code})
                SET c.name = $name, c.kind = $kind
                """,
                code=condition.code,
                name=condition.name,
                kind=condition.kind,
            )

        self._execute_write(_tx)

    def upsert_ingredient(self, ingredient: Ingredient) -> None:
        """MERGE an :Ingredient node by code."""

        def _tx(tx):
            tx.run(
                """
                MERGE (i:Ingredient {code: $code})
                SET i.name = $name
                """,
                code=ingredient.code,
                name=ingredient.name,
            )

        self._execute_write(_tx)

    def upsert_medication(self, medication: Medication, ingredient_codes: list[str]) -> None:
        """MERGE a :Medication node and its [:CONTAINS] links to :Ingredient nodes."""

        def _tx(tx):
            tx.run(
                """
                MERGE (m:Medication {code: $code})
                SET m.name = $name,
                    m.therapeutic_class = $tclass,
                    m.min_dose_mg = $min_dose,
                    m.max_dose_mg = $max_dose,
                    m.daily_max_mg = $daily_max
                """,
                code=medication.code,
                name=medication.name,
                tclass=medication.therapeutic_class,
                min_dose=medication.min_dose_mg,
                max_dose=medication.max_dose_mg,
                daily_max=medication.daily_max_mg,
            )
            for ing_code in ingredient_codes:
                tx.run(
                    """
                    MATCH (m:Medication {code: $mcode}), (i:Ingredient {code: $icode})
                    MERGE (m)-[:CONTAINS]->(i)
                    """,
                    mcode=medication.code,
                    icode=ing_code,
                )

        self._execute_write(_tx)

    def add_interaction(self, ing_a: str, ing_b: str, severity: str, reason: str) -> None:
        """MERGE an [:INTERACTS_WITH] relationship between two :Ingredient nodes."""

        def _tx(tx):
            tx.run(
                """
                MATCH (a:Ingredient {code: $a}), (b:Ingredient {code: $b})
                MERGE (a)-[r:INTERACTS_WITH]-(b)
                SET r.severity = $severity, r.reason = $reason
                """,
                a=ing_a,
                b=ing_b,
                severity=severity,
                reason=reason,
            )

        self._execute_write(_tx)

    def add_contraindication(
        self,
        ing_code: str,
        cond_code: str,
        severity: str,
        reason: str,
    ) -> None:
        """MERGE a [:CONTRAINDICATED_FOR] relationship from :Ingredient to :Condition."""

        def _tx(tx):
            tx.run(
                """
                MATCH (i:Ingredient {code: $icode}), (c:Condition {code: $ccode})
                MERGE (i)-[r:CONTRAINDICATED_FOR]->(c)
                SET r.severity = $severity, r.reason = $reason
                """,
                icode=ing_code,
                ccode=cond_code,
                severity=severity,
                reason=reason,
            )

        self._execute_write(_tx)
