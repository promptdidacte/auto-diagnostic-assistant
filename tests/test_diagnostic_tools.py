import json
import sqlite3
import pytest
import diagnostic_tools


@pytest.fixture
def temp_warehouse(tmp_path, monkeypatch):
    db_file = tmp_path / "test_telemetry_dw.db"
    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
        CREATE TABLE dim_dtc (
            dtc_code TEXT PRIMARY KEY,
            system_category TEXT,
            description TEXT
        );
        CREATE TABLE dim_vehicle (
            vehicle_id TEXT PRIMARY KEY,
            powertrain_type TEXT
        );
        CREATE TABLE dim_time (
            time_id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp_raw TEXT,
            hour_of_day INTEGER,
            time_bucket TEXT
        );
        CREATE TABLE fact_telemetry (
            telemetry_id INTEGER PRIMARY KEY AUTOINCREMENT,
            vehicle_id TEXT,
            time_id INTEGER,
            dtc_code TEXT,
            engine_rpm REAL,
            coolant_temp REAL,
            engine_load REAL,
            throttle_pos REAL,
            vehicle_speed REAL,
            anomaly_flag INTEGER
        );

        INSERT INTO dim_dtc VALUES ('P0171', 'Powertrain', 'System Too Lean (Bank 1)');
        INSERT INTO dim_vehicle VALUES ('VEH_001', 'ICE');
        INSERT INTO dim_time (timestamp_raw, hour_of_day, time_bucket) VALUES ('2026-01-01 10:00:00', 10, 'Morning');
        INSERT INTO fact_telemetry (
            vehicle_id, time_id, dtc_code, engine_rpm, coolant_temp,
            engine_load, throttle_pos, vehicle_speed, anomaly_flag
        ) VALUES ('VEH_001', 1, 'P0171', -0.4, -0.2, 0.5, 0.3, -0.1, 1);
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(diagnostic_tools, "DB_PATH", db_file)
    return db_file


def test_query_dtc_telemetry_found(temp_warehouse):
    result = diagnostic_tools.query_dtc_telemetry("p0171")
    assert result["found_in_warehouse"] is True
    assert result["code"] == "P0171"
    assert result["system_category"] == "Powertrain"
    assert "z-score" in result["sensor_units"]
    assert result["telemetry_summary"]["total_records"] == 1
    assert result["telemetry_summary"]["anomaly_records"] == 1


def test_query_dtc_telemetry_not_found(temp_warehouse):
    result = diagnostic_tools.query_dtc_telemetry("P9999")
    assert result["found_in_warehouse"] is False
    assert result["code"] == "P9999"


def test_get_vehicle_fault_history_found(temp_warehouse):
    result = diagnostic_tools.get_vehicle_fault_history("VEH_001")
    assert result["found"] is True
    assert result["powertrain_type"] == "ICE"
    assert len(result["dtc_breakdown"]) == 1
    assert result["dtc_breakdown"][0]["dtc_code"] == "P0171"


def test_get_vehicle_fault_history_unknown_returns_samples(temp_warehouse):
    result = diagnostic_tools.get_vehicle_fault_history("UNKNOWN_ID")
    assert result["found"] is False
    assert "VEH_001" in result["sample_valid_vehicle_ids"]


def test_estimate_repair_valid_part():
    result = diagnostic_tools.estimate_repair("MAF Sensor")
    assert result["part"] == "maf sensor"
    assert result["in_stock"] is True
    assert result["estimated_total_usd"] == 212.5


def test_estimate_repair_unknown_part():
    result = diagnostic_tools.estimate_repair("flux capacitor")
    assert "error" in result


def test_execute_tool_missing_db_returns_json_error(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostic_tools, "DB_PATH", tmp_path / "missing.db")
    output = json.loads(diagnostic_tools.execute_tool("query_dtc_telemetry", '{"code": "P0171"}'))
    assert "error" in output


def test_execute_tool_unknown_tool():
    output = json.loads(diagnostic_tools.execute_tool("nonexistent_tool", "{}"))
    assert "Unknown tool" in output["error"]