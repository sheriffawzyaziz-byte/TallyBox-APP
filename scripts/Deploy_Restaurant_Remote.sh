#!/usr/bin/env bash
# Deploy_Restaurant_Remote.sh
# Runs ON THE STAGING VM. Started by Deploy_Restaurant.ps1 - do not run it by hand.
#
#   --mode update   New code only. Database and media are NOT touched
#                   (migrations still run when the web container starts).
#   --mode reset    New code + database and media restored from the demo snapshot.
#
# Safety net: before changing anything it takes a database dump (and, for reset,
# a media archive and the app files). If the new version does not come up locally,
# it restores the previous image, code and database automatically.
set -Eeuo pipefail
 
readonly HOME_DIR="${DEPLOY_HOME:-/home/it}"
readonly APP_DIR="$HOME_DIR/tallybox-review"
readonly ENV_FILE="$APP_DIR/.restaurant-review.env"
readonly DB_CONTAINER="tallybox-review-db-1"
readonly WEB_CONTAINER="tallybox-review-web-1"
readonly WORKER_CONTAINER="tallybox-review-kitchen-printer-worker-1"
readonly DB_NAME="tallybox_restaurant_review"
readonly DB_USER="tallybox_review"
readonly MEDIA_VOLUME="tallybox-review_restaurant_review_media"
readonly LOCAL_URL="${DEPLOY_LOCAL_URL:-http://127.0.0.1:8010}"
readonly PUBLIC_URL="${DEPLOY_PUBLIC_URL:-https://tallybox.goldenpyramidstravels.com}"
readonly READY_TIMEOUT_SECONDS="${DEPLOY_READY_TIMEOUT:-300}"
# The app only accepts its public host name and redirects plain http, so local checks
# must present that host and the proxy's https header (as the real proxy does).
PUBLIC_HOST="${PUBLIC_URL#*://}"; PUBLIC_HOST="${PUBLIC_HOST%%/*}"
readonly PUBLIC_HOST
readonly -a LOCAL_CURL=(curl -s -o /dev/null -H "Host: $PUBLIC_HOST" -H "X-Forwarded-Proto: https" -w '%{http_code}')
readonly SCRIPT_PATH="$0"
 
mode=""
stage_dir=""
archive_sha=""
db_sha=""
media_sha=""
metrics=""
media_files=""
release_dir=""
 
say() { printf '[%02d:%02d] %s\n' $((SECONDS / 60)) $((SECONDS % 60)) "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }
 
while [[ $# -gt 0 ]]; do
    case "$1" in
        --mode)         mode="${2:?}"; shift 2 ;;
        --stage-dir)    stage_dir="${2:?}"; shift 2 ;;
        --archive-sha)  archive_sha="${2:?}"; shift 2 ;;
        --db-sha)       db_sha="${2:?}"; shift 2 ;;
        --media-sha)    media_sha="${2:?}"; shift 2 ;;
        --metrics)      metrics="${2:?}"; shift 2 ;;
        --media-files)  media_files="${2:?}"; shift 2 ;;
        *) die "Unknown argument: $1" ;;
    esac
done
 
# ---------------------------------------------------------------- validation
[[ "$mode" == "update" || "$mode" == "reset" ]] || die "--mode must be update or reset"
[[ "$stage_dir" == "$HOME_DIR"/_deploy_* && -d "$stage_dir" ]] || die "Bad or missing --stage-dir: $stage_dir"
[[ "$archive_sha" =~ ^[a-fA-F0-9]{64}$ ]] || die "Invalid --archive-sha"
[[ -s "$stage_dir/release.tar.gz" ]] || die "release.tar.gz is missing"
 
cleanup_files() {
    [[ -n "$release_dir" ]] && rm -rf -- "$release_dir"
    [[ "$stage_dir" == "$HOME_DIR"/_deploy_* ]] && rm -rf -- "$stage_dir"
    rm -f -- "$SCRIPT_PATH"
    return 0
}
trap cleanup_files EXIT
 
printf '%s  %s\n' "$archive_sha" "$stage_dir/release.tar.gz" | sha256sum --check --status \
    || die "Release archive checksum mismatch (transfer problem)"
tar -tzf "$stage_dir/release.tar.gz" >/dev/null
 
