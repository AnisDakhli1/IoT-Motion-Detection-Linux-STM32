#!/bin/bash
source /etc/motion/telegram.env
SRC="$1"
[ -f "$SRC" ] || exit 1
CLIP=$(mktemp /tmp/clip.XXXXXX.mp4)
trap 'rm -f "$CLIP"' EXIT

# Short, light H.264 clip (first 20 s, 480 px wide) for Telegram
if ! ffmpeg -loglevel error -y -i "$SRC" -t 6 -vf scale=360:-2,fps=10 \
     -c:v libx264 -preset veryfast -crf 32 -pix_fmt yuv420p \
     -movflags +faststart -an "$CLIP"; then
    logger -t motion-alert "Echec creation clip Telegram : $SRC"
    exit 1
fi

curl -sf -m 120 "https://api.telegram.org/bot${TOKEN}/sendVideo" \
     -F chat_id="$CHAT_ID" -F supports_streaming=true \
     --form-string caption="Video de l'evenement $(basename "${SRC%.*}")" \
     -F video=@"$CLIP" >/dev/null \
  && logger -t motion-alert "Video envoyee ($(du -h "$CLIP" | cut -f1))" \
  || logger -t motion-alert "Echec envoi video Telegram"
