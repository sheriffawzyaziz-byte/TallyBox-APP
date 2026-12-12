#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

readonly EXPECTED_REPO="/home/sherif/store-system-clean"
readonly PROJECT="restaurant-clean"
readonly PORT="8600"
readonly DATABASE="restaurant_test"
readonly DB_VOLUME="restaurant-clean_restaurant_test_pgdata"
readonly MEDIA_VOLUME="restaurant-clean_restaurant_test_media"
readonly COMPOSE_FILE="$EXPECTED_REPO/compose.restaurant.yaml"
readonly POSTGRES_IMAGE="postgres:17"

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
[[ "$REPO_ROOT" == "$EXPECTED_REPO" ]] || {
    printf 'Refusing to run outside the approved repository: %s\n' "$REPO_ROOT" >&2
    exit 2
}

STORE_REQUESTED="${RESTORE_POINT_STORE:-$HOME/restore-points/$PROJECT}"
STORE=""
STAGING_DIR=""
WORK_DIR=""
RECOVERY_WORK_DIR=""
OVERRIDE_FILE=""
SAFETY_POINT_ID=""
LIVE_MUTATION_STARTED=0
RECOVERY_ACTIVE=0
DB_ID=""
WEB_ID=""
WORKER_ID=""
DB_USER=""
NETWORK=""
WEB_IMAGE=""

usage() {
    cat <<'EOF'
Usage:
  restore-point.sh create [--store PATH]
  restore-point.sh list [--store PATH]
  restore-point.sh restore POINT_ID [--store PATH] [--destination PATH]
  restore-point.sh restore POINT_ID --live [--store PATH]

Restore is isolated by default. Live restore requires an exact interactive
challenge, creates a fresh verified safety point first, and never runs
migrations. The only live target is restaurant-clean on port 8600.
EOF
}

log() {
    printf '%s\n' "$*" >&2
}

fail() {
    log "Error: $*"
    exit 2
}

on_error() {
    local status=$?
    log "Command failed (exit $status): $BASH_COMMAND"
}

cleanup() {
    local status=$?
    trap - EXIT

    if (( status != 0 && LIVE_MUTATION_STARTED == 1 && RECOVERY_ACTIVE == 0 )); then
        RECOVERY_ACTIVE=1
        if [[ -n "$OVERRIDE_FILE" && -f "$OVERRIDE_FILE" ]]; then
            rm -f -- "$OVERRIDE_FILE" || log "Warning: could not remove failed Compose override before recovery."
            OVERRIDE_FILE=""
        fi
        log "Live restore failed; attempting recovery from safety point $SAFETY_POINT_ID."
        if recover_from_safety_point; then
            log "Safety-point recovery completed. The selected restore was not applied."
        else
            log "Safety-point recovery failed. Stopping web and worker; database container and volume were left in place."
            if ! stop_application_services; then
                log "Could not confirm web/worker are stopped. Inspect project $PROJECT immediately."
            fi
            log "Safety point: $STORE/$SAFETY_POINT_ID"
        fi
    fi

    if [[ -n "$OVERRIDE_FILE" && -f "$OVERRIDE_FILE" ]]; then
        rm -f -- "$OVERRIDE_FILE" || log "Warning: could not remove temporary Compose override: $OVERRIDE_FILE"
    fi
    if [[ -n "$WORK_DIR" && -d "$WORK_DIR" ]]; then
        rm -rf -- "$WORK_DIR" || log "Warning: could not remove temporary work directory: $WORK_DIR"
    fi
    if [[ -n "$RECOVERY_WORK_DIR" && -d "$RECOVERY_WORK_DIR" ]]; then
        rm -rf -- "$RECOVERY_WORK_DIR" || log "Warning: could not remove recovery work directory: $RECOVERY_WORK_DIR"
    fi
    if [[ -n "$STAGING_DIR" && -d "$STAGING_DIR" ]]; then
        rm -rf -- "$STAGING_DIR" || log "Warning: could not remove incomplete restore point: $STAGING_DIR"
    fi
    exit "$status"
}

trap on_error ERR
trap cleanup EXIT

dc() {
    docker compose -p "$PROJECT" -f "$COMPOSE_FILE" "$@"
}

