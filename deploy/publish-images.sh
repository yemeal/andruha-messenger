#!/usr/bin/env bash
set -Eeuo pipefail

artifact_dir=$1
release_dir=$2
release_id=$3
owner=${GITHUB_REPOSITORY_OWNER,,}
mkdir -p "$release_dir"
test -s "$artifact_dir/compose-images.txt"
docker image load --input "$artifact_dir/application-images.tar"

refs=$(mktemp)
trap 'rm -f "$refs"' EXIT
while IFS= read -r local_image; do
    [[ $local_image =~ ^andruha/([a-z0-9-]+):0\.1\.0$ ]]
    service=${BASH_REMATCH[1]}
    repository="ghcr.io/$owner/andruha-production-$service"
    tag="$repository:$release_id"
    docker image tag "$local_image" "$tag"
    docker image push "$tag"
    ref=$(docker image inspect "$tag" --format '{{json .RepoDigests}}' \
        | jq -er --arg prefix "$repository@" 'map(select(startswith($prefix))) | if length == 1 then .[0] else error("Expected one registry digest") end')
    jq -nc --arg key "$local_image" --arg value "$ref" '{key: $key, value: $value}' >> "$refs"
done < "$artifact_dir/compose-images.txt"
jq -s 'from_entries' "$refs" > "$release_dir/images.json"
python deploy/render-release.py "$release_dir/images.json" "$release_id" "$release_dir/compose.json"
printf '%s\n' "$release_id" > "$release_dir/release-id"
cp deploy/broker.sh deploy/apply-release.sh "$release_dir/"
