#!/bin/sh
# POSIX shell; run on the NAS, from any working directory.
set -eu
umask 077

project_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
env_file="$project_root/.env.nas"
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }
stored() {
    if [ -f "$env_file" ]; then sed -n "s/^$1='\(.*\)'$/\1/p" "$env_file"; fi
}
nas_media=$(stored MEDIA_PATH); nas_media=${nas_media:-/volume1/Assets3/Media}
nas_data=$(stored CONFIG_PATH); nas_data=${nas_data:-/volume1/docker/anitrick/data}
nas_port=$(stored PORT); nas_port=${nas_port:-9527}
nas_uid=$(stored PUID); nas_uid=${nas_uid:-${SUDO_UID:-$(id -u)}}
nas_gid=$(stored PGID); nas_gid=${nas_gid:-${SUDO_GID:-$(id -g)}}
nas_timezone=$(stored TZ); nas_timezone=${nas_timezone:-Asia/Hong_Kong}
nas_profiles=$(stored COMPOSE_PROFILES)
if [ ! -f "$env_file" ]; then nas_profiles=browser; fi
nas_token=$(stored RESOLVER_TOKEN)
nas_secure=$(stored SECURE_COOKIE); nas_secure=${nas_secure:-false}
nas_image=$(stored APP_IMAGE); nas_image=${nas_image:-anitrack:local}
nas_resolver_image=$(stored RESOLVER_IMAGE); nas_resolver_image=${nas_resolver_image:-anitrack-resolver:local}
nas_mode=$(stored DEPLOY_MODE); nas_mode=${nas_mode:-build}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --media|--data|--port|--uid|--gid|--image|--resolver-image)
            [ "$#" -ge 2 ] || fail "Missing value for $1"
            case "$1" in
                --media) nas_media=$2;; --data) nas_data=$2;; --port) nas_port=$2;;
                --uid) nas_uid=$2;; --gid) nas_gid=$2;;
                --image) nas_image=$2; nas_mode=pull;; --resolver-image) nas_resolver_image=$2;;
            esac
            shift 2;;
        --without-browser) nas_profiles=''; shift;;
        --with-browser) nas_profiles=browser; shift;;
        --build) nas_mode=build; nas_image=anitrack:local; nas_resolver_image=anitrack-resolver:local; shift;;
        -h|--help)
            printf '%s\n' 'Usage: sudo sh scripts/deploy-nas.sh [--media PATH] [--data PATH] [--port PORT]' \
                '       [--uid UID] [--gid GID] [--without-browser | --with-browser]' \
                '       [--image REGISTRY/APP:VERSION --resolver-image REGISTRY/RESOLVER:VERSION | --build]' \
                'Defaults: /volume1/Assets3/Media -> /media; /volume1/docker/anitrick/data -> /config; port 9527.' \
                'Settings are retained in .env.nas. Existing media permissions are never changed.'
            exit 0;;
        *) fail "Unknown option: $1";;
    esac
done
for value in "$nas_image" "$nas_resolver_image"; do
    case "$value" in ''|-*|*[!a-zA-Z0-9._/:@-]*) fail 'Invalid image reference.';; esac
done
case "$nas_mode" in build|pull) ;; *) fail 'Invalid deployment mode.';; esac
if [ "$nas_mode" = pull ] && [ "$nas_profiles" = browser ] && [ "$nas_resolver_image" = anitrack-resolver:local ]; then
    fail 'Image deployment with browser parsing requires --resolver-image (or use --without-browser).'
fi
for value in "$nas_media" "$nas_data" "$nas_timezone" "$nas_token"; do
    case "$value" in *"'"*|*'