path_is_inside_repo() {
    case "$1" in
        "$REPO_ROOT"|"$REPO_ROOT"/*) return 0 ;;
        *) return 1 ;;
    esac
}

resolve_store() {
    local create="${1:-false}"
    local resolved
    resolved="$(realpath -m -- "$STORE_REQUESTED")"
    if path_is_inside_repo "$resolved"; then
        fail "The restore-point store must be outside the repository: $resolved"
    fi
    if [[ ! -e "$resolved" ]]; then
        [[ "$create" == true ]] || {
            STORE="$resolved"
            return 0
        }
        mkdir -p -- "$resolved"
        chmod 700 -- "$resolved"
    fi
    [[ -d "$resolved" ]] || fail "Restore-point store is not a directory: $resolved"
    STORE="$(realpath -e -- "$resolved")"
    path_is_inside_repo "$STORE" && fail "The restore-point store must be outside the repository: $STORE"
    if [[ "$create" == true ]]; then
        chmod 700 -- "$STORE"
    fi
}

parse_store_args() {
    while (($#)); do
        case "$1" in
            --store)
                (($# >= 2)) || fail "--store requires a path"
                STORE_REQUESTED="$2"
                shift 2
                ;;
            *)
                fail "Unexpected argument: $1"
                ;;
        esac
    done
}

single_container_id() {
    local service="$1"
    local -a ids=()
    mapfile -t ids < <(dc ps -q "$service")
    ((${#ids[@]} == 1)) || fail "Expected exactly one $service container in $PROJECT; found ${#ids[@]}."
    [[ "${ids[0]}" =~ ^[0-9a-f]{12,64}$ ]] || fail "Invalid container ID returned for $service."
    printf '%s' "${ids[0]}"
}

inspect_label() {
    docker inspect --format "{{index .Config.Labels \"$2\"}}" "$1"
}

container_env_value() {
    local container="$1" key="$2"
    docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$container" |
        awk -v key="$key" 'index($0, "=") { name=substr($0, 1, index($0, "=")-1); if (name == key) { print substr($0, index($0, "=")+1); exit } }'
}

validate_target_stack() {
    local port db_volume media_volume db_image running
    NETWORK=""
    DB_ID="$(single_container_id db)"
    WEB_ID="$(single_container_id web)"
    WORKER_ID="$(single_container_id kitchen-printer-worker)"

    [[ "$(inspect_label "$DB_ID" com.docker.compose.project)" == "$PROJECT" ]] ||
        fail "Database container is not labeled for $PROJECT."
    [[ "$(inspect_label "$WEB_ID" com.docker.compose.project)" == "$PROJECT" ]] ||
        fail "Web container is not labeled for $PROJECT."
    [[ "$(inspect_label "$WORKER_ID" com.docker.compose.project)" == "$PROJECT" ]] ||
        fail "Worker container is not labeled for $PROJECT."
    [[ "$(inspect_label "$DB_ID" com.docker.compose.service)" == db ]] ||
        fail "Selected database container is not the db service."
    [[ "$(inspect_label "$WEB_ID" com.docker.compose.service)" == web ]] ||
        fail "Selected web container is not the web service."
    [[ "$(inspect_label "$WORKER_ID" com.docker.compose.service)" == kitchen-printer-worker ]] ||
        fail "Selected worker container is not the kitchen-printer-worker service."

    for running in "$DB_ID" "$WEB_ID" "$WORKER_ID"; do
        [[ "$(docker inspect --format '{{.State.Running}}' "$running")" == true ]] ||
            fail "All target services must be running before backup/restore."
    done

    port="$(dc port web 8000)"
    [[ "$port" == "127.0.0.1:$PORT" ]] ||
        fail "Refusing unexpected web binding '$port'; expected 127.0.0.1:$PORT."

    db_volume="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{println .Name}}{{end}}{{end}}' "$DB_ID" | sed '/^[[:space:]]*$/d')"
    media_volume="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/app/media"}}{{println .Name}}{{end}}{{end}}' "$WEB_ID" | sed '/^[[:space:]]*$/d')"
    [[ "$db_volume" == "$DB_VOLUME" ]] || fail "Refusing unexpected database volume '$db_volume'."
    [[ "$media_volume" == "$MEDIA_VOLUME" ]] || fail "Refusing unexpected media volume '$media_volume'."
    [[ "$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$db_volume")" == "$PROJECT" ]] ||
        fail "Database volume is not labeled for $PROJECT."
    [[ "$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$media_volume")" == "$PROJECT" ]] ||
        fail "Media volume is not labeled for $PROJECT."

    db_image="$(docker inspect --format '{{.Config.Image}}' "$DB_ID")"
    [[ "$db_image" == "$POSTGRES_IMAGE" ]] || fail "Unexpected database image '$db_image'."
    docker image inspect "$POSTGRES_IMAGE" >/dev/null

    DB_USER="$(container_env_value "$DB_ID" POSTGRES_USER)"
    [[ "$DB_USER" == "$DATABASE" ]] || fail "Unexpected database user; refusing live database operations."
    [[ "$(container_env_value "$DB_ID" POSTGRES_DB)" == "$DATABASE" ]] ||
        fail "Unexpected database name; refusing live database operations."
    WEB_IMAGE="$(docker inspect --format '{{.Image}}' "$WEB_ID")"

    local -a networks=()
    mapfile -t networks < <(docker inspect --format '{{range $name, $value := .NetworkSettings.Networks}}{{println $name}}{{end}}' "$DB_ID")
    local network project_label
    for network in "${networks[@]}"; do
        project_label="$(docker network inspect --format '{{index .Labels "com.docker.compose.project"}}' "$network")"
        if [[ "$project_label" == "$PROJECT" ]]; then
            [[ -z "$NETWORK" ]] || fail "More than one project network found; refusing ambiguous backup."
            NETWORK="$network"
        fi
    done
    [[ -n "$NETWORK" ]] || fail "Could not identify the $PROJECT Docker network."
}

archive_action() {
    local action="$1" archive="$2" destination="${3:-}"
    python3 - "$action" "$archive" "$destination" <<'PY'
import os
import pathlib
import sys
import tarfile

action, archive_name, destination_name = sys.argv[1:4]
archive_path = pathlib.Path(archive_name)

def normalize(raw, base=()):
    if "\x00" in raw or raw.startswith("/"):
        raise ValueError(f"absolute or invalid archive path: {raw!r}")
    parts = list(base)
    for component in raw.split("/"):
        if component in ("", "."):
            continue
        if component == "..":
            if not parts:
                raise ValueError(f"path escapes archive root: {raw!r}")
            parts.pop()
        else:
            parts.append(component)
    return tuple(parts)

try:
    with tarfile.open(archive_path, "r:gz") as tar:
        members = {}
        for member in tar.getmembers():
            path = normalize(member.name)
            if not path:
                if not member.isdir():
                    raise ValueError("archive root entry is not a directory")
                continue
            key = "/".join(path)
            if key in members:
                raise ValueError(f"duplicate archive path: {key}")
            if not (member.isfile() or member.isdir() or member.issym() or
                    member.islnk() or member.isfifo()):
                raise ValueError(f"unsupported special file: {key}")
            members[key] = (member, path)

        for key, (member, path) in members.items():
            for index in range(1, len(path)):
                ancestor = "/".join(path[:index])
                if ancestor in members and not members[ancestor][0].isdir():
                    raise ValueError(f"non-directory archive parent: {ancestor}")
            if member.issym():
                normalize(member.linkname, path[:-1])
            elif member.islnk():
                target = "/".join(normalize(member.linkname))
                if target not in members or not members[target][0].isfile():
                    raise ValueError(f"invalid hard-link target for {key}")

        if action == "validate":
            print(f"Archive paths verified: {archive_path.name}")
        elif action == "extract":
            root = pathlib.Path(destination_name)
            if not root.is_dir() or any(root.iterdir()):
                raise ValueError("extraction destination must be a new empty directory")
            directories = {()}
            for _, path in members.values():
                directories.update(path[:index] for index in range(1, len(path)))
            directories.update(path for member, path in members.values() if member.isdir())

            for path in sorted(directories, key=lambda value: (len(value), value)):
                target = root.joinpath(*path)
                target.mkdir(mode=0o700, parents=True, exist_ok=True)

            for key, (member, path) in members.items():
                if not member.isfile():
                    continue
                target = root.joinpath(*path)
                source = tar.extractfile(member)
                if source is None:
                    raise ValueError(f"could not read archive member: {key}")
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                fd = os.open(target, flags, 0o600)
                with os.fdopen(fd, "wb") as output, source:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
                os.chmod(target, member.mode & 0o777)

            for key, (member, path) in members.items():
                target = root.joinpath(*path)
                if member.islnk():
                    source = root.joinpath(*normalize(member.linkname))
                    os.link(source, target, follow_symlinks=False)
                elif member.isfifo():
                    os.mkfifo(target, member.mode & 0o777)
                elif member.issym():
                    os.symlink(member.linkname, target)

            for key in sorted(members, key=lambda value: len(members[value][1]), reverse=True):
                member, path = members[key]
                if member.isdir():
                    os.chmod(root.joinpath(*path), member.mode & 0o777)
            print(f"Extracted verified archive: {archive_path.name}")
        else:
            raise ValueError(f"unknown archive action: {action}")
except (OSError, tarfile.TarError, ValueError) as error:
    print(f"Archive validation failed for {archive_path}: {error}", file=sys.stderr)
    sys.exit(1)
PY
}

create_restore_point() {
    resolve_store true
    validate_target_stack

    local id timestamp git_head git_clean git_tag status_text db_env_file
    timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
    id="${timestamp}-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
    [[ "$id" =~ ^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$ ]] || fail "Could not create a safe restore-point identifier."
    STAGING_DIR="$STORE/.incomplete-$id"
    mkdir -m 700 -- "$STAGING_DIR"

    git_head="$(git -C "$REPO_ROOT" rev-parse --verify HEAD)"
    git_tag="$(git -C "$REPO_ROOT" describe --tags --always)"
    status_text="$(git -C "$REPO_ROOT" status --porcelain --untracked-files=all)"
    git_clean=false
    if [[ -n "$git_head" && -z "$status_text" ]]; then
        git_clean=true
    fi

    log "Backing up the $PROJECT PostgreSQL database and mounted media."
    docker exec "$DB_ID" pg_dump -U "$DB_USER" -d "$DATABASE" --format=custom --no-owner --no-acl \
        > "$STAGING_DIR/database.dump"
    docker exec -i "$DB_ID" pg_restore --list < "$STAGING_DIR/database.dump" >/dev/null

    db_env_file="$STAGING_DIR/.pg-client.env"
    docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$DB_ID" |
        awk -F= '$1 == "POSTGRES_USER" || $1 == "POSTGRES_PASSWORD" { print }' > "$db_env_file"
    chmod 600 -- "$db_env_file"
    [[ "$(grep -c '^POSTGRES_USER=' "$db_env_file")" -eq 1 ]] || fail "Could not safely prepare the PostgreSQL backup client."
    [[ "$(grep -c '^POSTGRES_PASSWORD=' "$db_env_file")" -eq 1 ]] || fail "Could not safely prepare the PostgreSQL backup client."
    mkdir -m 700 -- "$STAGING_DIR/basebackup"
    docker run --rm --pull=never --network "$NETWORK" --user "$(id -u):$(id -g)" \
        --env-file "$db_env_file" -v "$STAGING_DIR/basebackup:/backup" \
        --entrypoint sh "$POSTGRES_IMAGE" -euc \
        'PGPASSWORD="$POSTGRES_PASSWORD" pg_basebackup --host=db --username="$POSTGRES_USER" --pgdata=/backup --format=plain --wal-method=stream --no-slot --checkpoint=spread --progress --verbose && exec pg_verifybackup /backup'
    tar -C "$STAGING_DIR/basebackup" -czf "$STAGING_DIR/pg_basebackup.tar.gz" .
    rm -rf -- "$STAGING_DIR/basebackup"
    rm -f -- "$db_env_file"

    docker exec "$WEB_ID" tar -C /app/media -cf - . |
        gzip -c > "$STAGING_DIR/media.tar.gz"
    tar -C "$REPO_ROOT" -czf "$STAGING_DIR/workspace.tar.gz" .

    archive_action validate "$STAGING_DIR/media.tar.gz"
    archive_action validate "$STAGING_DIR/workspace.tar.gz"
    archive_action validate "$STAGING_DIR/pg_basebackup.tar.gz"
    [[ -s "$STAGING_DIR/database.dump" ]] || fail "Database dump is empty."

    if [[ "$git_clean" == true ]]; then
        log "The checkout is clean; saving its Git refs in a bundle."
        git -C "$REPO_ROOT" bundle create "$STAGING_DIR/repo.bundle" --all
        git -C "$REPO_ROOT" bundle verify "$STAGING_DIR/repo.bundle" >/dev/null
    else
        log "The checkout is not clean; the full workspace archive preserves its working files."
    fi

    cat > "$STAGING_DIR/manifest.txt" <<EOF
format=1
point_id=$id
created_utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)
project=$PROJECT
port=$PORT
database=$DATABASE
git_head=${git_head:-none}
git_tag=$git_tag
git_clean=$git_clean
pg_basebackup=wal-stream,no-slot,verified
EOF
    (
        cd -- "$STAGING_DIR"
        if [[ "$git_clean" == true ]]; then
            sha256sum database.dump media.tar.gz pg_basebackup.tar.gz workspace.tar.gz repo.bundle > SHA256SUMS
        else
            sha256sum database.dump media.tar.gz pg_basebackup.tar.gz workspace.tar.gz > SHA256SUMS
        fi
    )
    chmod 600 -- "$STAGING_DIR"/*
    [[ ! -e "$STORE/$id" && ! -L "$STORE/$id" ]] || fail "Restore-point identifier already exists: $id"
    mv -- "$STAGING_DIR" "$STORE/$id"
    STAGING_DIR=""
    CREATED_POINT_ID="$id"
    log "Verified restore point created: $STORE/$id"
}

verify_restore_point() {
    local id="$1" directory="$STORE/$id" hash filename actual
    [[ "$id" =~ ^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$ ]] || fail "Invalid restore-point identifier."
    [[ -d "$directory" && ! -L "$directory" ]] || fail "Restore point does not exist: $id"
    [[ -f "$directory/manifest.txt" && ! -L "$directory/manifest.txt" &&
       -f "$directory/SHA256SUMS" && ! -L "$directory/SHA256SUMS" ]] ||
        fail "Restore point $id has no complete manifest."

    declare -A metadata=()
    while IFS='=' read -r key value; do
        [[ -n "$key" && -n "$value" ]] || fail "Malformed restore-point metadata: $id"
        case "$key" in
            format|point_id|created_utc|project|port|database|git_head|git_tag|git_clean|pg_basebackup) ;;
            *) fail "Unexpected metadata field '$key' in restore point $id." ;;
        esac
        [[ -z "${metadata[$key]+present}" ]] || fail "Duplicate metadata field '$key' in restore point $id."
        metadata["$key"]="$value"
    done < "$directory/manifest.txt"

    [[ "${metadata[format]:-}" == 1 && "${metadata[point_id]:-}" == "$id" ]] ||
        fail "Restore-point metadata does not match directory $id."
    for key in format point_id created_utc project port database git_head git_tag git_clean pg_basebackup; do
        [[ -n "${metadata[$key]:-}" ]] || fail "Restore point $id is missing metadata field '$key'."
    done
    [[ "${metadata[project]:-}" == "$PROJECT" && "${metadata[port]:-}" == "$PORT" &&
       "${metadata[database]:-}" == "$DATABASE" ]] || fail "Restore point $id targets an unexpected system."
    [[ "${metadata[git_clean]:-}" == true || "${metadata[git_clean]:-}" == false ]] ||
        fail "Invalid Git state in restore point $id."
    [[ "${metadata[pg_basebackup]:-}" == "wal-stream,no-slot,verified" ]] ||
        fail "Restore point $id does not declare a verified no-slot WAL backup."

    declare -A seen=()
    local count=0
    while read -r hash filename; do
        [[ "$hash" =~ ^[0-9a-f]{64}$ ]] || fail "Malformed SHA256 entry in restore point $id."
        case "$filename" in
            database.dump|media.tar.gz|pg_basebackup.tar.gz|workspace.tar.gz|repo.bundle) ;;
            *) fail "Unexpected file in SHA256 manifest for restore point $id." ;;
        esac
        [[ -z "${seen[$filename]+present}" ]] || fail "Duplicate SHA256 entry for $filename."
        [[ -f "$directory/$filename" && ! -L "$directory/$filename" ]] ||
            fail "Missing or unsafe file in restore point $id: $filename"
        actual="$(sha256sum -- "$directory/$filename" | awk '{print $1}')"
        [[ "$hash" == "$actual" ]] || fail "SHA256 mismatch in restore point $id: $filename"
        seen["$filename"]=1
        ((count += 1))
    done < "$directory/SHA256SUMS"

    [[ "${seen[database.dump]:-}" == 1 && "${seen[media.tar.gz]:-}" == 1 &&
       "${seen[pg_basebackup.tar.gz]:-}" == 1 && "${seen[workspace.tar.gz]:-}" == 1 ]] ||
        fail "Restore point $id is missing a required snapshot file."
    if [[ "${metadata[git_clean]}" == true ]]; then
        [[ "${seen[repo.bundle]:-}" == 1 ]] || fail "Clean restore point $id is missing its Git bundle."
    else
        [[ -z "${seen[repo.bundle]:-}" ]] || fail "Dirty restore point $id must not claim a clean Git bundle."
    fi
    [[ "$count" -eq 4 || "$count" -eq 5 ]] || fail "Unexpected number of files in restore point $id."

    archive_action validate "$directory/media.tar.gz"
    archive_action validate "$directory/pg_basebackup.tar.gz"
    archive_action validate "$directory/workspace.tar.gz"
}

list_restore_points() {
    resolve_store false
    printf '%-28s %-10s %s\n' "POINT" "STATUS" "CREATED (UTC)"
    [[ -d "$STORE" ]] || return 0
    local directory id created
    shopt -s nullglob
    for directory in "$STORE"/*; do
        [[ -d "$directory" && ! -L "$directory" ]] || continue
        id="${directory##*/}"
        [[ "$id" =~ ^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$ ]] || continue
        local verification=""
        if verification="$(verify_restore_point "$id" 2>&1)"; then
            created="$(sed -n 's/^created_utc=//p' "$directory/manifest.txt")"
            printf '%-28s %-10s %s\n' "$id" "VERIFIED" "$created"
        else
            printf '%-28s %-10s %s\n' "$id" "INVALID" "${verification//$'\n'/; }"
        fi
    done
}