if [[ "$mode" == "reset" ]]; then
    [[ "$db_sha" =~ ^[a-fA-F0-9]{64}$ && "$media_sha" =~ ^[a-fA-F0-9]{64}$ ]] || die "Invalid snapshot checksums"
    [[ "$metrics" =~ ^[0-9]+\|[0-9]+\|[0-9]+\|[0-9]+$ ]] || die "Invalid --metrics"
    [[ "$media_files" =~ ^[0-9]+$ ]] || die "Invalid --media-files"
    [[ -s "$stage_dir/demo.dump" && -s "$stage_dir/demo.media.tar.gz" ]] || die "Snapshot files are missing"
    printf '%s  %s\n' "$db_sha" "$stage_dir/demo.dump" | sha256sum --check --status || die "demo.dump checksum mismatch"
    printf '%s  %s\n' "$media_sha" "$stage_dir/demo.media.tar.gz" | sha256sum --check --status || die "demo.media checksum mismatch"
    tar -tzf "$stage_dir/demo.media.tar.gz" >/dev/null
fi
 
# ------------------------------------------------------------------ preflight
for path in "$APP_DIR/compose.restaurant-review.yaml" "$APP_DIR/Dockerfile" "$APP_DIR/backups"; do
    [[ -e "$path" ]] || die "Expected deployment path is missing: $path"
done
[[ -s "$ENV_FILE" ]] || die "Protected environment file is missing: $ENV_FILE"
sudo -n docker inspect "$WEB_CONTAINER" >/dev/null || die "Web container not found"
sudo -n docker inspect "$DB_CONTAINER" >/dev/null || die "Database container not found"
 
actual_volume="$(sudo -n docker inspect --format \
    '{{range .Mounts}}{{if eq .Destination "/app/media"}}{{.Name}}{{end}}{{end}}' "$WEB_CONTAINER")"
[[ "$actual_volume" == "$MEDIA_VOLUME" ]] || die "Unexpected media volume: $actual_volume"
 
free_mb="$(df --output=avail -m "$HOME_DIR" | tail -n 1 | tr -d ' ')"
(( free_mb >= 2000 )) || die "Less than 2000 MB free disk space ($free_mb MB). Free some space first."
 
stamp="$(date +%Y%m%d_%H%M%S)"
backup_dir="$APP_DIR/backups/pre-$mode-$stamp"
release_dir="$HOME_DIR/restaurant-release-$stamp"
old_image_tag="tallybox-review-web:predeploy-$stamp"
compose_args=(--project-name tallybox-review --env-file .restaurant-review.env -f compose.restaurant-review.yaml)
 
mkdir -m 700 -p "$backup_dir" "$release_dir"
 
old_image="$(sudo -n docker inspect --format '{{.Image}}' "$WEB_CONTAINER")"
sudo -n docker image tag "$old_image" "$old_image_tag"
 
# ---------------------------------------------------------------- safety backup
say "Creating rollback backup in $backup_dir"
sudo -n docker exec "$DB_CONTAINER" pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc > "$backup_dir/database.dump"
test -s "$backup_dir/database.dump"
db_container_id="$(sudo -n docker inspect --format '{{.Id}}' "$DB_CONTAINER")"
check_file="deploy-check-$stamp.dump"
sudo -n docker cp "$backup_dir/database.dump" "$db_container_id:/tmp/$check_file"
sudo -n docker exec "$DB_CONTAINER" pg_restore --list "/tmp/$check_file" >/dev/null
sudo -n docker exec "$DB_CONTAINER" rm -f "/tmp/$check_file"
 
# Media is only touched by "reset", so only "reset" needs a media backup.
if [[ "$mode" == "reset" ]]; then
    sudo -n docker run --rm --user 0:0 -v "$MEDIA_VOLUME:/m:ro" \
        --entrypoint tar "$old_image_tag" -czf - -C /m . > "$backup_dir/media.tar.gz"
    tar -tzf "$backup_dir/media.tar.gz" >/dev/null
fi
tar --exclude='.restaurant-review.env' --exclude='backups' --exclude='.restaurant*.env' \
    --exclude='*.env' --exclude='.env*' --exclude='.git' --exclude='media' \
    -czf "$backup_dir/app-files.tar.gz" -C "$APP_DIR" .
tar -tzf "$backup_dir/app-files.tar.gz" >/dev/null
ls -lh "$backup_dir"
 
# ------------------------------------------------------------ prepare the release
say "Unpacking the release"
tar -xzf "$stage_dir/release.tar.gz" -C "$release_dir"
for path in "$release_dir/manage.py" "$release_dir/compose.restaurant-review.yaml" "$release_dir/Dockerfile"; do
    [[ -f "$path" ]] || die "Release is missing required file: $path"
