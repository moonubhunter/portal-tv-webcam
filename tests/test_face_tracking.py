import importlib.util
import pathlib
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import urlopen

import cv2
import numpy as np


MODULE_PATH = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "face_tracking.py"
SPEC = importlib.util.spec_from_file_location("face_tracking", MODULE_PATH)
tracking = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tracking)


class FakeCascade:
    def __init__(self, faces):
        self.faces = faces

    def detectMultiScale(self, *_args, **_kwargs):
        return self.faces


class FaceTrackingTests(unittest.TestCase):
    def test_crop_stays_in_bounds_at_edges(self):
        self.assertEqual((0, 0, 640, 360), tracking.crop_rect(1280, 720, -50, -50, 640))
        self.assertEqual((640, 360, 1280, 720), tracking.crop_rect(1280, 720, 1300, 800, 640))

    def test_detected_face_moves_and_zooms_frame(self):
        tracker = tracking.FaceTracker("http://127.0.0.1:1/shot.jpg")
        tracker.cascade = FakeCascade([(40, 100, 50, 50)])
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        result = tracker.process(frame, now=10)
        self.assertEqual((720, 1280, 3), result.shape)
        self.assertLess(tracker.center[0], 640)
        self.assertLess(tracker.crop_width, 1280)
        tracker.cascade = FakeCascade([])
        for i in range(36):
            tracker.process(frame, now=14 + i)
        self.assertGreater(tracker.crop_width, 1000)

    def test_http_endpoint_returns_jpeg_and_503_before_first_frame(self):
        tracker = tracking.FaceTracker("http://127.0.0.1:1/shot.jpg")
        server = ThreadingHTTPServer(("127.0.0.1", 0), tracking.handler_for(tracker))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/shot.jpg"
        try:
            with self.assertRaises(HTTPError) as error:
                urlopen(url)
            self.assertEqual(503, error.exception.code)
            ok, encoded = cv2.imencode(".jpg", np.zeros((24, 32, 3), dtype=np.uint8))
            self.assertTrue(ok)
            with tracker.lock:
                tracker.latest = encoded.tobytes()
            with urlopen(url + "?t=1") as response:
                self.assertEqual("image/jpeg", response.headers.get_content_type())
                self.assertEqual("*", response.headers["Access-Control-Allow-Origin"])
                self.assertEqual((24, 32, 3), cv2.imdecode(
                    np.frombuffer(response.read(), dtype=np.uint8), cv2.IMREAD_COLOR
                ).shape)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
