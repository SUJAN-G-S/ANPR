import os
import re
import shutil
import sys
import threading
import time
import types
from typing import Any, Callable, Dict, Optional, Tuple

import cv2
import numpy as np
from PIL import Image
from ultralytics import YOLO

from config import (
    CAMERA_INDEX,
    VIDEO_FALLBACK_PATH,
    YOLO_FALLBACK_MODEL_PATH,
    YOLO_MODEL_PATH,
)


def _ensure_skimage_shim() -> None:
    """Provide a minimal skimage.io shim so EasyOCR runs cleanly on Python 3.15+ without scikit-image."""
    if "skimage" in sys.modules:
        return
    try:
        import skimage.io  # noqa: F401
    except ImportError:
        skimage_mod = types.ModuleType("skimage")
        skimage_io = types.ModuleType("skimage.io")
        skimage_io.imread = lambda f, *a, **kw: np.array(Image.open(f))
        skimage_mod.io = skimage_io
        sys.modules["skimage"] = skimage_mod
        sys.modules["skimage.io"] = skimage_io


def _clean_plate_text(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", raw.upper())


def _is_valid_plate(plate: str) -> bool:
    if not (6 <= len(plate) <= 12):
        return False
    if "HTTP" in plate or "LOCALHOST" in plate:
        return False
    has_alpha = any(c.isalpha() for c in plate)
    has_digit = any(c.isdigit() for c in plate)
    return has_alpha and has_digit


class OCREngine:
    """Uses Tesseract if installed on the system, otherwise defaults to EasyOCR."""

    def __init__(self) -> None:
        self.engine_name = "EasyOCR"
        self._tesseract_cmd = None
        self._easyocr_reader = None
        self._init_ocr()

    def _init_ocr(self) -> None:
        tess_path = shutil.which("tesseract")
        if not tess_path:
            default_win_path = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
            if os.path.exists(default_win_path):
                tess_path = default_win_path

        if tess_path:
            try:
                import pytesseract

                pytesseract.pytesseract.tesseract_cmd = tess_path
                self._tesseract_cmd = pytesseract
                self.engine_name = "Tesseract"
                print(f"[OCR] Using Tesseract at {tess_path}")
                return
            except Exception as exc:
                print(f"[OCR] Tesseract init failed ({exc}), falling back to EasyOCR.")

        _ensure_skimage_shim()
        import easyocr

        self._easyocr_reader = easyocr.Reader(["en"], gpu=False, verbose=False)
        self.engine_name = "EasyOCR"
        print("[OCR] Tesseract not found. Defaulting to EasyOCR.")

    def read_plate(self, plate_crop: np.ndarray) -> Tuple[str, float]:
        if plate_crop is None or plate_crop.size == 0:
            return "", 0.0

        # Upscale small crops for better OCR accuracy
        h, w = plate_crop.shape[:2]
        if w < 220:
            scale = 220.0 / max(1, w)
            plate_crop = cv2.resize(plate_crop, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_CUBIC)

        if self.engine_name == "Tesseract" and self._tesseract_cmd is not None:
            gray = cv2.cvtColor(plate_crop, cv2.COLOR_BGR2GRAY)
            gray = cv2.bilateralFilter(gray, 11, 17, 17)
            cfg = "--psm 7 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
            raw = self._tesseract_cmd.image_to_string(gray, config=cfg)
            cleaned = _clean_plate_text(raw)
            if len(cleaned) >= 4:
                return cleaned, 0.85
            return "", 0.0

        if self._easyocr_reader is not None:
            results = self._easyocr_reader.readtext(plate_crop)
            best_text = ""
            best_conf = 0.0
            for _, text, conf in results:
                cleaned = _clean_plate_text(text)
                if _is_valid_plate(cleaned) and float(conf) >= best_conf:
                    best_text = cleaned
                    best_conf = float(conf)

            # Retry with contrast-enhanced grayscale if raw crop yielded nothing
            if not best_text:
                gray = cv2.cvtColor(plate_crop, cv2.COLOR_BGR2GRAY)
                clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
                enhanced = clahe.apply(gray)
                results2 = self._easyocr_reader.readtext(enhanced)
                for _, text, conf in results2:
                    cleaned = _clean_plate_text(text)
                    if _is_valid_plate(cleaned) and float(conf) >= best_conf:
                        best_text = cleaned
                        best_conf = float(conf)

            return best_text, round(best_conf, 2)

        return "", 0.0


class ANPREngine:
    """Background webcam/video ANPR pipeline using YOLO + EasyOCR/Tesseract."""

    def __init__(self, on_plate_detected: Optional[Callable[[str, float], None]] = None) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self.on_plate_detected = on_plate_detected
        self.auto_register = True
        self._recent_auto_plates: Dict[str, float] = {}

        model_path = YOLO_MODEL_PATH if os.path.exists(YOLO_MODEL_PATH) else YOLO_FALLBACK_MODEL_PATH
        print(f"[YOLO] Loading model from {model_path}")
        self.model = YOLO(model_path)
        self.ocr = OCREngine()

        self.camera_source = "Webcam"
        self.camera_ok = False
        self._latest_jpeg: Optional[bytes] = None
        self._latest_detection: Dict[str, Any] = {
            "plate": "",
            "confidence": 0.0,
            "bbox": None,
            "updated_at": None,
            "ocr_engine": self.ocr.engine_name,
            "camera_source": self.camera_source,
            "camera_ok": False,
        }

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _open_capture(self) -> Optional[cv2.VideoCapture]:
        # Try webcam first (DirectShow on Windows avoids slow/hanging MSMF init)
        cap = cv2.VideoCapture(CAMERA_INDEX, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(CAMERA_INDEX)
        if cap.isOpened():
            ret, _ = cap.read()
            if ret:
                self.camera_source = f"Webcam (Index {CAMERA_INDEX})"
                self.camera_ok = True
                print(f"[Camera] Connected to {self.camera_source}")
                return cap
        cap.release()

        if os.path.exists(VIDEO_FALLBACK_PATH):
            cap = cv2.VideoCapture(VIDEO_FALLBACK_PATH)
            if cap.isOpened():
                self.camera_source = "Demo Video Fallback"
                self.camera_ok = True
                print(f"[Camera] Webcam unavailable; using {VIDEO_FALLBACK_PATH}")
                return cap
            cap.release()

        self.camera_source = "No Camera"
        self.camera_ok = False
        return None

    def _capture_loop(self) -> None:
        cap = self._open_capture()
        frame_idx = 0
        last_bbox = None
        last_plate = ""
        last_conf = 0.0
        last_seen_ts = 0.0

        while self._running:
            if cap is None:
                # Render a placeholder frame
                frame = np.zeros((480, 640, 3), dtype=np.uint8)
                cv2.putText(frame, "Webcam Not Detected", (150, 220), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 180, 255), 2)
                cv2.putText(frame, "Use 'E' / 'X' Local Testing Mode", (105, 265), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (200, 200, 200), 2)
                ok, buf = cv2.imencode(".jpg", frame)
                if ok:
                    with self._lock:
                        self._latest_jpeg = buf.tobytes()
                        self._latest_detection["camera_ok"] = False
                        self._latest_detection["camera_source"] = self.camera_source
                time.sleep(0.25)
                continue

            ret, frame = cap.read()
            if not ret:
                if "Video" in self.camera_source:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    continue
                time.sleep(0.05)
                continue

            frame_idx += 1
            annotated = frame.copy()

            # Run YOLO detection every 2 frames to keep stream responsive on CPU
            if frame_idx % 2 == 0:
                try:
                    results = self.model.predict(frame, conf=0.25, verbose=False)
                    best_box = None
                    best_det_conf = 0.0
                    for r in results:
                        if r.boxes is None:
                            continue
                        for box in r.boxes:
                            c = float(box.conf[0])
                            if c > best_det_conf:
                                best_det_conf = c
                                x1, y1, x2, y2 = map(int, box.xyxy[0].tolist())
                                best_box = (x1, y1, x2, y2)

                    if best_box is not None:
                        x1, y1, x2, y2 = best_box
                        h, w = frame.shape[:2]
                        x1, y1 = max(0, x1), max(0, y1)
                        x2, y2 = min(w, x2), min(h, y2)
                        last_bbox = (x1, y1, x2, y2)
                        last_seen_ts = time.time()

                        # Run OCR every 4 frames when a plate is detected
                        if frame_idx % 4 == 0 and (x2 - x1) > 20 and (y2 - y1) > 10:
                            crop = frame[y1:y2, x1:x2]
                            text, ocr_conf = self.ocr.read_plate(crop)
                            if text:
                                last_plate = text
                                last_conf = round(max(ocr_conf, best_det_conf), 2)
                                with self._lock:
                                    self._latest_detection.update(
                                        {
                                            "plate": last_plate,
                                            "confidence": last_conf,
                                            "bbox": list(last_bbox),
                                            "updated_at": time.strftime("%H:%M:%S"),
                                            "ocr_engine": self.ocr.engine_name,
                                            "camera_source": self.camera_source,
                                            "camera_ok": True,
                                        }
                                    )
                                if self.auto_register and self.on_plate_detected and _is_valid_plate(last_plate):
                                    now_ts = time.time()
                                    prev_ts = self._recent_auto_plates.get(last_plate, 0.0)
                                    if now_ts - prev_ts > 15.0:
                                        self._recent_auto_plates[last_plate] = now_ts
                                        try:
                                            self.on_plate_detected(last_plate, last_conf)
                                        except Exception as cb_exc:
                                            print(f"[ANPR] Auto-register callback error: {cb_exc}")
                    elif time.time() - last_seen_ts > 3.0:
                        last_bbox = None
                except Exception as exc:
                    print(f"[ANPR] Detection error: {exc}")

            # Draw bounding box and label if active
            if last_bbox is not None:
                x1, y1, x2, y2 = last_bbox
                cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 230, 118), 3)
                label = f"{last_plate or 'Plate Detected'} ({int(last_conf * 100)}%)"
                (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.7, 2)
                ty = max(th + 10, y1 - 8)
                cv2.rectangle(annotated, (x1, ty - th - 10), (x1 + tw + 12, ty + 4), (0, 230, 118), -1)
                cv2.putText(annotated, label, (x1 + 6, ty - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (10, 20, 15), 2)

            # Status overlay
            cv2.putText(
                annotated,
                f"ANPR Live | {self.ocr.engine_name} | {self.camera_source}",
                (12, 28),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (255, 255, 255),
                2,
            )

            ok, buf = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            if ok:
                with self._lock:
                    self._latest_jpeg = buf.tobytes()
                    self._latest_detection["camera_ok"] = self.camera_ok
                    self._latest_detection["camera_source"] = self.camera_source

            time.sleep(0.03)

        if cap is not None:
            cap.release()

    def get_latest_detection(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._latest_detection)

    def generate_mjpeg_frames(self):
        while True:
            with self._lock:
                frame_bytes = self._latest_jpeg
            if frame_bytes is not None:
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n" + frame_bytes + b"\r\n"
                )
            time.sleep(0.04)
