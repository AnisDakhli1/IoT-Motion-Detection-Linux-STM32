#!/bin/bash
source /etc/motion/telegram.env
PHOTO="$1"
MSG="ALERTE: mouvement detecte le $(date '+%d/%m/%Y a %H:%M:%S') sur $(hostname)"

LOCK=/tmp/motion_alert.lock
if [ -f "$LOCK" ] && [ $(( $(date +%s) - $(stat -c %Y "$LOCK") )) -lt 4 ]; then exit 0; fi
touch "$LOCK"

logger -t motion-alert "$MSG"
API="https://api.telegram.org/bot${TOKEN}"
if [ -f "$PHOTO" ]; then
    curl -sf -m 30 "$API/sendPhoto" -F chat_id="$CHAT_ID" \
         --form-string caption="$MSG" -F photo=@"$PHOTO" >/dev/null \
      || logger -t motion-alert "Echec envoi photo Telegram"
else
    curl -sf -m 10 "$API/sendMessage" -d chat_id="$CHAT_ID" \
         --data-urlencode text="$MSG" >/dev/null \
      || logger -t motion-alert "Echec envoi Telegram"
fi