done
if find "$release_dir" -maxdepth 1 -type f \( -name '*.env' -o -name '.env*' \) -print -quit | grep -q .; then
    die "Release archive unexpectedly contains an environment file"
fi
 
# ------------------------------------------------------------------- rollback
db_changed=0
media_changed=0
app_changed=0
 
restore_database() {
    local f="deploy-rollback-$stamp.dump"
    sudo -n docker cp "$backup_dir/database.dump" "$db_container_id:/tmp/$f"
    sudo -n docker exec "$DB_CONTAINER" dropdb -U "$DB_USER" --if-exists --force "$DB_NAME"
    sudo -n docker exec "$DB_CONTAINER" createdb -U "$DB_USER" -O "$DB_USER" "$DB_NAME"
    sudo -n docker exec "$DB_CONTAINER" pg_restore -U "$DB_USER" --no-owner --no-acl -d "$DB_NAME" "/tmp/$f"
    sudo -n docker exec "$DB_CONTAINER" rm -f "/tmp/$f"
}
restore_media() {
    sudo -n docker run --rm --user 0:0 -v "$MEDIA_VOLUME:/app/media" \
        -v "$backup_dir/media.tar.gz:/tmp/rollback-media.tar.gz:ro" \
        --entrypoint sh "$old_image_tag" -c \
        'find /app/media -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + && tar -xzf /tmp/rollback-media.tar.gz -C /app/media'
}
restore_app_files() {
    local restore_dir="$release_dir/rollback"
    mkdir -p "$restore_dir"
    tar -xzf "$backup_dir/app-files.tar.gz" -C "$restore_dir"
    sudo -n rsync -a --delete --exclude='.restaurant-review.env' --exclude='backups/' \
        --exclude='media/' --exclude='.git/' "$restore_dir/" "$APP_DIR/"
}
rollback_on_failure() {
    local code=$?
    trap - EXIT
    if [[ "$code" -eq 0 ]]; then cleanup_files; exit 0; fi
    echo "Deployment failed (exit $code). Restoring the previous version..." >&2
    set +e
    sudo -n docker compose "${compose_args[@]}" stop web
    if [[ "$db_changed" -eq 1 ]]; then restore_database || echo "Database rollback FAILED. Backup: $backup_dir" >&2; fi
    if [[ "$media_changed" -eq 1 ]]; then restore_media || echo "Media rollback FAILED. Backup: $backup_dir" >&2; fi
    if [[ "$app_changed" -eq 1 ]]; then restore_app_files || echo "Code rollback FAILED. Backup: $backup_dir" >&2; fi
    sudo -n docker image tag "$old_image_tag" tallybox-review-web
    sudo -n docker compose "${compose_args[@]}" up -d --no-deps --no-build web
    echo "Rollback finished. Backup kept in: $backup_dir" >&2
    cleanup_files
    exit "$code"
}
trap rollback_on_failure EXIT
 
# ------------------------------------------------------------------- new code
say "Updating application files"
app_changed=1
sudo -n rsync -a --delete --exclude='.restaurant-review.env' --exclude='backups/' \
    --exclude='media/' --exclude='.git/' "$release_dir/" "$APP_DIR/"
cd "$APP_DIR"
sudo -n docker compose "${compose_args[@]}" config --quiet
 
say "Building the web image (only the web service; cached layers are reused)"
sudo -n docker compose "${compose_args[@]}" build web
 
# The staging VM has no printers. The worker is not needed here and, on 1 GB of RAM,
# a stuck worker starves the web app.
if sudo -n docker inspect "$WORKER_CONTAINER" >/dev/null 2>&1; then
    say "Removing the printer worker container (not used on the staging VM)"
    sudo -n docker rm -f "$WORKER_CONTAINER" >/dev/null
fi
if sudo -n docker compose "${compose_args[@]}" config --services | grep -qx 'kitchen-printer-worker'; then
    echo "WARNING: kitchen-printer-worker is not opt-in in the compose file (no profiles: [\"printing\"])." >&2
fi
 
