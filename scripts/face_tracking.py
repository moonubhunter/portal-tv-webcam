"""Optional local face tracking relay for PortalCam's JPEG endpoint.

The relay binds to loopback only. OpenCV's bundled Haar cascade detects faces;
the largest visible face is framed with a smoothed digital crop. No video is
sent to a cloud service.
"""

import argparse
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError
from urllib.request import urlopen

import cv2
import numpy as np


LOG = logging.getLogger("portalcam.tracking")


def crop_rect(width, height, center_x, center_y, crop_width):
    """Return an in-bounds 16:9 crop, using the input aspect ratio."""
    crop_width = max(1, min(width, int(round(crop_width))))
    crop_height = max(1, min(height, int(round(crop_width * height / width))))
    left = max(0, min(width - crop_width, int(round(center_x - crop_width / 2))))
    top = max(0, min(height - crop_height, int(round(center_y - crop_height / 2))))
    return left, top, left + crop_width, top + crop_height


class FaceTracker:
    def __init__(self, source, zoom_limit=1.8):
        self.source = source
        self.zoom_limit = zoom_limit
        self.cascade = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )
        if self.cascade.empty():
            raise RuntimeError("OpenCV face cascade could not be loaded")
        self.center = None
        self.crop_width = None
        self.last_face = 0.0
        self.frame_count = 0
        self.latest = None
        self.lock = threading.Lock()

    def process(self, frame, now=None):
        now = time.monotonic() if now is None else now
        height, width = frame.shape[:2]
        self.frame_count += 1
        faces = []
        if self.frame_count % 3 == 1:
            scale = min(1.0, 640 / width)
            small = cv2.resize(frame, None, fx=scale, fy=scale)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            faces = self.cascade.detectMultiScale(
                gray, scaleFactor=1.12, minNeighbors=5, minSize=(25, 25)
            )
            if len(faces):
                x, y, face_w, face_h = max(faces, key=lambda f: f[2] * f[3])
                face_x = (x + face_w / 2) / scale
                face_y = (y + face_h / 2) / scale
                target_width = max(width / self.zoom_limit, min(width, face_w / scale / 0.18))
                target_center = (face_x, face_y + target_width * height / width * 0.12)
                self.last_face = now
            else:
                target_width = width if now - self.last_face > 3 else self.crop_width or width
                target_center = (width / 2, height / 2) if now - self.last_face > 3 else self.center or (width / 2, height / 2)
        else:
            target_width = self.crop_width or width
            target_center = self.center or (width / 2, height / 2)

        if self.center is None:
            self.center = target_center
            self.crop_width = target_width
        else:
            self.center = tuple(a + 0.18 * (b - a) for a, b in zip(self.center, target_center))
            self.crop_width += 0.08 * (target_width - self.crop_width)

        x1, y1, x2, y2 = crop_rect(width, height, *self.center, self.crop_width)
        cropped = frame[y1:y2, x1:x2]
        return cv2.resize(cropped, (width, height), interpolation=cv2.INTER_LINEAR)

    def run(self):
        while True:
            started = time.monotonic()
            try:
                with urlopen(self.source, timeout=2) as response:
                    if response.headers.get_content_type() != "image/jpeg":
                        raise ValueError("source did not return a JPEG")
                    data = response.read(2_000_001)
                if len(data) > 2_000_000:
                    raise ValueError("source frame exceeds 2 MB")
                frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
                if frame is None:
                    raise ValueError("source returned an invalid JPEG")
                ok, encoded = cv2.imencode(".jpg", self.process(frame), [cv2.IMWRITE_JPEG_QUALITY, 82])
                if not ok:
                    raise ValueError("could not encode tracked frame")
                with self.lock:
                    self.latest = encoded.tobytes()
            except (URLError, TimeoutError, ValueError, OSError, cv2.error) as exc:
                LOG.warning("Waiting for PortalCam: %s", exc)
                with self.lock:
                    self.latest = None
                time.sleep(0.5)
            else:
                time.sleep(max(0, 1 / 30 - (time.monotonic() - started)))


def handler_for(tracker):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.split("?", 1)[0] != "/shot.jpg":
                self.send_error(404)
                return
            with tracker.lock:
                image = tracker.latest
            if image is None:
                self.send_error(503, "Waiting for PortalCam")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(image)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(image)

        def log_message(self, format, *args):
            pass  # Avoid one log line for every frame OBS requests.

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Track a face in PortalCam's PC webcam feed")
    parser.add_argument("--source", default="http://127.0.0.1:8088/shot.jpg")
    parser.add_argument("--port", type=int, default=8089)
    parser.add_argument("--max-zoom", type=float, default=1.8)
    args = parser.parse_args()
    if not 1 <= args.max_zoom <= 3:
        parser.error("--max-zoom must be between 1 and 3")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    tracker = FaceTracker(args.source, args.max_zoom)
    threading.Thread(target=tracker.run, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(tracker))
    LOG.info("Tracked feed: http://127.0.0.1:%s/shot.jpg", args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
