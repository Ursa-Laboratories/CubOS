"""Legacy ASMI database upgrades preserve measurements across failures."""

import sqlite3
from contextlib import closing

import pytest

from cubos.data.data_reader import DataReader
from cubos.data.data_store import DataStore
from cubos.protocol_engine.measurements import InstrumentMeasurement, MeasurementType


@pytest.fixture
def legacy_database(tmp_path):
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            """
            CREATE TABLE campaigns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                description TEXT NOT NULL,
                deck_config TEXT,
                board_config TEXT,
                gantry_config TEXT,
                protocol_config TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                status TEXT NOT NULL DEFAULT 'running'
            );
            CREATE TABLE experiments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
                labware_name TEXT NOT NULL,
                well_id TEXT,
                contents TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE asmi_measurements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                experiment_id INTEGER NOT NULL REFERENCES experiments(id),
                sample_timestamps TEXT NOT NULL,
                z_positions TEXT NOT NULL,
                raw_forces TEXT NOT NULL,
                corrected_forces TEXT NOT NULL,
                directions TEXT NOT NULL,
                baseline_avg REAL NOT NULL,
                baseline_std REAL NOT NULL,
                force_exceeded INTEGER NOT NULL DEFAULT 0,
                data_points INTEGER NOT NULL,
                step_size_mm REAL NOT NULL,
                z_target_mm REAL NOT NULL,
                force_limit_n REAL NOT NULL,
                timestamp TEXT NOT NULL DEFAULT (datetime('now'))
            );
            INSERT INTO campaigns (id, description) VALUES (3, 'legacy ASMI');
            INSERT INTO experiments (id, campaign_id, labware_name, well_id)
                VALUES (7, 3, 'film_plate', 'B1');
            INSERT INTO asmi_measurements VALUES (
                11, 7, '[1.0, 1.1]', '[0.0, -0.1]', '[0.01, 0.02]',
                '[0.005, 0.015]', '["down", "up"]', 0.005, 0.001, 0, 2,
                0.1, -2.0, 10.0, '2026-01-02 03:04:05'
            );
            """
        )
    return path


@pytest.mark.parametrize(
    "action, target_arg, target",
    [
        (sqlite3.SQLITE_INSERT, 0, "asmi_measurements_new"),
        (sqlite3.SQLITE_DROP_TABLE, 0, "asmi_measurements"),
        (sqlite3.SQLITE_ALTER_TABLE, 1, "asmi_measurements_new"),
    ],
    ids=["copy", "drop", "rename"],
)
def test_failed_upgrade_preserves_legacy_rows_and_can_retry(
    legacy_database, monkeypatch, action, target_arg, target
):
    connect = sqlite3.connect
    with closing(connect(legacy_database)) as connection:
        original_rows = connection.execute("SELECT * FROM asmi_measurements").fetchall()
        original_schema = connection.execute("PRAGMA table_info(asmi_measurements)").fetchall()

    opened = []

    def connect_with_failure(*args, **kwargs):
        connection = connect(*args, **kwargs)
        opened.append(connection)

        def deny_step(operation, arg1, arg2, _database, _source):
            if operation == action and (arg1, arg2)[target_arg] == target:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(deny_step)
        return connection

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect_with_failure)
        try:
            with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
                DataStore(legacy_database)
            assert not opened[0].in_transaction
        finally:
            for connection in opened:
                connection.close()

    with closing(connect(legacy_database)) as connection:
        assert connection.execute("PRAGMA table_info(asmi_measurements)").fetchall() == original_schema
        assert connection.execute("SELECT * FROM asmi_measurements").fetchall() == original_rows
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name = 'asmi_measurements_new'"
        ).fetchall() == []

    with DataStore(legacy_database) as store:
        assert store._conn.execute("SELECT * FROM asmi_measurements").fetchall() == original_rows


def test_upgrade_preserves_results_accepts_missing_metadata_and_is_idempotent(legacy_database):
    with DataReader(db_path=str(legacy_database)) as reader:
        original = reader.get_measurements(7, "asmi_measurements")

    measurement = InstrumentMeasurement(
        measurement_type=MeasurementType.ASMI_INDENTATION,
        payload={
            "sample_timestamps": [2.0],
            "z_positions_mm": [-0.2],
            "raw_forces_n": [0.03],
            "corrected_forces_n": [0.025],
            "directions": ["down"],
        },
        metadata={
            "baseline_avg": 0.005,
            "baseline_std": 0.001,
            "force_exceeded": False,
            "data_points": 1,
        },
    )
    with DataStore(legacy_database) as store:
        measurement_id = store.log_measurement(7, measurement)
        assert measurement_id > 11
        assert store._conn.execute("PRAGMA foreign_key_check").fetchall() == []

    with DataStore(legacy_database):
        pass
    with DataReader(db_path=str(legacy_database)) as reader:
        results = reader.get_measurements(7, "asmi_measurements")
        assert len(results) == 2
        assert results[0] == original[0]
        assert results[1]["id"] == measurement_id
        assert results[1]["raw_forces"] == "[0.03]"
        for name in ("step_size_mm", "z_target_mm", "force_limit_n"):
            assert results[1][name] is None