# -------------------------------------------------------------- data (reset only)
if [[ "$mode" == "reset" ]]; then
    say "Stopping web and replacing the database with the demo snapshot"
    sudo -n docker compose "${compose_args[@]}" stop web
    db_changed=1
    snap="deploy-demo-$stamp.dump"
    sudo -n docker cp "$stage_dir/demo.dump" "$db_container_id:/tmp/$snap"
    sudo -n docker exec "$DB_CONTAINER" dropdb -U "$DB_USER" --if-exists --force "$DB_NAME"
    sudo -n docker exec "$DB_CONTAINER" createdb -U "$DB_USER" -O "$DB_USER" "$DB_NAME"
    sudo -n docker exec "$DB_CONTAINER" pg_restore -U "$DB_USER" --no-owner --no-acl -d "$DB_NAME" "/tmp/$snap"
    sudo -n docker exec "$DB_CONTAINER" rm -f "/tmp/$snap"
 
    say "Replacing the media volume with the demo snapshot"
    media_changed=1
    sudo -n docker run --rm --user 0:0 -v "$MEDIA_VOLUME:/app/media" \
        -v "$stage_dir/demo.media.tar.gz:/tmp/demo-media.tar.gz:ro" \
        --entrypoint sh "$old_image_tag" -c \
        'find /app/media -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + && tar -xzf /tmp/demo-media.tar.gz -C /app/media'
fi
 
# ---------------------------------------------------------------------- start
say "Starting the new web container"
db_changed=1   # migrations run on start, so a rollback must restore the database too
sudo -n docker compose "${compose_args[@]}" up -d --no-deps --force-recreate web
 
# Wait for the app itself (local, no proxy, no DNS). On this VM the first start is slow.
ready=0
deadline=$((SECONDS + READY_TIMEOUT_SECONDS))
while (( SECONDS < deadline )); do
    code="$("${LOCAL_CURL[@]}" --max-time 10 "$LOCAL_URL/accounts/login/" || true)"
    if [[ "$code" == "200" ]]; then ready=1; break; fi
    sleep 5
done
if [[ "$ready" -ne 1 ]]; then
    echo "The web app did not return 200 on $LOCAL_URL (Host: $PUBLIC_HOST) within ${READY_TIMEOUT_SECONDS}s; last HTTP code: ${code:-none}." >&2
    sudo -n docker logs --tail 80 "$WEB_CONTAINER" >&2 || true
    exit 1
fi
say "Web app is answering locally"
 
sudo -n docker exec "$WEB_CONTAINER" python manage.py migrate --check >/dev/null \
    || die "Unapplied migrations after start"
pos_code="$("${LOCAL_CURL[@]}" --max-time 30 "$LOCAL_URL/restaurant/pos/" || true)"
[[ "$pos_code" == "302" ]] || die "POS endpoint returned HTTP $pos_code (expected 302 login redirect)"
 
if [[ "$mode" == "reset" ]]; then
    actual_metrics="$(sudo -n docker exec "$WEB_CONTAINER" python manage.py shell -c \
        "from products.models import MajorCategory, Category; from restaurant.models import RestaurantMenuItem; from parties.models import Party; print('MIRROR_METRICS=%s|%s|%s|%s' % (MajorCategory.objects.filter(is_active=True).count(), Category.objects.filter(is_active=True, major_category__isnull=False).count(), RestaurantMenuItem.objects.filter(is_available=True, product__is_active=True, category__is_active=True).count(), Party.objects.filter(is_active=True, party_type__in=('CUSTOMER', 'BOTH')).count()))" \
        | sed -n 's/^MIRROR_METRICS=//p' | tail -n 1)"
    [[ "$actual_metrics" == "$metrics" ]] || die "POS data mismatch: expected=$metrics actual=$actual_metrics"
    actual_media_files="$(sudo -n docker exec "$WEB_CONTAINER" sh -c 'find /app/media -type f | wc -l' | tr -d ' ')"
    [[ "$actual_media_files" == "$media_files" ]] || die "Media file count mismatch: expected=$media_files actual=$actual_media_files"
    say "Demo data verified (metrics $actual_metrics, media files $actual_media_files)"
fi
 
# Everything that matters passed: from here on a failure must NOT roll the deployment back.
trap - EXIT
trap cleanup_files EXIT
set +e
 
# The public URL goes through DNS, the proxy and TLS. Problems there are reported, not rolled back.
public_ok=0
for attempt in 1 2 3; do
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 60 "$PUBLIC_URL/accounts/login/")"
    if [[ "$code" == "200" ]]; then public_ok=1; break; fi
    sleep 10
done
if [[ "$public_ok" -eq 1 ]]; then
    say "Public site OK: $PUBLIC_URL"
else
    echo "WARNING: the app is healthy locally but $PUBLIC_URL did not return 200 (last code: $code)." >&2
    echo "         Check the reverse proxy / certificate / DNS. The deployment itself is NOT rolled back." >&2
fi
 
say "Deployment finished (mode: $mode). Backup: $backup_dir"
sudo -n docker ps --format '{{.Names}} {{.Status}} {{.Ports}}'
exit 0
 