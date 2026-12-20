# AI Smart Parking Management System Using ANPR (Local Windows Edition)

An intelligent parking management system using **YOLOv8** (`Models/best0.1.pt`) for license plate detection, **EasyOCR / Tesseract** for Automatic Number Plate Recognition (ANPR), **MySQL with automatic SQLite fallback**, **QR code payment generation**, and a live **Flask** web dashboard.

---

## Key Features

- **Live Webcam ANPR**: Captures frames from your laptop webcam (`cv2.VideoCapture(0)`), detects number plates with bounding boxes and confidence scores, and extracts registration text.
- **Automatic OCR Selection**: Uses Tesseract if installed on Windows; otherwise automatically defaults to **EasyOCR**.
- **Automatic Database Fallback**: Connects to local MySQL (`carparking`) if available; otherwise automatically switches to **SQLite** (`parking.db`) and creates all tables + seed data on first run.
- **Local Testing Mode (`E` / `X`)**:
  - Press **`E`** on the dashboard to simulate vehicle **Entry** (saves vehicle number, entry timestamp, `Status = Active`).
  - Press **`X`** on the dashboard to simulate vehicle **Exit** (calculates parking duration and fee at **₹20/hour, minimum ₹20**).
- **QR Code Digital Payment**:
  - Generates a QR code pointing to `http://localhost:5000/pay/<vehicle_number>`.
  - Payment page shows vehicle number, entry time, exit time, duration, total amount due, and a **Mark as Paid** button.
  - Marking as paid updates the database to `Paid` and displays **Gate Open** on the dashboard.
- **Real-Time Dashboard**: Live video stream, bounding box + recognized plate + confidence score, Current Parking Sessions table, Paid Vehicles table, Total Revenue, and Currently Parked count.

---

## Setup & Installation (Windows)

```powershell
cd C:\Users\bdsk0\.gemini\antigravity\scratch\ai-smart-parking-anpr\AI-Smart-Parking-Management-System-Using-Automatic-Number-Plate-Recognition-ANPR--main

# 1. Create virtual environment (if not already created)
python -m venv venv

# 2. Activate virtual environment
.\venv\Scripts\Activate.ps1

# 3. Install dependencies
pip install -r requirements.txt
pip install --no-deps easyocr
```

> **Note for Python 3.15+**: `easyocr` is installed with `--no-deps` to avoid compiling `scikit-image`/`pyclipper` from source; `anpr_engine.py` includes a lightweight `skimage.io` shim backed by Pillow/NumPy.

---

## Running the Application

```powershell
.\venv\Scripts\python.exe run.py
```

Open your browser to:
- **Dashboard**: `http://localhost:5000`
- **Sample Payment Page**: `http://localhost:5000/pay/MH12AB1234`

---

## Database Schema

All tables are created automatically on first run in MySQL (or SQLite `parking.db` fallback):

- **`parking_sessions`**: `id`, `vehicle_number`, `entry_time`, `exit_time`, `duration_seconds`, `duration_text`, `amount_due`, `status` (`Active`, `Pending`, `Paid`), `slot_id`, `payment_time`, `confidence`, `created_at`
- **`slot`**: `slot_id`, `status` (`Empty`, `Occupied`) — seeded with 15 slots
- **`vehicle`**: `vehicle_id`, `owner_name`, `model`, `color`, `contact`, `address`
- **`bill`**: `bill_id`, `exit_id`, `total_amount`, `status`, `payment_time`, `vehicle_id`, `duration`, `entrytime`
- **`login`**: `loginid`, `password` — seeded with `admin` / `admin123`

---

## Optional Environment Variables

- `MYSQL_HOST` (default `localhost`), `MYSQL_PORT` (`3306`), `MYSQL_USER` (`root`), `MYSQL_PASSWORD` (`system`), `MYSQL_DATABASE` (`carparking`)
- `CAMERA_INDEX` (default `0`)
- `FLASK_PORT` (default `5000`)
