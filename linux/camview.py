#!/usr/bin/env python3
"""camview - surveillance popup: shows the live stream of camwatch."""
import cv2, numpy as np

URL = "http://127.0.0.1:8090/stream.mjpg"
WIN = "SURVEILLANCE - Camera 1  (q: quit, f: fullscreen)"

def waiting_frame(text):
    img = np.zeros((480, 640, 3), np.uint8)
    cv2.putText(img, text, (150, 245), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
    return img

cv2.namedWindow(WIN, cv2.WINDOW_NORMAL)
cv2.resizeWindow(WIN, 800, 600)
try:
    cv2.setWindowProperty(WIN, cv2.WND_PROP_TOPMOST, 1)
except cv2.error:
    pass

cap, full = None, False
while True:
    if cap is None or not cap.isOpened():
        cap = cv2.VideoCapture(URL)
        if not cap.isOpened():
            cv2.imshow(WIN, waiting_frame("NO SIGNAL - connecting..."))
            if cv2.waitKey(1000) & 0xFF in (27, ord("q")):
                break
            continue
    ok, frame = cap.read()
    if not ok:
        cap.release()
        cap = None
        continue
    cv2.imshow(WIN, frame)
    k = cv2.waitKey(1) & 0xFF
    if k in (27, ord("q")):
        break
    if k == ord("f"):
        full = not full
        cv2.setWindowProperty(WIN, cv2.WND_PROP_FULLSCREEN,
                              cv2.WINDOW_FULLSCREEN if full else cv2.WINDOW_NORMAL)
    if cv2.getWindowProperty(WIN, cv2.WND_PROP_VISIBLE) < 1:
        break

if cap is not None:
    cap.release()
cv2.destroyAllWindows()
