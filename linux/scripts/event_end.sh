#!/bin/bash
# SEND_CLIP=1 : photo + short clip on Telegram    SEND_CLIP=0 : photo only
SEND_CLIP=1
[ "$SEND_CLIP" = "1" ] && /usr/local/bin/notify_video.sh "$1"
exec /usr/local/bin/compress_archive.sh "$1"
