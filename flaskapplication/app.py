import io
import json
import os
import sys
import time
from typing import Any, Dict, Optional
from urllib.parse import quote

import qrcode
from flask import Flask, Response, jsonify, render_template, request

# Ensure project root is on sys.path when running flaskapplication/app.py directly
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from anpr_engine import ANPREngine
from config import BASE_DIR, FLASK_HOST, FLASK_PORT, PUBLIC_BASE_URL, QR_OUTPUT_DIR
from database import DatabaseManager

UPI_CONFIG_PATH = os.path.join(BASE_DIR, "upi_config.json")

SAMPLE_DEMO_PLATES = [
    "MH12DE4567",
    "DL3CBJ1384",
    "KA05MJ8899",
    "MH15GR9755",
    "TN09AZ2026",
]


def normalize_upi_id(raw: str) -> str:
    val = raw.strip()
    if not val:
        return ""
    # If user enters a 10-digit phone number without @handle, default to @ybl (PhonePe/UPI)
    if val.isdigit() and len(val) == 10:
        return f"{val}@ybl"
    return val


def build_qr_payload(vehicle_number: str, amount_due: float, upi_id: str = "", base_url: str = PUBLIC_BASE_URL) -> str:
    plate = vehicle_number.strip().upper()
    if upi_id:
        return (
            f"upi://pay?pa={quote(upi_id)}"
            f"&pn={quote('AI Smart Parking')}"
            f"&am={amount_due:.2f}"
            f"&cu=INR"
            f"&tn={quote(f'Parking {plate}')}"
        )
    return f"{base_url.rstrip('/')}/pay/{plate}?amount={amount_due:.2f}"


