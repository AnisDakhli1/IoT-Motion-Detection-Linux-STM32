#!/usr/bin/env python3
"""camwatch - OpenCV motion detection daemon (detect, record, alert, archive)."""
import collections, glob, logging, os, signal, subprocess, sys, time
from datetime import datetime
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import cv2
import socket, struct
import numpy as np

DEVICE      = os.environ.get("CAM_DEVICE", "/dev/video0")
FPS         = 15
MIN_AREA    = 1500    # total moving area (px) that counts as motion
MIN_CONTOUR = 300     # ignore blobs smaller than this (noise)
MIN_FRAMES  = 2       # consecutive frames with motion to start an event
EVENT_GAP   = 10      # seconds without motion before the event ends
PRE_SECONDS = 3       # pre-capture buffer
MAX_EVENT   = 60      # max length of one recording (seconds)
ALERT_INTERVAL = 5      # seconds between two Telegram photos
WARMUP      = 30      # frames used to learn the background
OUT_DIR     = "/var/lib/motion/recordings"
ALERT       = "/usr/local/bin/alert.sh"
ARCHIVE     = "/usr/local/bin/compress_archive.sh"
EVENT_END   = "/usr/local/bin/event_end.sh"

# --- LCD stream to the STM32F746G-DISCO (UDP) ---
LCD_ENABLED      = True
LCD_IP, LCD_PORT = "192.168.50.10", 5000
LCD_MAX_FPS      = 15
LCD_FILL         = False    # False: whole scene with black bars, True: crop to fill
LCD_ONLY_MOTION  = False    # True: send only while motion/recording
LCD_BOXES        = False    # True: draw boxes around moving objects
LCD_W, LCD_H, LCD_CHUNK = 480, 272, 1024
LCD_NCHUNK = LCD_W * LCD_H * 2 // LCD_CHUNK   # 255 packets per frame

logging.basicConfig(stream=sys.stdout, level=logging.INFO,
                    format="%(levelname)s %(message)s")
log = logging.getLogger("camwatch")

stop = False
children = []

def on_signal(signum, frame):
    global stop
    stop = True

def spawn(cmd):
    children.append(subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL))

def reap():
    children[:] = [c for c in children if c.poll() is None]

def archive(path):
    spawn(["nice", "-n", "10", ARCHIVE, path])

def recover_orphans():
    """Archive recordings left by a crash or a kill -9."""
    for f in glob.glob(os.path.join(OUT_DIR, "*.avi")):
        if time.time() - os.path.getmtime(f) > 30:
            log.warning("Recovering orphan recording %s", f)
            archive(f)

def open_writer(stamp, w, h):
    path = os.path.join(OUT_DIR, stamp.strftime("%Y%m%d-%H%M%S") + "-cam0.avi")
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), FPS, (w, h))
    if not writer.isOpened():
        raise RuntimeError("cannot open VideoWriter for " + path)
    return writer, path

STREAM_PORT = 8090
FONT = cv2.FONT_HERSHEY_SIMPLEX

