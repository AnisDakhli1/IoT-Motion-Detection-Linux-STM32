#!/usr/bin/env python3
# camera_streamer_linux.py
# Streams the camwatch live view to the STM32 LCD over UDP (RGB565, 480x272).
#
# The camera itself is owned by camwatch.service (detect.py), and a device can be
# opened by ONE process only. So this script does NOT open /dev/video0: it reads
# the MJPEG stream that detect.py already publishes on 127.0.0.1:8090.
#
# Install : sudo apt install python3-opencv python3-numpy
# Run     : python3 camera_streamer_linux.py
import os, socket, struct, threading, time
import cv2, numpy as np

BOARD_IP, PORT = "192.168.0.10", 5000     # the board's IP (main.h of the example)
STREAM_URL = os.environ.get("CAM_URL", "http://127.0.0.1:8090/stream.mjpg")
W, H, CHUNK = 480, 272, 1024
N = W * H * 2 // CHUNK                    # 255 packets per frame
MAX_FPS = 20
MIRROR  = False                           # surveillance view: no mirror (True = selfie)
FILL    = True                            # True: crop to fill the screen, False: black bars
PREVIEW = os.environ.get("CAM_PREVIEW") == "1"


class Camera:
    """Reads the MJPEG stream in a thread and keeps only the NEWEST frame.
    Reconnects by itself if camwatch restarts."""
    def __init__(self):
        self.lock = threading.Lock()
        self.frame, self.stamp, self.running = None, 0, True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        cap = None
        while self.running:
            if cap is None or not cap.isOpened():
                cap = cv2.VideoCapture(STREAM_URL)
                if not cap.isOpened():
                    print("Stream not available, retrying...")
                    time.sleep(1)
                    continue
                print("Connected to", STREAM_URL)
            ok, f = cap.read()
            if not ok:
                cap.release()
                cap = None
                time.sleep(1)
                continue
            with self.lock:
                self.frame, self.stamp = f, self.stamp + 1
        if cap is not None:
            cap.release()

    def latest(self):
        with self.lock:
            return self.frame, self.stamp

    def close(self):
        self.running = False


def fit(frame):
    h, w = frame.shape[:2]
    if FILL:                                           # scale up, then crop the centre
        s = max(W / w, H / h)
        img = cv2.resize(frame, (max(W, round(w * s)), max(H, round(h * s))),
                         interpolation=cv2.INTER_AREA)
        x0, y0 = (img.shape[1] - W) // 2, (img.shape[0] - H) // 2
        return img[y0:y0 + H, x0:x0 + W]
    s = min(W / w, H / h)                              # letterbox
    nw, nh = int(w * s), int(h * s)
    small = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
    canvas = np.zeros((H, W, 3), np.uint8)
    x0, y0 = (W - nw) // 2, (H - nh) // 2
    canvas[y0:y0 + nh, x0:x0 + nw] = small
    return canvas


def to_rgb565(img):
    b, g, r = [img[:, :, i].astype(np.uint16) for i in range(3)]   # OpenCV = BGR
    return (((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)).astype("<u2").tobytes()


def main():
    cam = Camera()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
    dst = (BOARD_IP, PORT)

    period = 1.0 / MAX_FPS
    fid, last_stamp, sent = 0, -1, 0
    next_t, t_stat = time.perf_counter(), time.time()
    print("Streaming to %s ... Ctrl+C to stop%s"
          % (BOARD_IP, " (q or Esc in the preview)" if PREVIEW else ""))

    try:
        while True:
            frame, stamp = cam.latest()
            if frame is None or stamp == last_stamp:   # no new image yet
                time.sleep(0.002)
                continue
            last_stamp = stamp

            if MIRROR:
                frame = cv2.flip(frame, 1)
            img = fit(frame)
            data = to_rgb565(img)

            try:
                for i in range(N):
                    sock.sendto(struct.pack("<HH", fid, i) + data[i * CHUNK:(i + 1) * CHUNK], dst)
                    if i % 16 == 15:
                        time.sleep(0.0003)             # don't flood the board
            except OSError as e:                       # e.g. network unreachable
                print("Send error:", e)
                time.sleep(1)
                continue
            fid = (fid + 1) & 0xFFFF
            sent += 1

            if PREVIEW:
                cv2.imshow("sent to STM32", img)
                if cv2.waitKey(1) & 0xFF in (27, ord('q')):
                    break

            next_t += period                           # cap the frame rate
            delay = next_t - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            else:
                next_t = time.perf_counter()           # late: don't try to catch up

            if time.time() - t_stat >= 1.0:
                print("%d fps" % sent, flush=True)
                sent, t_stat = 0, time.time()
    except KeyboardInterrupt:
        pass
    finally:
        cam.close()
        if PREVIEW:
            cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
