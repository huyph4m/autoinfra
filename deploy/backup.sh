#!/bin/sh
# Back up / restore the three stateful volumes of the compose deployment (task T58).
#   deploy/backup.sh backup  <archive.tar>   # stop the service first for a consistent copy
#   deploy/backup.sh restore <archive.tar>   # into fresh, empty volumes
# The archive contains databases (including the audit trail), knowledge blobs and engine state.
# Treat it as secret material (invariant 12): it holds password hashes and engine state.
set -eu
mode="${1:?usage: backup.sh backup|restore ARCHIVE}"
archive="${2:?usage: backup.sh backup|restore ARCHIVE}"
dir="$(cd "$(dirname "$archive")" && pwd)"; file="$(basename "$archive")"
project="${COMPOSE_PROJECT_NAME:-deploy}"
vols="-v ${project}_cyberrange-data:/data -v ${project}_cyberrange-knowledge:/knowledge -v ${project}_cyberrange-iac-state:/data/iac-state"
case "$mode" in
  backup)  docker run --rm $vols -v "$dir":/out alpine:3.20 tar -C / -cf "/out/$file" data knowledge ;;
  restore) docker run --rm $vols -v "$dir":/out alpine:3.20 sh -c "tar -C / -xf /out/$file && chown -R 10001:10001 /data /knowledge" ;;
  *) echo "unknown mode $mode" >&2; exit 2 ;;
esac
