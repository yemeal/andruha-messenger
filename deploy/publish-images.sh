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
    expected_digest=$(docker image inspect --platform linux/amd64 "$local_image" --format '{{json .Descriptor}}' \
        | jq -er '.digest | select(test("^sha256:[0-9a-f]{64}$"))')
    docker image tag "$local_image" "$tag"
    # GHCR can reject an OCI index containing the BuildKit provenance manifest.
    # Publish the checked runtime platform directly, retaining the exact image config and layers.
    docker image push --platform linux/amd64 "$tag"
    digest=$(docker buildx imagetools inspect "$tag" --format '{{json .Manifest}}' \
        | jq -er '.digest | select(test("^sha256:[0-9a-f]{64}$"))')
    test "$digest" = "$expected_digest"
    ref="$repository@$digest"
    jq -nc --arg key "$local_image" --arg value "$ref" '{key: $key, value: $value}' >> "$refs"
done < "$artifact_dir/compose-images.txt"
jq -s 'from_entries' "$refs" > "$release_dir/images.json"
python deploy/render-release.py "$release_dir/images.json" "$release_id" "$release_dir/compose.json"
printf '%s\n' "$release_id" > "$release_dir/release-id"
cp deploy/broker.sh deploy/apply-release.sh "$release_dir/"