class LcdStream:
    """Sends the annotated camera view to the STM32 LCD (UDP, RGB565 chunks)."""

    def __init__(self, ip, port):
        self.dst = (ip, port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        self.cond = threading.Condition()
        self.pending = None
        self.running = True
        self.fid = 0
        self.last_warn = 0.0
        self.log = logging.getLogger("camwatch.lcd")
        threading.Thread(target=self._worker, daemon=True).start()

    def publish(self, frame, boxes, moving, recording):
        """Called from the detection loop: cheap, never blocks."""
        if LCD_ONLY_MOTION and not (moving or recording):
            return
        with self.cond:
            self.pending = (frame.copy(), list(boxes), moving, recording)
            self.cond.notify()

    def close(self):
        self.running = False
        with self.cond:
            self.cond.notify()

    def _render(self, view, boxes, moving, recording):
        hh, ww = view.shape[:2]
        if LCD_BOXES:
            for (x, y, w, h) in boxes:
                cv2.rectangle(view, (x, y), (x + w, y + h), (0, 255, 0), 3)
        if moving:
            cv2.rectangle(view, (0, 0), (ww - 1, hh - 1), (0, 0, 255), 8)
            cv2.putText(view, "MOTION", (16, 44), cv2.FONT_HERSHEY_SIMPLEX,
                        1.3, (0, 0, 255), 3, cv2.LINE_AA)
        if recording:
            cv2.circle(view, (ww - 40, 36), 12, (0, 0, 255), -1)
            cv2.putText(view, "REC", (ww - 130, 46), cv2.FONT_HERSHEY_SIMPLEX,
                        1.1, (0, 0, 255), 3, cv2.LINE_AA)

        if LCD_FILL:
            s = max(LCD_W / ww, LCD_H / hh)
            img = cv2.resize(view, (max(LCD_W, round(ww * s)), max(LCD_H, round(hh * s))),
                             interpolation=cv2.INTER_AREA)
            x0, y0 = (img.shape[1] - LCD_W) // 2, (img.shape[0] - LCD_H) // 2
            img = img[y0:y0 + LCD_H, x0:x0 + LCD_W]
        else:
            s = min(LCD_W / ww, LCD_H / hh)
            nw, nh = int(ww * s), int(hh * s)
            small = cv2.resize(view, (nw, nh), interpolation=cv2.INTER_AREA)
            img = np.zeros((LCD_H, LCD_W, 3), np.uint8)
            x0, y0 = (LCD_W - nw) // 2, (LCD_H - nh) // 2
            img[y0:y0 + nh, x0:x0 + nw] = small

        b, g, r = [img[:, :, i].astype(np.uint16) for i in range(3)]
        return (((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)).astype("<u2").tobytes()

    def _send(self, data):
        for i in range(LCD_NCHUNK):
            self.sock.sendto(struct.pack("<HH", self.fid, i)
                             + data[i * LCD_CHUNK:(i + 1) * LCD_CHUNK], self.dst)
            if i % 16 == 15:
                time.sleep(0.0003)
        self.fid = (self.fid + 1) & 0xFFFF

    def _worker(self):
        period = 1.0 / LCD_MAX_FPS
        next_t = time.monotonic()
        while self.running:
            with self.cond:
                while self.pending is None and self.running:
                    self.cond.wait(timeout=1)
                item, self.pending = self.pending, None
            if item is None:
                continue
            try:
                self._send(self._render(*item))
            except OSError as e:
                if time.monotonic() - self.last_warn > 30:
                    self.log.warning("LCD stream: %s", e)
                    self.last_warn = time.monotonic()
            next_t += period
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_t = time.monotonic()


class Streamer:
    """Serves the latest frame as MJPEG on localhost. Encodes only if someone watches."""
    def __init__(self, port):
        self.cond = threading.Condition()
        self.jpeg = None
        self.clients = 0
        me = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                if self.path != "/stream.mjpg":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                with me.cond:
                    me.clients += 1
                try:
                    while True:
                        with me.cond:
                            me.cond.wait(timeout=2)
                            jpg = me.jpeg
                        if jpg is None:
                            continue
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpg) + jpg + b"\r\n")
                except OSError:
                    pass
                finally:
                    with me.cond:
                        me.clients -= 1

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def publish(self, frame, recording):
        if not self.clients:
            return
        view = frame.copy()
        if recording:
            w = view.shape[1]
            cv2.circle(view, (w - 25, 20), 8, (0, 0, 255), -1)
            cv2.putText(view, "REC", (w - 75, 26), FONT, 0.6, (0, 0, 255), 2)
        ok, buf = cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, 70])
        if ok:
            with self.cond:
                self.jpeg = buf.tobytes()
                self.cond.notify_all()

