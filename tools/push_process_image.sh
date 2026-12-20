#!/usr/bin/env bash
# Build the demo processing image and push it to ECR as :latest.
# Usage (repo root): bash tools/push_process_image.sh [aws_profile] [region]
# The registry login goes to a throwaway Docker config (the Windows credential store
# rejects ECR's long tokens) that is deleted on exit.
set -euo pipefail
PROFILE="${1:-personal}"
REGION="${2:-ap-southeast-2}"
REPO="$(terraform -chdir=infra output -raw process_repository_url)"
REGISTRY="${REPO%%/*}"
docker build --provenance=false --platform linux/amd64 -f backend/process/Dockerfile -t "$REPO:latest" .
export DOCKER_CONFIG="$(mktemp -d)"
trap 'rm -rf "$DOCKER_CONFIG"' EXIT
# A non-empty auths map stops Docker from falling back to the OS credential store.
echo '{"auths": {"placeholder.invalid": {}}}' > "$DOCKER_CONFIG/config.json"
aws ecr get-login-password --profile "$PROFILE" --region "$REGION" | docker login --username AWS --password-stdin "$REGISTRY"
docker push "$REPO:latest"
