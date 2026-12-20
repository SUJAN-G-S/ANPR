import datetime
import json
import math
import os
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Tuple

import mysql.connector

from config import (
    HOURLY_RATE_INR,
    MINIMUM_FEE_INR,
    MYSQL_CONFIG,
    RTO_DATA_PATH,
    SQLITE_DB_PATH,
    TOTAL_SLOTS,
)


def _format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _calculate_fee(seconds: int) -> float:
    if seconds <= 0:
        return MINIMUM_FEE_INR
    hours = seconds / 3600.0
    raw_fee = round(hours * HOURLY_RATE_INR, 2)
    return max(MINIMUM_FEE_INR, raw_fee)


def _parse_dt(value: Any) -> Optional[datetime.datetime]:
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value
    if isinstance(value, str):
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.datetime.strptime(value, fmt)
            except ValueError:
                continue
    return None


class DatabaseManager:
    """Unified database layer: connects to local MySQL, automatically falls back to SQLite."""

    def __init__(self) -> None:
        self.backend = "sqlite"
        self.connection = None
        self._lock = threading.Lock()
        self._connect()
        self.init_schema()
        self.seed_initial_data()

    def _connect(self) -> None:
        # Try MySQL first
        try:
            # Ensure database exists if MySQL server is reachable
            base_cfg = {k: v for k, v in MYSQL_CONFIG.items() if k != "database"}
            tmp_conn = mysql.connector.connect(**base_cfg)
            tmp_cur = tmp_conn.cursor()
            tmp_cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{MYSQL_CONFIG['database']}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
            tmp_conn.commit()
            tmp_cur.close()
            tmp_conn.close()

            self.connection = mysql.connector.connect(**MYSQL_CONFIG)
            self.backend = "mysql"
            return
        except Exception as exc:
            print(f"[DB] MySQL unavailable ({exc}). Switching automatically to SQLite: {SQLITE_DB_PATH}")

        # Fallback to SQLite
        self.connection = sqlite3.connect(SQLITE_DB_PATH, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.backend = "sqlite"

    def _q(self, sql: str) -> str:
        """Convert %s placeholders to ? when using SQLite."""
        if self.backend == "sqlite":
            return sql.replace("%s", "?")
        return sql

    def _execute(self, sql: str, params: Tuple = ()) -> Any:
        cur = self.connection.cursor()
        cur.execute(self._q(sql), params)
        return cur

    def init_schema(self) -> None:
        """Create all required tables automatically on first run."""
        if self.backend == "mysql":
            stmts = [
                """
                CREATE TABLE IF NOT EXISTS parking_sessions (
                    id INT NOT NULL AUTO_INCREMENT,
                    vehicle_number VARCHAR(20) NOT NULL,
                    entry_time DATETIME NOT NULL,
                    exit_time DATETIME NULL,
                    duration_seconds INT NOT NULL DEFAULT 0,
                    duration_text VARCHAR(32) NOT NULL DEFAULT '',
                    amount_due DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
                    status VARCHAR(20) NOT NULL DEFAULT 'Active',
                    slot_id INT NULL,
                    payment_time DATETIME NULL,
                    confidence DOUBLE NOT NULL DEFAULT 0.0,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (id),
                    INDEX idx_vehicle_status (vehicle_number, status)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """,
                """
                CREATE TABLE IF NOT EXISTS slot (
                    slot_id INT NOT NULL,
                    status VARCHAR(45) NOT NULL DEFAULT 'Empty',
                    PRIMARY KEY (slot_id)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """,
                """
                CREATE TABLE IF NOT EXISTS login (
                    loginid VARCHAR(45) NOT NULL,
                    password VARCHAR(45) NOT NULL,
                    PRIMARY KEY (loginid)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """,
                """
                CREATE TABLE IF NOT EXISTS vehicle (
                    vehicle_id VARCHAR(20) NOT NULL,
                    owner_name VARCHAR(64) NOT NULL,
                    model VARCHAR(64) NOT NULL,
                    color VARCHAR(45) NOT NULL,
                    contact VARCHAR(20) NOT NULL,
                    address VARCHAR(128) NOT NULL,
                    PRIMARY KEY (vehicle_id)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """,
                """
                CREATE TABLE IF NOT EXISTS bill (
                    bill_id INT NOT NULL AUTO_INCREMENT,
                    exit_id INT NOT NULL,
                    total_amount DECIMAL(10, 2) DEFAULT NULL,
                    status VARCHAR(20) NOT NULL DEFAULT 'Pending',
                    payment_time DATETIME DEFAULT NULL,
                    vehicle_id VARCHAR(20) NOT NULL,
                    duration VARCHAR(20) NOT NULL,
                    entrytime VARCHAR(20) NOT NULL,
                    PRIMARY KEY (bill_id)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """,
            ]
        else:
            stmts = [
                """
                CREATE TABLE IF NOT EXISTS parking_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    vehicle_number TEXT NOT NULL,
                    entry_time TEXT NOT NULL,
                    exit_time TEXT,
                    duration_seconds INTEGER NOT NULL DEFAULT 0,
                    duration_text TEXT NOT NULL DEFAULT '',
                    amount_due REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'Active',
                    slot_id INTEGER,
                    payment_time TEXT,
                    confidence REAL NOT NULL DEFAULT 0.0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS slot (
                    slot_id INTEGER PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'Empty'
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS login (
                    loginid TEXT PRIMARY KEY,
                    password TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS vehicle (
                    vehicle_id TEXT PRIMARY KEY,
                    owner_name TEXT NOT NULL,
                    model TEXT NOT NULL,
                    color TEXT NOT NULL,
                    contact TEXT NOT NULL,
                    address TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS bill (
                    bill_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    exit_id INTEGER NOT NULL,
                    total_amount REAL,
                    status TEXT NOT NULL DEFAULT 'Pending',
                    payment_time TEXT,
                    vehicle_id TEXT NOT NULL,
                    duration TEXT NOT NULL,
                    entrytime TEXT NOT NULL
                )
                """,
            ]

        for stmt in stmts:
            cur = self.connection.cursor()
            cur.execute(stmt)
            cur.close()
        self.connection.commit()

    def seed_initial_data(self) -> None:
        """Seed slots, default login, and sample parking sessions if empty."""
        # Seed slots 1..TOTAL_SLOTS
        cur = self._execute("SELECT COUNT(*) FROM slot")
        slot_count = cur.fetchone()[0]
        cur.close()
        if slot_count == 0:
            for sid in range(1, TOTAL_SLOTS + 1):
                c = self._execute("INSERT INTO slot (slot_id, status) VALUES (%s, %s)", (sid, "Empty"))
                c.close()

        # Seed default login
        cur = self._execute("SELECT COUNT(*) FROM login")
        login_count = cur.fetchone()[0]
        cur.close()
        if login_count == 0:
            c = self._execute("INSERT INTO login (loginid, password) VALUES (%s, %s)", ("admin", "admin123"))
            c.close()

        # Seed sample parking sessions so dashboard is immediately demonstrable
        cur = self._execute("SELECT COUNT(*) FROM parking_sessions")
        session_count = cur.fetchone()[0]
        cur.close()
        if session_count == 0:
            now = datetime.datetime.now().replace(microsecond=0)
            samples = [
                # Active sessions
                ("MH12AB1234", now - datetime.timedelta(minutes=42), None, 0, "", 0.0, "Active", 1, None, 0.94),
                ("DL7CD5017", now - datetime.timedelta(minutes=18), None, 0, "", 0.0, "Active", 2, None, 0.91),
                # Paid historical sessions
                (
                    "MH14XY6789",
                    now - datetime.timedelta(hours=3, minutes=15),
                    now - datetime.timedelta(hours=1, minutes=5),
                    7800,
                    "02:10:00",
                    43.33,
                    "Paid",
                    None,
                    now - datetime.timedelta(hours=1, minutes=4),
                    0.96,
                ),
                (
                    "KA01MN4321",
                    now - datetime.timedelta(hours=2, minutes=20),
                    now - datetime.timedelta(hours=1, minutes=40),
                    2400,
                    "00:40:00",
                    20.00,
                    "Paid",
                    None,
                    now - datetime.timedelta(hours=1, minutes=39),
                    0.89,
                ),
            ]
            for row in samples:
                v_num, e_t, x_t, d_s, d_t, amt, st, s_id, p_t, conf = row
                c = self._execute(
                    """
                    INSERT INTO parking_sessions
                    (vehicle_number, entry_time, exit_time, duration_seconds, duration_text, amount_due, status, slot_id, payment_time, confidence)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        v_num,
                        e_t.strftime("%Y-%m-%d %H:%M:%S"),
                        x_t.strftime("%Y-%m-%d %H:%M:%S") if x_t else None,
                        d_s,
                        d_t,
                        amt,
                        st,
                        s_id,
                        p_t.strftime("%Y-%m-%d %H:%M:%S") if p_t else None,
                        conf,
                    ),
                )
                c.close()
                if st == "Active" and s_id:
                    u = self._execute("UPDATE slot SET status = 'Occupied' WHERE slot_id = %s", (s_id,))
                    u.close()

        self.connection.commit()

    def fetch_rto_info(self, vehicle_number: str) -> Optional[Dict[str, Any]]:
        if not os.path.exists(RTO_DATA_PATH):
            return None
        try:
            with open(RTO_DATA_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            for rec in data.get("RTO_Records", []):
                if rec.get("registration_number", "").upper() == vehicle_number.upper():
                    return rec
        except Exception:
            return None
        return None

    def _get_free_slot(self) -> Optional[int]:
        cur = self._execute("SELECT slot_id FROM slot WHERE status = 'Empty' ORDER BY slot_id ASC LIMIT 1")
        row = cur.fetchone()
        cur.close()
        return row[0] if row else None

    def has_active_session(self, vehicle_number: str) -> bool:
        with self._lock:
            plate = vehicle_number.strip().upper()
            cur = self._execute(
                "SELECT 1 FROM parking_sessions WHERE vehicle_number = %s AND status = 'Active' LIMIT 1",
                (plate,),
            )
            row = cur.fetchone()
            cur.close()
            return row is not None

    def record_entry(self, vehicle_number: str, confidence: float = 0.0) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        with self._lock:
            return self._record_entry_unlocked(vehicle_number, confidence)

    def _record_entry_unlocked(self, vehicle_number: str, confidence: float = 0.0) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        plate = vehicle_number.strip().upper()
        if not plate:
            return False, "Vehicle number cannot be empty.", None

        # Check if already active
        cur = self._execute(
            "SELECT id, entry_time, slot_id FROM parking_sessions WHERE vehicle_number = %s AND status = 'Active' ORDER BY id DESC LIMIT 1",
            (plate,),
        )
        existing = cur.fetchone()
        cur.close()
        if existing:
            return False, f"Vehicle {plate} already has an Active parking session.", None

        slot_id = self._get_free_slot()
        if slot_id is None:
            return False, "Parking lot is full (no empty slots available).", None

        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = self._execute(
            """
            INSERT INTO parking_sessions
            (vehicle_number, entry_time, status, slot_id, confidence)
            VALUES (%s, %s, 'Active', %s, %s)
            """,
            (plate, now_str, slot_id, float(confidence)),
        )
        session_id = cur.lastrowid
        cur.close()

        u = self._execute("UPDATE slot SET status = 'Occupied' WHERE slot_id = %s", (slot_id,))
        u.close()
        self.connection.commit()

        return True, f"Entry recorded for {plate} (Slot #{slot_id}).", {
            "id": session_id,
            "vehicle_number": plate,
            "entry_time": now_str,
            "slot_id": slot_id,
            "status": "Active",
            "confidence": round(float(confidence), 2),
        }

    def record_exit(self, vehicle_number: Optional[str] = None) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Find active session (for vehicle_number or most recent active if omitted), compute duration & fee."""
        with self._lock:
            return self._record_exit_unlocked(vehicle_number)

    def _record_exit_unlocked(self, vehicle_number: Optional[str] = None) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        if vehicle_number:
            plate = vehicle_number.strip().upper()
            cur = self._execute(
                "SELECT id, vehicle_number, entry_time, slot_id FROM parking_sessions WHERE vehicle_number = %s AND status = 'Active' ORDER BY id DESC LIMIT 1",
                (plate,),
            )
        else:
            cur = self._execute(
                "SELECT id, vehicle_number, entry_time, slot_id FROM parking_sessions WHERE status = 'Active' ORDER BY id DESC LIMIT 1"
            )
        row = cur.fetchone()
        cur.close()

        if not row:
            target = vehicle_number.strip().upper() if vehicle_number else "any vehicle"
            return False, f"No Active parking session found for {target}.", None

        session_id, plate, entry_raw, slot_id = row[0], row[1], row[2], row[3]
        entry_dt = _parse_dt(entry_raw) or datetime.datetime.now()
        exit_dt = datetime.datetime.now().replace(microsecond=0)
        duration_seconds = max(1, int((exit_dt - entry_dt).total_seconds()))
        duration_text = _format_duration(duration_seconds)
        amount_due = _calculate_fee(duration_seconds)
        exit_str = exit_dt.strftime("%Y-%m-%d %H:%M:%S")

        cur = self._execute(
            """
            UPDATE parking_sessions
            SET exit_time = %s, duration_seconds = %s, duration_text = %s, amount_due = %s, status = 'Pending'
            WHERE id = %s
            """,
            (exit_str, duration_seconds, duration_text, amount_due, session_id),
        )
        cur.close()

        if slot_id is not None:
            u = self._execute("UPDATE slot SET status = 'Empty' WHERE slot_id = %s", (slot_id,))
            u.close()

        self.connection.commit()

        return True, f"Exit recorded for {plate}. Fee due: ₹{amount_due:.2f}", {
            "id": session_id,
            "vehicle_number": plate,
            "entry_time": entry_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "exit_time": exit_str,
            "duration_seconds": duration_seconds,
            "duration_text": duration_text,
            "amount_due": float(amount_due),
            "status": "Pending",
            "slot_id": slot_id,
        }

    def get_session_for_payment(self, vehicle_number: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._get_session_for_payment_unlocked(vehicle_number)

    def _get_session_for_payment_unlocked(self, vehicle_number: str) -> Optional[Dict[str, Any]]:
        plate = vehicle_number.strip().upper()
        cur = self._execute(
            """
            SELECT id, vehicle_number, entry_time, exit_time, duration_seconds, duration_text, amount_due, status, slot_id, payment_time
            FROM parking_sessions
            WHERE vehicle_number = %s
            ORDER BY CASE status WHEN 'Pending' THEN 0 WHEN 'Active' THEN 1 ELSE 2 END, id DESC
            LIMIT 1
            """,
            (plate,),
        )
        row = cur.fetchone()
        cur.close()
        if not row:
            return None

        entry_dt = _parse_dt(row[2])
        exit_dt = _parse_dt(row[3])
        duration_text = row[5]
        amount_due = float(row[6] or 0.0)

        # If still Active when /pay/<plate> is opened, preview live duration & fee
        if row[7] == "Active" and entry_dt:
            now_dt = datetime.datetime.now().replace(microsecond=0)
            secs = max(1, int((now_dt - entry_dt).total_seconds()))
            exit_dt = now_dt
            duration_text = _format_duration(secs)
            amount_due = _calculate_fee(secs)

        return {
            "id": row[0],
            "vehicle_number": row[1],
            "entry_time": entry_dt.strftime("%Y-%m-%d %H:%M:%S") if entry_dt else str(row[2]),
            "exit_time": exit_dt.strftime("%Y-%m-%d %H:%M:%S") if exit_dt else "-",
            "duration_text": duration_text or "00:00:00",
            "amount_due": round(amount_due, 2),
            "status": row[7],
            "slot_id": row[8],
            "payment_time": str(row[9]) if row[9] else None,
            "rto": self.fetch_rto_info(plate),
        }

    def mark_paid(self, vehicle_number: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        with self._lock:
            return self._mark_paid_unlocked(vehicle_number)

    def _mark_paid_unlocked(self, vehicle_number: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        plate = vehicle_number.strip().upper()
        cur = self._execute(
            """
            SELECT id, entry_time, exit_time, duration_seconds, duration_text, amount_due, status, slot_id
            FROM parking_sessions
            WHERE vehicle_number = %s AND status IN ('Pending', 'Active')
            ORDER BY CASE status WHEN 'Pending' THEN 0 ELSE 1 END, id DESC
            LIMIT 1
            """,
            (plate,),
        )
        row = cur.fetchone()
        cur.close()
        if not row:
            return False, f"No unpaid parking session found for {plate}.", None

        session_id, entry_raw, exit_raw, dur_s, dur_t, amt, status, slot_id = row
        now_dt = datetime.datetime.now().replace(microsecond=0)
        now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

        if status == "Active":
            entry_dt = _parse_dt(entry_raw) or now_dt
            dur_s = max(1, int((now_dt - entry_dt).total_seconds()))
            dur_t = _format_duration(dur_s)
            amt = _calculate_fee(dur_s)
            exit_str = now_str
        else:
            exit_dt = _parse_dt(exit_raw)
            exit_str = exit_dt.strftime("%Y-%m-%d %H:%M:%S") if exit_dt else now_str
            amt = float(amt or MINIMUM_FEE_INR)

        cur = self._execute(
            """
            UPDATE parking_sessions
            SET exit_time = %s, duration_seconds = %s, duration_text = %s, amount_due = %s, status = 'Paid', payment_time = %s
            WHERE id = %s
            """,
            (exit_str, dur_s, dur_t, amt, now_str, session_id),
        )
        cur.close()

        if slot_id is not None:
            u = self._execute("UPDATE slot SET status = 'Empty' WHERE slot_id = %s", (slot_id,))
            u.close()

        self.connection.commit()
        return True, f"Payment confirmed for {plate} (₹{float(amt):.2f}). Gate Open!", {
            "id": session_id,
            "vehicle_number": plate,
            "amount_due": float(amt),
            "status": "Paid",
            "payment_time": now_str,
        }

    def get_dashboard_data(self) -> Dict[str, Any]:
        with self._lock:
            cur = self._execute(
                """
                SELECT id, vehicle_number, entry_time, exit_time, duration_text, amount_due, status, slot_id, payment_time, confidence
                FROM parking_sessions
                ORDER BY id DESC
                """
            )
            rows = cur.fetchall()
            cur.close()

            current_sessions: List[Dict[str, Any]] = []
            paid_sessions: List[Dict[str, Any]] = []
            total_revenue = 0.0
            active_count = 0
            now_dt = datetime.datetime.now().replace(microsecond=0)

            for r in rows:
                status = r[6]
                duration_text = r[4] or "-"
                amount_due = round(float(r[5] or 0.0), 2)

                item = {
                    "id": r[0],
                    "vehicle_number": r[1],
                    "entry_time": str(r[2]),
                    "exit_time": str(r[3]) if r[3] else "-",
                    "duration_text": duration_text,
                    "amount_due": amount_due,
                    "status": status,
                    "slot_id": r[7],
                    "payment_time": str(r[8]) if r[8] else "-",
                    "confidence": round(float(r[9] or 0.0), 2),
                }
                if status in ("Active", "Pending"):
                    current_sessions.append(item)
                    if status == "Active":
                        active_count += 1
                elif status == "Paid":
                    paid_sessions.append(item)
                    total_revenue += float(r[5] or 0.0)

            cur = self._execute("SELECT COUNT(*) FROM slot WHERE status = 'Empty'")
            available_slots = cur.fetchone()[0]
            cur.close()

            return {
                "db_backend": self.backend.upper(),
                "current_sessions": current_sessions,
                "paid_sessions": paid_sessions,
                "currently_parked": active_count,
                "available_slots": available_slots,
                "total_slots": TOTAL_SLOTS,
                "total_revenue": round(total_revenue, 2),
                "paid_count": len(paid_sessions),
            }