def generate_payment_qr_bytes(vehicle_number: str, amount_due: float, upi_id: str = "", base_url: str = PUBLIC_BASE_URL) -> bytes:
    """Generate a unique real-time QR code PNG for an exited vehicle and its exact exit amount."""
    os.makedirs(QR_OUTPUT_DIR, exist_ok=True)
    plate = vehicle_number.strip().upper()
    payload = build_qr_payload(plate, amount_due, upi_id=upi_id, base_url=base_url)

    qr_path = os.path.join(QR_OUTPUT_DIR, f"{plate}.png")
    img = qrcode.make(payload)
    img.save(qr_path)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class ParkingApp:
    def __init__(self, start_camera: bool = True) -> None:
        self.app = Flask(__name__, template_folder="templates", static_folder="static")
        self.db = DatabaseManager()
        self.upi_id = self._load_upi_id()
        self.anpr = ANPREngine(on_plate_detected=self._handle_auto_plate)
        if start_camera:
            self.anpr.start()

        self.demo_plate_idx = 0
        self.gate_state: Dict[str, Any] = {
            "open": False,
            "message": "Gate Closed",
            "vehicle_number": None,
            "updated_at": None,
        }
        self.last_qr: Optional[Dict[str, Any]] = None
        self.last_event: str = "AI ANPR Ready: 1st detection = Entry (stores time), 2nd detection = Exit (calculates fee & generates unique QR)."
        self.setup_routes()

    def _load_upi_id(self) -> str:
        if os.path.exists(UPI_CONFIG_PATH):
            try:
                with open(UPI_CONFIG_PATH, "r", encoding="utf-8") as f:
                    return normalize_upi_id(json.load(f).get("upi_id", ""))
            except Exception:
                return ""
        return ""

    def _save_upi_id(self, upi_id: str) -> None:
        with open(UPI_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({"upi_id": upi_id}, f, indent=2)

    def _build_qr_info(self, session: Dict[str, Any]) -> Dict[str, Any]:
        plate = session["vehicle_number"]
        amount = float(session["amount_due"])
        generate_payment_qr_bytes(plate, amount, upi_id=self.upi_id)
        return {
            "vehicle_number": plate,
            "pay_url": f"/pay/{plate}?amount={amount:.2f}",
            "qr_payload": build_qr_payload(plate, amount, upi_id=self.upi_id),
            "qr_image_url": f"/qr/{plate}.png",
            "amount_due": f"{amount:.2f}",
            "duration_text": session["duration_text"],
            "upi_id": self.upi_id,
        }

    def _handle_auto_plate(self, plate: str, confidence: float) -> None:
        """1st detection = Entry (stores entry time, no fee); 2nd detection of same plate = Exit (calculates fee + unique QR)."""
        if not self.db.has_active_session(plate):
            ok, msg, session = self.db.record_entry(plate, confidence=confidence)
            if ok and session:
                print(f"[ANPR-ENTRY] {msg}")
                self.last_event = f"AI Entry Stored: {plate} at {session['entry_time']} (Slot #{session['slot_id']})"
        else:
            ok, msg, session = self.db.record_exit(plate)
            if ok and session:
                print(f"[ANPR-EXIT] {msg}")
                self.last_qr = self._build_qr_info(session)
                self.last_event = f"AI Exit Calculated: {plate} | Duration: {session['duration_text']} | Fee: ₹{session['amount_due']:.2f} — QR Ready!"

    def _next_demo_plate(self) -> str:
        plate = SAMPLE_DEMO_PLATES[self.demo_plate_idx % len(SAMPLE_DEMO_PLATES)]
        self.demo_plate_idx += 1
        return plate

    def setup_routes(self) -> None:
        @self.app.route("/")
        def home():
            dash = self.db.get_dashboard_data()
            det = self.anpr.get_latest_detection()
            return render_template(
                "index.html",
                dashboard=dash,
                detection=det,
                gate=self.gate_state,
                last_qr=self.last_qr,
                auto_register=self.anpr.auto_register,
                last_event=self.last_event,
                upi_id=self.upi_id,
            )

        @self.app.route("/video_feed")
        def video_feed():
            return Response(
                self.anpr.generate_mjpeg_frames(),
                mimetype="multipart/x-mixed-replace; boundary=frame",
            )

        @self.app.route("/api/status")
        def api_status():
            if self.gate_state["open"] and self.gate_state["updated_at"]:
                if time.time() - self.gate_state["updated_at"] > 15:
                    self.gate_state["open"] = False
                    self.gate_state["message"] = "Gate Closed"

            dash = self.db.get_dashboard_data()
            return jsonify(
                {
                    "detection": self.anpr.get_latest_detection(),
                    "dashboard": dash,
                    "gate": self.gate_state,
                    "last_qr": self.last_qr,
                    "auto_register": self.anpr.auto_register,
                    "last_event": self.last_event,
                    "upi_id": self.upi_id,
                }
            )

        @self.app.route("/api/upi_config", methods=["POST"])
        def api_upi_config():
            payload = request.get_json(silent=True) or {}
            raw = payload.get("upi_id", "")
            self.upi_id = normalize_upi_id(raw)
            self._save_upi_id(self.upi_id)
            if self.last_qr:
                self.last_qr["upi_id"] = self.upi_id
                self.last_qr["qr_payload"] = build_qr_payload(
                    self.last_qr["vehicle_number"], float(self.last_qr["amount_due"]), upi_id=self.upi_id
                )
            msg = f"UPI QR linked to {self.upi_id}" if self.upi_id else "Switched to Local Checkout QR (http://localhost:5000/pay/...)"
            self.last_event = msg
            return jsonify({"ok": True, "upi_id": self.upi_id, "message": msg})

        @self.app.route("/api/auto_mode", methods=["POST"])
        def api_auto_mode():
            payload = request.get_json(silent=True) or {}
            enabled = bool(payload.get("enabled", not self.anpr.auto_register))
            self.anpr.auto_register = enabled
            self.last_event = f"AI Auto-Detection {'Enabled' if enabled else 'Paused'}."
            return jsonify({"ok": True, "auto_register": enabled, "message": self.last_event})

        @self.app.route("/api/entry", methods=["POST"])
        def api_entry():
            payload = request.get_json(silent=True) or {}
            det = self.anpr.get_latest_detection()
            plate = (payload.get("vehicle_number") or det.get("plate") or "").strip().upper()
            confidence = float(payload.get("confidence") or det.get("confidence") or 0.92)

            if not plate:
                plate = self._next_demo_plate()

            ok, msg, session = self.db.record_entry(plate, confidence=confidence)
            if ok:
                self.last_event = msg
            status_code = 200 if ok else 400
            return jsonify({"ok": ok, "message": msg, "session": session}), status_code

        @self.app.route("/api/exit", methods=["POST"])
        def api_exit():
            payload = request.get_json(silent=True) or {}
            det = self.anpr.get_latest_detection()
            plate = (payload.get("vehicle_number") or det.get("plate") or "").strip().upper()

            ok, msg, session = self.db.record_exit(plate if plate else None)
            if not ok or not session:
                return jsonify({"ok": False, "message": msg, "session": None}), 400

            self.last_event = msg
            self.last_qr = self._build_qr_info(session)
            return jsonify(
                {
                    "ok": True,
                    "message": msg,
                    "session": session,
                    "qr": self.last_qr,
                }
            )

        @self.app.route("/qr/<vehicle_number>.png")
        def serve_qr(vehicle_number: str):
            """Generate a unique QR code for an exited vehicle with its exact calculated exit amount."""
            plate = vehicle_number.strip().upper()
            session = self.db.get_session_for_payment(plate)
            amount = float(session["amount_due"]) if session else 20.00
            png_bytes = generate_payment_qr_bytes(plate, amount, upi_id=self.upi_id)
            resp = Response(png_bytes, mimetype="image/png")
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            return resp

        @self.app.route("/pay/<vehicle_number>")
        def payment_page(vehicle_number: str):
            plate = vehicle_number.strip().upper()
            if request.args.get("auto") == "1":
                ok, msg, paid_session = self.db.mark_paid(plate)
                if ok and paid_session:
                    self.gate_state = {
                        "open": True,
                        "message": f"Gate Open - {paid_session['vehicle_number']} Paid ₹{paid_session['amount_due']:.2f}",
                        "vehicle_number": paid_session["vehicle_number"],
                        "updated_at": time.time(),
                    }
                    self.last_event = f"Payment Verified for {plate} — Gate Open!"

            session = self.db.get_session_for_payment(plate)
            if not session:
                return render_template(
                    "pay.html",
                    session=None,
                    vehicle_number=plate,
                    error=f"No parking record found for {plate}.",
                ), 404
            return render_template("pay.html", session=session, vehicle_number=session["vehicle_number"], error=None)

        @self.app.route("/pay/<vehicle_number>/confirm", methods=["POST"])
        def confirm_payment(vehicle_number: str):
            ok, msg, session = self.db.mark_paid(vehicle_number)
            if ok and session:
                self.gate_state = {
                    "open": True,
                    "message": f"Gate Open - {session['vehicle_number']} Paid ₹{session['amount_due']:.2f}",
                    "vehicle_number": session["vehicle_number"],
                    "updated_at": time.time(),
                }
                self.last_event = f"Payment Verified for {session['vehicle_number']} (₹{session['amount_due']:.2f}) — Gate Open!"
                if self.last_qr and self.last_qr["vehicle_number"] == session["vehicle_number"]:
                    self.last_qr = None
                return jsonify({"ok": True, "message": msg, "session": session, "gate": self.gate_state})
            return jsonify({"ok": False, "message": msg}), 400

    def run(self) -> None:
        print(f"[Flask] Starting AI Smart Parking Dashboard at http://localhost:{FLASK_PORT}")
        self.app.run(debug=False, host=FLASK_HOST, port=FLASK_PORT, use_reloader=False, threaded=True)


if __name__ == "__main__":
    parking_app = ParkingApp(start_camera=True)
    parking_app.run()