def start_stream():
    try:
        st = Streamer(STREAM_PORT)
        log.info("Live view on http://127.0.0.1:%d/stream.mjpg", STREAM_PORT)
        return st
    except OSError as e:
        log.warning("Live view disabled: %s", e)
        return None

def main():
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    os.makedirs(OUT_DIR, exist_ok=True)
    recover_orphans()
    
    cap = cv2.VideoCapture(DEVICE, cv2.CAP_V4L2)
    if not cap.isOpened():
        log.error("Cannot open %s (permissions? device busy?)", DEVICE)
        return 2
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    cap.set(cv2.CAP_PROP_FPS, FPS)
    log.info("Camera %s opened, learning background...", DEVICE)
    streamer = start_stream()
    lcd = LcdStream(LCD_IP, LCD_PORT) if LCD_ENABLED else None
    boxes, moving = [], False
    last_alert = 0.0

    bg = cv2.createBackgroundSubtractorMOG2(history=500, varThreshold=32,
                                            detectShadows=True)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    prebuf = collections.deque(maxlen=PRE_SECONDS * FPS)
    writer = path = None
    ev_start = last_motion = last_t = 0.0
    streak = frames = fails = 0
    ret = 0

    while not stop:
        reap()
        ok, frame = cap.read()
        if not ok:
            fails += 1
            if fails > 50:
                log.error("Camera stopped delivering frames, exiting")
                ret = 3
                break
            time.sleep(0.1)
            continue
        fails = 0

        now = time.time()
        if now - last_t < 1.0 / FPS:        # throttle to FPS
            continue
        last_t = now
        frames += 1
        h, w = frame.shape[:2]

        mask = bg.apply(cv2.GaussianBlur(frame, (21, 21), 0))
        if frames <= WARMUP:
            continue
        _, mask = cv2.threshold(mask, 200, 255, cv2.THRESH_BINARY)  # drop shadows
        mask = cv2.dilate(mask, kernel, iterations=2)
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        area = 0.0
        boxes = []
        for c in cnts:
            a = cv2.contourArea(c)
            if a >= MIN_CONTOUR:
                area += a
                boxes.append(cv2.boundingRect(c))

        moving = area >= MIN_AREA
        streak = streak + 1 if moving else 0
        stamp = datetime.now()
        cv2.putText(frame, stamp.strftime("%Y-%m-%d %H:%M:%S"), (10, h - 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)

        if streamer is not None:
            streamer.publish(frame, writer is not None)
            if lcd:
                lcd.publish(frame, boxes, moving, writer is not None)

        if writer is None:
            prebuf.append(frame)
            if streak >= MIN_FRAMES:
                writer, path = open_writer(stamp, w, h)
                for f in prebuf:
                    writer.write(f)
                prebuf.clear()
                cv2.imwrite(path[:-4] + ".jpg", frame)
                ev_start = last_motion = now
                if now - last_alert >= ALERT_INTERVAL:
                    spawn([ALERT, path[:-4] + ".jpg"])
                    last_alert = now
                log.info("Event start (area=%d) -> %s", area, path)
        else:
            writer.write(frame)
            if moving:
                last_motion = now
                if now - last_alert >= ALERT_INTERVAL:
                    snap = path[:-4] + "-" + time.strftime("%H%M%S") + ".jpg"
                    cv2.imwrite(snap, frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
                    spawn([ALERT, snap])
                    last_alert = now
            if now - last_motion >= EVENT_GAP or now - ev_start >= MAX_EVENT:
                writer.release()
                log.info("Event end -> archiving %s", path)
                spawn(["nice", "-n", "10", EVENT_END, path])
                writer = None

    cap.release()
    if lcd:
        lcd.close()
    if writer is not None:
        writer.release()
        log.info("Shutdown: archiving %s", path)
        archive(path)
    for c in children:                      # let compressions finish
        try:
            c.wait(timeout=60)
        except subprocess.TimeoutExpired:
            pass
    log.info("camwatch stopped")
    return ret

if __name__ == "__main__":
    sys.exit(main())
