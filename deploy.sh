#!/bin/bash
set -euo pipefail

VERSION="${1:?Usage: ./deploy.sh v1.0.0}"

if [[ ! "$VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Error: version must match vX.Y.Z format"
    exit 1
fi

echo "Tagging ${VERSION}..."
git tag -a "$VERSION" -m "Release ${VERSION}"
git push origin "$VERSION"

echo "Tagged ${VERSION}. Build the image locally:"
echo "  docker build -t agent-system:${VERSION} ."
echo "Then update docker-compose.yml and deploy."
