#!/bin/bash
ARCH=/var/lib/motion/archives
RETENTION=7
MAX_USE=85

find "$ARCH" -type f -name '*.mp4' -mtime +$RETENTION -delete
find "$ARCH" -mindepth 1 -type d -empty -delete
find /var/lib/motion/recordings -type f -mtime +1 -delete

while [ "$(df --output=pcent "$ARCH" | tail -1 | tr -dc '0-9')" -gt "$MAX_USE" ]; do
    OLDEST=$(find "$ARCH" -type f -name '*.mp4' -printf '%T+ %p\n' | sort | head -1 | cut -d' ' -f2-)
    [ -z "$OLDEST" ] && break
    rm -f "$OLDEST"
    logger -t motion-cleanup "Espace faible, supprime : $OLDEST"
done
