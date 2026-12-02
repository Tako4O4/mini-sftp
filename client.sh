#!/bin/sh
# Run the mini-sftp client and copy its downloads to ./downloads.
#
# Downloads are written to the named volume mini-sftp-downloads. While the client
# runs, this script checks the volume once a second and moves each finished file
# to ./downloads, then deletes it from the volume. Unfinished downloads (*.part)
# stay in the volume so they can resume. When the client exits, any leftovers
# are moved as well.
set -eu

cd "$(dirname "$0")"
# One container per run, so several clients can run in different terminals.
NAME=mini-sftp-client-$$
DEST=downloads
SRC=/downloads

is_running() {
    [ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null || true)" = true ]
}

# Copy one file (path relative to $SRC) to ./downloads, keeping its folder layout.
# If the name is already taken on the host, the copy gets a numbered suffix.
save_file() {
    rel="$1"
    target="$DEST/$rel"
    n=1
    while [ -e "$target" ]; do
        target="$DEST/$rel.$n"
        n=$((n + 1))
    done
    mkdir -p "$(dirname "$target")"
    docker cp "$NAME:$SRC/$rel" "$target" >/dev/null
}

# One pass while the container runs: copy each finished file, then delete it.
sync_once() {
    docker exec "$NAME" find "$SRC" -type f ! -name '*.part' 2>/dev/null |
        while IFS= read -r path; do
            rel="${path#"$SRC"/}"
            if save_file "$rel"; then
                docker exec "$NAME" rm -f -- "$path"
            fi
        done
}

# Runs in the background: sync every second while the client is running.
watch_downloads() {
    waited=0
    until is_running; do
        waited=$((waited + 1))
        [ "$waited" -lt 100 ] || return 0
        sleep 0.2
    done
    while is_running; do
        sync_once || true
        sleep 1
    done
}

# After the client exits: copy whatever is left, then clear it from the volume.
final_sync() {
    tmp="$(mktemp -d)"
    if docker cp "$NAME:$SRC/." "$tmp" >/dev/null 2>&1; then
        (cd "$tmp" && find . -type f ! -name '*.part') | while IFS= read -r path; do
            rel="${path#./}"
            save_file_from "$tmp/$rel" "$rel"
        done
        image="$(docker inspect -f '{{.Config.Image}}' "$NAME")"
        docker run --rm --volumes-from "$NAME" --entrypoint sh "$image" \
            -c "find $SRC -type f ! -name '*.part' -delete"
    fi
    rm -rf "$tmp"
}

save_file_from() {
    src="$1"
    rel="$2"
    target="$DEST/$rel"
    n=1
    while [ -e "$target" ]; do
        target="$DEST/$rel.$n"
        n=$((n + 1))
    done
    mkdir -p "$(dirname "$target")"
    mv "$src" "$target"
}

docker compose up -d --wait server >/dev/null
mkdir -p "$DEST"

watch_downloads &
watcher=$!

status=0
docker compose run --name "$NAME" client || status=$?

wait "$watcher" || true
final_sync
docker rm "$NAME" >/dev/null
exit "$status"