ensure_safe_destination() {
    local destination="$1" parent resolved
    [[ ! -e "$destination" && ! -L "$destination" ]] || fail "Destination already exists; refusing to overwrite: $destination"
    resolved="$(realpath -m -- "$destination")"
    path_is_inside_repo "$resolved" && fail "Restore destination must be outside the repository."
    parent="$(dirname -- "$resolved")"
    mkdir -p -- "$parent"
    mkdir -m 700 -- "$resolved"
    chmod 700 -- "$resolved"
    printf '%s' "$resolved"
}

restore_isolated() {
    local id="$1" destination="$2" resolved
    resolve_store false
    verify_restore_point "$id"
    resolved="$(ensure_safe_destination "$destination")"
    mkdir -m 700 -- "$resolved/workspace" "$resolved/media"
    archive_action extract "$STORE/$id/workspace.tar.gz" "$resolved/workspace"
    archive_action extract "$STORE/$id/media.tar.gz" "$resolved/media"
    cp -- "$STORE/$id/database.dump" "$resolved/database.dump"
    cp -- "$STORE/$id/pg_basebackup.tar.gz" "$resolved/pg_basebackup.tar.gz"
    cp -- "$STORE/$id/manifest.txt" "$STORE/$id/SHA256SUMS" "$resolved/"
    if [[ -f "$STORE/$id/repo.bundle" ]]; then
        cp -- "$STORE/$id/repo.bundle" "$resolved/repo.bundle"
    fi
    log "Isolated restore prepared at: $resolved"
    log "No Docker services, database, or current checkout were changed."
}

