import json
import os
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / os.getenv("TELEMETRY_DB_PATH", "vehicle_telemetry_dw.db")

PARTS_CATALOG = {
    "spark plugs": {"part_cost_usd": 85, "labor_hours": 1.2, "in_stock": True},
    "ignition coil": {"part_cost_usd": 65, "labor_hours": 0.6, "in_stock": True},
    "maf sensor": {"part_cost_usd": 145, "labor_hours": 0.5, "in_stock": True},
    "intake boot": {"part_cost_usd": 95, "labor_hours": 1.0, "in_stock": False},
    "throttle body": {"part_cost_usd": 210, "labor_hours": 1.5, "in_stock": True},
    "thermostat": {"part_cost_usd": 110, "labor_hours": 2.0, "in_stock": True},
    "water pump": {"part_cost_usd": 240, "labor_hours": 3.5, "in_stock": True},
    "o2 sensor": {"part_cost_usd": 120, "labor_hours": 0.8, "in_stock": True},
}

LABOR_RATE_PER_HOUR = 135.0


def _get_connection() -> sqlite3.Connection:
    if not DB_PATH.exists():
        raise FileNotFoundError(f"Telemetry warehouse not found at {DB_PATH}")
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def query_dtc_telemetry(code: str) -> dict:
    normalized = code.strip().upper()
    with _get_connection() as conn:
        dtc_row = conn.execute(
            """
            SELECT dtc_code, system_category, description
            FROM dim_dtc
            WHERE UPPER(dtc_code) = ?
            """,
            (normalized,),
        ).fetchone()

        stats_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_records,
                SUM(CASE WHEN anomaly_flag = 1 THEN 1 ELSE 0 END) AS anomaly_records,
                ROUND(AVG(engine_rpm), 1) AS avg_rpm,
                ROUND(AVG(coolant_temp), 1) AS avg_coolant_temp,
                ROUND(MAX(coolant_temp), 1) AS max_coolant_temp,
                ROUND(AVG(engine_load), 1) AS avg_engine_load,
                ROUND(AVG(throttle_pos), 1) AS avg_throttle_pos,
                ROUND(AVG(vehicle_speed), 1) AS avg_vehicle_speed
            FROM fact_telemetry
            WHERE UPPER(dtc_code) = ?
            """,
            (normalized,),
        ).fetchone()

        if not dtc_row and (not stats_row or stats_row["total_records"] == 0):
            return {
                "code": normalized,
                "found_in_warehouse": False,
                "note": "Code not present in vehicle_telemetry_dw.db. Provide general ASE guidance.",
            }

        return {
            "code": normalized,
            "found_in_warehouse": True,
            "system_category": dtc_row["system_category"] if dtc_row else "Unknown",
            "description": dtc_row["description"] if dtc_row else "No description in dim_dtc",
            "sensor_units": "standardized z-score (mean=0, std=1)",
            "sensor_note": "Negative values represent readings below the fleet baseline, not raw physical units.",
            "telemetry_summary": dict(stats_row),
        }


def get_vehicle_fault_history(vehicle_id: str) -> dict:
    vid = vehicle_id.strip()
    with _get_connection() as conn:
        vehicle_row = conn.execute(
            """
            SELECT vehicle_id, powertrain_type
            FROM dim_vehicle
            WHERE vehicle_id = ?
            """,
            (vid,),
        ).fetchone()

        if not vehicle_row:
            sample_ids = [
                row["vehicle_id"]
                for row in conn.execute("SELECT vehicle_id FROM dim_vehicle LIMIT 5").fetchall()
            ]
            return {
                "vehicle_id": vid,
                "found": False,
                "sample_valid_vehicle_ids": sample_ids,
            }

        dtc_breakdown = [
            dict(row)
            for row in conn.execute(
                """
                SELECT
                    f.dtc_code,
                    COALESCE(d.system_category, 'Unknown') AS system_category,
                    COUNT(*) AS occurrences,
                    SUM(CASE WHEN f.anomaly_flag = 1 THEN 1 ELSE 0 END) AS anomalies,
                    ROUND(MAX(f.coolant_temp), 1) AS max_coolant_temp,
                    ROUND(AVG(f.engine_rpm), 1) AS avg_rpm
                FROM fact_telemetry f
                LEFT JOIN dim_dtc d ON f.dtc_code = d.dtc_code
                WHERE f.vehicle_id = ?
                GROUP BY f.dtc_code, d.system_category
                ORDER BY occurrences DESC
                """,
                (vid,),
            ).fetchall()
        ]

        return {
            "vehicle_id": vehicle_row["vehicle_id"],
            "powertrain_type": vehicle_row["powertrain_type"],
            "found": True,
            "dtc_breakdown": dtc_breakdown,
        }


def estimate_repair(part_name: str) -> dict:
    query = part_name.strip().lower()
    for key, details in PARTS_CATALOG.items():
        if key in query or query in key:
            labor_cost = round(details["labor_hours"] * LABOR_RATE_PER_HOUR, 2)
            total_estimate = round(details["part_cost_usd"] + labor_cost, 2)
            return {
                "part": key,
                "in_stock": details["in_stock"],
                "part_cost_usd": details["part_cost_usd"],
                "labor_hours": details["labor_hours"],
                "labor_rate_usd": LABOR_RATE_PER_HOUR,
                "estimated_total_usd": total_estimate,
            }
    return {
        "part": part_name,
        "error": "Part not found in local inventory catalog.",
    }


TOOLS = [
    {
        "type": "function",
        "name": "query_dtc_telemetry",
        "description": "Query the local SQLite vehicle telemetry data warehouse for an OBD-II DTC code's category, description, historical occurrence count, anomaly count, and average sensor readings.",
        "parameters": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "The 5-character OBD-II code, such as P0171, P0121, P0217, or P0300.",
                }
            },
            "required": ["code"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "get_vehicle_fault_history",
        "description": "Retrieve powertrain details and historical DTC/anomaly counts for a specific vehicle_id from the SQLite telemetry warehouse.",
        "parameters": {
            "type": "object",
            "properties": {
                "vehicle_id": {
                    "type": "string",
                    "description": "The vehicle identifier stored in dim_vehicle.",
                }
            },
            "required": ["vehicle_id"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "estimate_repair",
        "description": "Check local parts availability and calculate an estimated parts-and-labor repair cost for a specific automotive part.",
        "parameters": {
            "type": "object",
            "properties": {
                "part_name": {
                    "type": "string",
                    "description": "Name of the replacement part (e.g., 'maf sensor', 'spark plugs', 'intake boot', 'throttle body', 'thermostat', 'water pump').",
                }
            },
            "required": ["part_name"],
            "additionalProperties": False,
        },
    },
]


def execute_tool(name: str, arguments_json: str) -> str:
    try:
        args = json.loads(arguments_json)
        if name == "query_dtc_telemetry":
            result = query_dtc_telemetry(**args)
        elif name == "get_vehicle_fault_history":
            result = get_vehicle_fault_history(**args)
        elif name == "estimate_repair":
            result = estimate_repair(**args)
        else:
            result = {"error": f"Unknown tool: {name}"}
    except Exception as exc:
        result = {"error": f"Tool execution failed: {exc}"}
    return json.dumps(result)