#!/bin/bash
SRC="$1"
[ -f "$SRC" ] || exit 1
DEST=/var/lib/motion/archives/$(date +%F)
mkdir -p "$DEST"
BASE=$(basename "${SRC%.*}")
TMP="$DEST/.$BASE.part.mp4"

if ffmpeg -loglevel error -y -i "$SRC" \
     -c:v libx265 -crf 28 -preset fast -pix_fmt yuv420p -tag:v hvc1 \
     -x265-params log-level=error -an "$TMP" && mv "$TMP" "$DEST/$BASE.mp4"; then
    rm -f "$SRC"
    logger -t motion-archive "Archive : $DEST/$BASE.mp4"
else
    rm -f "$TMP"
    logger -t motion-archive "Echec compression : $SRC"
fi