stop_application_services() {
    dc stop web kitchen-printer-worker
}

restore_database() {
    local dump="$1"
    docker exec "$DB_ID" dropdb --if-exists --force --username="$DB_USER" "$DATABASE" || return $?
    docker exec "$DB_ID" createdb --username="$DB_USER" --owner="$DB_USER" "$DATABASE" || return $?
    docker exec -i "$DB_ID" pg_restore --username="$DB_USER" --dbname="$DATABASE" \
        --no-owner --no-acl --exit-on-error --single-transaction - < "$dump" || return $?
}

restore_media_volume() {
    local archive="$1"
    docker run --rm --pull=never --network none --user 0:0 \
        -v "$MEDIA_VOLUME:/restore-media" -v "$archive:/restore-input.tar.gz:ro" \
        --entrypoint sh "$POSTGRES_IMAGE" -euc \
        'find /restore-media -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +; tar -xzf /restore-input.tar.gz -C /restore-media'
}

write_compose_override() {
    local point="$1" image="$2"
    OVERRIDE_FILE="$STORE/.restore-$point-compose.yaml"
    [[ ! -e "$OVERRIDE_FILE" && ! -L "$OVERRIDE_FILE" ]] || fail "Temporary Compose override already exists."
    (set -o noclobber; : > "$OVERRIDE_FILE") || return $?
    chmod 600 -- "$OVERRIDE_FILE" || return $?
    if ! cat > "$OVERRIDE_FILE" <<EOF
services:
  web:
    image: "$image"
    command: ["gunicorn", "store_system.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "1", "--timeout", "60"]
  kitchen-printer-worker:
    image: "$image"
    command: ["python", "manage.py", "run_kitchen_printer_worker"]
EOF
    then
        return 1
    fi
}

build_restore_image() {
    local id="$1" workspace="$2"
    local image="restaurant-clean-restore:$id"
    docker build --pull=false --tag "$image" "$workspace" >&2 || return $?
    printf '%s' "$image"
}

recreate_application_services() {
    local point="$1" image="$2"
    write_compose_override "$point" "$image" || return $?
    dc -f "$OVERRIDE_FILE" up -d --no-deps --force-recreate --no-build --pull never web kitchen-printer-worker || return $?
    rm -f -- "$OVERRIDE_FILE" || return $?
    OVERRIDE_FILE=""
}

recover_from_safety_point() {
    local recovery_work recovery_image recovery_build_ok=0 overall_ok=1
    [[ -n "$SAFETY_POINT_ID" ]] || {
        log "No safety-point identifier is available."
        return 1
    }
    if ! (verify_restore_point "$SAFETY_POINT_ID" >/dev/null 2>&1); then
        log "Safety point did not pass verification."
        return 1
    fi
    if ! stop_application_services; then
        log "Could not stop web/worker before safety-point recovery."
        return 1
    fi

    recovery_work="$STORE/.recovery-$SAFETY_POINT_ID"
    if [[ -e "$recovery_work" ]]; then
        log "Recovery work directory already exists: $recovery_work"
        return 1
    fi
    RECOVERY_WORK_DIR="$recovery_work"
    if ! mkdir -m 700 -- "$RECOVERY_WORK_DIR" ||
       ! mkdir -m 700 -- "$RECOVERY_WORK_DIR/workspace"; then
        log "Could not create isolated safety-recovery work directories."
        return 1
    fi
    if ! archive_action extract "$STORE/$SAFETY_POINT_ID/workspace.tar.gz" "$RECOVERY_WORK_DIR/workspace"; then
        overall_ok=0
    fi

    if (( overall_ok == 1 )); then
        if recovery_image="$(build_restore_image "safety-$SAFETY_POINT_ID" "$RECOVERY_WORK_DIR/workspace")"; then
            recovery_build_ok=1
        else
            log "Could not build the safety-point application image."
            overall_ok=0
        fi
    fi

    if ! restore_database "$STORE/$SAFETY_POINT_ID/database.dump"; then
        log "Database recovery from safety point failed."
        overall_ok=0
    fi
    if ! restore_media_volume "$STORE/$SAFETY_POINT_ID/media.tar.gz"; then
        log "Media recovery from safety point failed."
        overall_ok=0
    fi
    if (( overall_ok == 1 && recovery_build_ok == 1 )); then
        if ! recreate_application_services "$SAFETY_POINT_ID" "$recovery_image"; then
            log "Could not restart web/worker with safety-point code."
            overall_ok=0
        fi
    fi
    if (( overall_ok != 1 || recovery_build_ok != 1 )); then
        if ! stop_application_services; then
            log "Could not confirm web/worker are stopped after failed recovery."
        fi
        return 1
    fi

    local current_db
    if ! current_db="$(single_container_id db)"; then
        log "Could not identify the database container after safety recovery."
        if ! stop_application_services; then
            log "Could not confirm web/worker are stopped."
        fi
        return 1
    fi
    [[ "$current_db" == "$DB_ID" ]] || {
        log "Database container identity changed unexpectedly during safety recovery."
        if ! stop_application_services; then
            log "Could not confirm web/worker are stopped."
        fi
        return 1
    }
    return 0
}

restore_live() {
    local id="$1" challenge expected image original_db_id
    resolve_store false
    verify_restore_point "$id"
    [[ -t 0 && -r /dev/tty ]] || fail "Live restore requires an interactive terminal; no confirmation bypass is available."

    validate_target_stack
    original_db_id="$DB_ID"
    expected="RESTORE $PROJECT $PORT $id"
    printf '\nLive restore replaces the selected database and media and recreates only web/worker.\n'
    printf 'A verified safety point is created automatically before any live changes.\n'
    printf 'Type exactly: %s\n> ' "$expected" > /dev/tty
    IFS= read -r challenge < /dev/tty || fail "Could not read live-restore confirmation."
    [[ "$challenge" == "$expected" ]] || fail "Confirmation did not match; no live changes were made."

    log "Creating the mandatory fresh safety restore point."
    create_restore_point
    SAFETY_POINT_ID="$CREATED_POINT_ID"

    verify_restore_point "$id"
    WORK_DIR="$STORE/.live-$id"
    [[ ! -e "$WORK_DIR" && ! -L "$WORK_DIR" ]] || fail "Temporary live-restore work directory already exists."
    mkdir -m 700 -- "$WORK_DIR"
    mkdir -m 700 -- "$WORK_DIR/workspace"
    archive_action extract "$STORE/$id/workspace.tar.gz" "$WORK_DIR/workspace"
    image="$(build_restore_image "$id" "$WORK_DIR/workspace")"

    LIVE_MUTATION_STARTED=1
    log "Stopping only $PROJECT web and kitchen-printer-worker; db/container/volume remain running."
    dc stop web kitchen-printer-worker
    restore_database "$STORE/$id/database.dump"
    restore_media_volume "$STORE/$id/media.tar.gz"
    recreate_application_services "$id" "$image"

    validate_target_stack
    [[ "$DB_ID" == "$original_db_id" ]] ||
        fail "Database container identity changed; refusing to claim restore success."

    LIVE_MUTATION_STARTED=0
    log "Live restore completed without migrations."
    log "Safety point retained at: $STORE/$SAFETY_POINT_ID"
}

main() {
    (($#)) || {
        usage >&2
        exit 2
    }
    if [[ "$1" == --help || "$1" == -h || "$1" == help ]]; then
        usage
        return 0
    fi

    local command="$1"
    shift
    case "$command" in
        create)
            parse_store_args "$@"
            create_restore_point
            printf '%s\n' "$CREATED_POINT_ID"
            ;;
        list)
            parse_store_args "$@"
            list_restore_points
            ;;
        restore)
            (($# >= 1)) || fail "restore requires a point identifier."
            local id="$1" mode=isolated destination=""
            shift
            while (($#)); do
                case "$1" in
                    --store)
                        (($# >= 2)) || fail "--store requires a path"
                        STORE_REQUESTED="$2"
                        shift 2
                        ;;
                    --destination)
                        (($# >= 2)) || fail "--destination requires a path"
                        destination="$2"
                        shift 2
                        ;;
                    --live)
                        mode=live
                        shift
                        ;;
                    *)
                        fail "Unexpected restore argument: $1"
                        ;;
                esac
            done
            if [[ "$mode" == live ]]; then
                [[ -z "$destination" ]] || fail "--destination cannot be used with --live."
                restore_live "$id"
            else
                [[ -n "$destination" ]] || destination="$STORE_REQUESTED/isolated-$id"
                restore_isolated "$id" "$destination"
            fi
            ;;
        *)
            fail "Unknown command: $command"
            ;;
    esac
}

main "$@"