'*) fail 'Paths and settings cannot contain single quotes or newlines.';; esac
done
case "$nas_media:$nas_data" in *';'*) fail 'Mount paths cannot contain semicolons.';; esac
for value in "$nas_media" "$nas_data"; do
    case "$value" in /*) ;; *) fail "An absolute NAS path is required: $value";; esac
    [ "$value" != / ] || fail 'Mounting the filesystem root is not supported.'
done
for value in "$nas_port" "$nas_uid" "$nas_gid"; do
    case "$value" in ''|*[!0-9]*) fail 'Port, UID and GID must be numeric.';; esac
done
[ "$nas_port" -ge 1 ] && [ "$nas_port" -le 65535 ] || fail 'Port must be between 1 and 65535.'
[ -d "$nas_media" ] || fail "Media directory not found: $nas_media"
[ -f "$project_root/compose.yml" ] || fail 'compose.yml is missing. Upload the project first.'

# Synology installs Docker outside the default SSH PATH on some DSM versions.
PATH="$PATH:/var/packages/ContainerManager/target/usr/bin:/var/packages/Docker/target/usr/bin"
export PATH
command -v docker >/dev/null 2>&1 || fail 'Install Container Manager / Docker on the NAS first.'
docker info >/dev/null 2>&1 || fail 'Cannot access Docker. Start Container Manager and run this script with sudo.'
if docker compose version >/dev/null 2>&1; then
    compose_cli=plugin
elif command -v docker-compose >/dev/null 2>&1 && docker-compose version >/dev/null 2>&1; then
    compose_cli=standalone
else
    fail 'Docker Compose is not available.'
fi

if [ ! -d "$nas_data" ]; then
    mkdir -p "$nas_data"
    if [ "$(id -u)" = 0 ]; then chown "$nas_uid:$nas_gid" "$nas_data"; fi
fi
nas_media=$(CDPATH= cd -- "$nas_media" && pwd -P)
nas_data=$(CDPATH= cd -- "$nas_data" && pwd -P)
case "$nas_data/" in "$nas_media/"*) fail 'The configuration directory must be outside the media directory.';; esac
case "$nas_media/" in "$nas_data/"*) fail 'The media directory must be outside the configuration directory.';; esac
if [ -z "$nas_token" ] && [ "$nas_profiles" = browser ]; then
    if command -v openssl >/dev/null 2>&1; then
        nas_token=$(openssl rand -hex 32)
    else
        nas_token=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
    fi
    [ "${#nas_token}" -eq 64 ] || fail 'Could not generate the resolver token.'
fi
nas_resolver=''
if [ "$nas_profiles" = browser ]; then nas_resolver=http://resolver:8090; fi
env_temp=$(mktemp "$project_root/.env.nas.tmp.XXXXXX")
trap 'rm -f "$env_temp"' EXIT
{
    printf "PORT='%s'\nCONFIG_PATH='%s'\nMEDIA_PATH='%s'\nMEDIA_CONTAINER_PATH='/media'\n" "$nas_port" "$nas_data" "$nas_media"
    printf "PUID='%s'\nPGID='%s'\nTZ='%s'\nSECURE_COOKIE='%s'\n" "$nas_uid" "$nas_gid" "$nas_timezone" "$nas_secure"
    printf "COMPOSE_PROFILES='%s'\nRESOLVER_URL='%s'\nRESOLVER_TOKEN='%s'\n" "$nas_profiles" "$nas_resolver" "$nas_token"
    printf "APP_IMAGE='%s'\nRESOLVER_IMAGE='%s'\nDEPLOY_MODE='%s'\n" "$nas_image" "$nas_resolver_image" "$nas_mode"
} > "$env_temp"
mv -f "$env_temp" "$env_file"
trap - EXIT
# Explicit values prevent the caller's environment from overriding this deployment.
PORT=$nas_port CONFIG_PATH=$nas_data MEDIA_PATH=$nas_media MEDIA_CONTAINER_PATH=/media
PUID=$nas_uid PGID=$nas_gid TZ=$nas_timezone SECURE_COOKIE=$nas_secure
COMPOSE_PROFILES=$nas_profiles RESOLVER_URL=$nas_resolver RESOLVER_TOKEN=$nas_token
export PORT CONFIG_PATH MEDIA_PATH MEDIA_CONTAINER_PATH PUID PGID TZ SECURE_COOKIE COMPOSE_PROFILES RESOLVER_URL RESOLVER_TOKEN
APP_IMAGE=$nas_image RESOLVER_IMAGE=$nas_resolver_image
export APP_IMAGE RESOLVER_IMAGE
compose() {
    if [ "$compose_cli" = plugin ]; then
        docker compose --project-directory "$project_root" --env-file "$env_file" -p anitrack -f "$project_root/compose.yml" "$@"
    else
        docker-compose --project-directory "$project_root" --env-file "$env_file" -p anitrack -f "$project_root/compose.yml" "$@"
    fi
}
compose config --quiet
if [ "$nas_mode" = pull ]; then
    printf 'Pulling AniTrack images...\n'
    compose pull anitrick
    if [ "$nas_profiles" = browser ]; then compose pull resolver; fi
else
    printf 'Building AniTrack (port %s, media %s, data %s)...\n' "$nas_port" "$nas_media" "$nas_data"
    compose build
fi
# Check access as the actual container user before replacing a running service.
compose run --rm --no-deps --entrypoint python anitrick -c '
import os, shutil, tempfile
for root in ["/config", "/media"]:
    try:
        fd, path = tempfile.mkstemp(prefix=".anitrack-check-", dir=root)
        os.close(fd)
        os.unlink(path)
    except OSError as e:
        raise SystemExit(f"Cannot write {root} as UID {os.getuid()}/GID {os.getgid()}: {e}. Check NAS ACLs or --uid/--gid.")
for binary in ["ffmpeg", "ffprobe"]:
    if not shutil.which(binary):
        raise SystemExit(f"Missing {binary} in the application image")
'
compose up -d --no-build
if [ -z "$nas_profiles" ]; then compose --profile browser stop resolver; fi
services=anitrick
if [ "$nas_profiles" = browser ]; then services="$services resolver"; fi
for service in $services; do
    container=$(compose ps -q "$service")
    [ -n "$container" ] || fail "No container was created for $service"
    attempt=0
    while :; do
        health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$container")
        [ "$health" != healthy ] || break
        attempt=$((attempt + 1))
        if [ "$health" = unhealthy ] || [ "$health" = exited ] || [ "$attempt" -ge 60 ]; then
            compose logs --tail=60 "$service"
            fail "$service did not become healthy. The configuration and media have been preserved."
        fi
        sleep 2
    done
done
printf '\nAniTrack is ready: http://%s:%s\nMedia: /media\nConfiguration: %s\n' "$(hostname)" "$nas_port" "$nas_data"
