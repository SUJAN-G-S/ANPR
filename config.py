import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Database configuration (MySQL primary, automatic SQLite fallback)
MYSQL_CONFIG = {
    "host": os.environ.get("MYSQL_HOST", "localhost"),
    "port": int(os.environ.get("MYSQL_PORT", "3306")),
    "user": os.environ.get("MYSQL_USER", "root"),
    "password": os.environ.get("MYSQL_PASSWORD", "system"),
    "database": os.environ.get("MYSQL_DATABASE", "carparking"),
    "connect_timeout": 2,
}

SQLITE_DB_PATH = os.path.join(BASE_DIR, "parking.db")

# YOLO & OCR configuration
YOLO_MODEL_PATH = os.path.join(BASE_DIR, "Models", "best0.1.pt")
YOLO_FALLBACK_MODEL_PATH = os.path.join(BASE_DIR, "Models", "best.pt")
VIDEO_FALLBACK_PATH = os.path.join(BASE_DIR, "Videos", "mycarplate.mp4")
RTO_DATA_PATH = os.path.join(BASE_DIR, "RTO", "API.json")
QR_OUTPUT_DIR = os.path.join(BASE_DIR, "QR")

# Camera configuration
CAMERA_INDEX = int(os.environ.get("CAMERA_INDEX", "0"))

# Parking pricing (INR)
HOURLY_RATE_INR = 30.0
MINIMUM_FEE_INR = 30.0
TOTAL_SLOTS = 15
DEFAULT_UPI_ID = "7676357835@ibl"

# Flask server
FLASK_HOST = os.environ.get("FLASK_HOST", "0.0.0.0")
FLASK_PORT = int(os.environ.get("FLASK_PORT", "5000"))
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", f"http://localhost:{FLASK_PORT}")
