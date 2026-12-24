"""Validates an environments/<name>.yml file before deployment.

For each service it checks that the version is a vX.Y.Z Git tag that exists
in the service repository and, for services shipped as a container image,
that ghcr.io/<owner>/<image>:<version> is published.

Usage: python scripts/validate_env.py [--skip-images | --allow-denied] environments/preprod.yml

Credentials (all optional, read from the environment):
- GITHUB_TOKEN: GitHub API token, used for the tag check.
- GHCR_USERNAME / GHCR_TOKEN: registry credentials with read:packages, used
  for the image check. GHCR_TOKEN falls back to GITHUB_TOKEN. The Astrea-EIP
  packages are private: without a token that can read them, the image check
  fails with an "access denied" error (a warning with --allow-denied).

The output is plain ASCII so that it prints on any console (including the
cp1252 Windows console).
"""

import argparse
import os
import re
import sys
import time

import requests
import yaml
from requests.exceptions import RequestException

GITHUB_API_URL_BASE = "https://api.github.com"
GHCR_REGISTRY = "ghcr.io"
GITHUB_SESSION = requests.Session()
GHCR_SESSION = requests.Session()

GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
}

_token = os.environ.get("GITHUB_TOKEN")
if _token:
    GITHUB_HEADERS["Authorization"] = f"Bearer {_token}"

GITHUB_SESSION.headers.update(GITHUB_HEADERS)

LAST_REQUEST_TIME = 0.0
RATE_LIMIT_INTERVAL = 0.2
SEMVER_TAG_PATTERN = re.compile(r"^v\d+\.\d+\.\d+$")

# Service name in environments/*.yml -> image published on GHCR by that
# repository. core-moteur publishes the GraphHopper image (lib/ and
# graphhopper/ share the same version). app-mobile has no image: only its
# Git tag is checked.
IMAGE_BY_SERVICE = {
    "app-web": "app-web",
    "api-back": "api-back",
    "core-moteur": "graphhopper",
    "app-mobile": None,
}

# Accept headers for a manifest HEAD: multi-arch index or single manifest,
# OCI or Docker format, so that any published image answers 200.
MANIFEST_ACCEPT = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)

IMAGE_PRESENT = "present"
IMAGE_MISSING = "missing"
IMAGE_DENIED = "denied"
IMAGE_ERROR = "error"


def _throttle():
    global LAST_REQUEST_TIME
    elapsed = time.time() - LAST_REQUEST_TIME
    if elapsed < RATE_LIMIT_INTERVAL:
        time.sleep(RATE_LIMIT_INTERVAL - elapsed)
    LAST_REQUEST_TIME = time.time()


def check_tag(repo, tag):
    url = f"{GITHUB_API_URL_BASE}/repos/{repo}/git/ref/tags/{tag}"
    _throttle()
    try:
        response = GITHUB_SESSION.get(url, timeout=10)
    except RequestException as e:
        print(f"[WARNING] Network error: {e}")
        return False
    return response.status_code == 200


def _registry_token(repository):
    """Returns a pull token for ghcr.io/<repository>, or None if refused."""
    username = os.environ.get("GHCR_USERNAME", "token")
    password = os.environ.get("GHCR_TOKEN") or os.environ.get("GITHUB_TOKEN")
    auth = (username, password) if password else None
    response = GHCR_SESSION.get(
        f"https://{GHCR_REGISTRY}/token",
        params={"scope": f"repository:{repository}:pull", "service": GHCR_REGISTRY},
        auth=auth,
        timeout=10,
    )
    if response.status_code != 200:
        return None
    return response.json().get("token")


def check_image(repository, tag):
    """Checks that ghcr.io/<repository>:<tag> exists.

    Returns IMAGE_PRESENT, IMAGE_MISSING, IMAGE_DENIED or IMAGE_ERROR.
    """
    _throttle()
    try:
        token = _registry_token(repository)
        if not token:
            return IMAGE_DENIED
        response = GHCR_SESSION.head(
            f"https://{GHCR_REGISTRY}/v2/{repository}/manifests/{tag}",
            headers={"Authorization": f"Bearer {token}", "Accept": MANIFEST_ACCEPT},
            timeout=10,
        )
    except (RequestException, ValueError) as e:
        print(f"[WARNING] Network error on {GHCR_REGISTRY}/{repository}:{tag}: {e}")
        return IMAGE_ERROR

    if response.status_code == 200:
        return IMAGE_PRESENT
    if response.status_code == 404:
        return IMAGE_MISSING
    if response.status_code in (401, 403):
        return IMAGE_DENIED
    return IMAGE_ERROR


def image_repository(repo, image):
    """Astrea-EIP/core-moteur + graphhopper -> astrea-eip/graphhopper."""
    owner = repo.split("/")[0].lower()
    return f"{owner}/{image}"


def image_error(name, version, repository, status):
    image = f"{GHCR_REGISTRY}/{repository}:{version}"
    if status == IMAGE_MISSING:
        return f"{name}: image {image} not found on GHCR (version {version} has no published image)"
    if status == IMAGE_DENIED:
        return (
            f"{name}: access denied to {image} "
            "(private package: set GHCR_TOKEN to a token with read:packages)"
        )
    return f"{name}: could not check {image} (unexpected answer from {GHCR_REGISTRY})"


def warn(message):
    """Prints a warning, shown as an annotation on a GitHub Actions run."""
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else "[WARNING] "
    print(f"{prefix}{message}")


def validate(file, check_images=True, allow_denied=False):
    with open(file, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    errors = []
    unchecked = []

    if "environment" not in data:
        errors.append("Missing environment field")

    if "services" not in data:
        errors.append("Missing services")

    for name, service in data.get("services", {}).items():
        repo = service.get("repo")
        version = service.get("version")

        if not repo or not version:
            errors.append(f"{name}: missing repo or version")
            continue

        if not SEMVER_TAG_PATTERN.match(version):
            errors.append(f"{name}: version must match vX.Y.Z")
            continue

        if not check_tag(repo, version):
            errors.append(f"{name}: invalid version tag {version}")
            continue

        if not check_images:
            continue

        if name not in IMAGE_BY_SERVICE:
            errors.append(f"{name}: unknown service, add it to IMAGE_BY_SERVICE")
            continue

        image = IMAGE_BY_SERVICE[name]
        if image is None:
            continue

        repository = image_repository(repo, image)
        status = check_image(repository, version)
        if status == IMAGE_DENIED and allow_denied:
            unchecked.append(name)
            warn("image not checked, " + image_error(name, version, repository, status))
        elif status != IMAGE_PRESENT:
            errors.append(image_error(name, version, repository, status))

    if errors:
        print(f"[ERROR] Validation failed for {file}:")
        for e in errors:
            print(f"- {e}")
        return False

    if not check_images:
        scope = "tags only, images skipped"
    elif unchecked:
        scope = f"tags; images not checked: {', '.join(unchecked)}"
    else:
        scope = "tags and images"
    print(f"[OK] {file} is valid ({scope})")
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Validate an environment file.")
    parser.add_argument("file", help="environments/<name>.yml")
    images = parser.add_mutually_exclusive_group()
    images.add_argument(
        "--skip-images",
        action="store_true",
        help="only check the Git tags, not the GHCR images",
    )
    images.add_argument(
        "--allow-denied",
        action="store_true",
        help="only warn when GHCR refuses access to an image (a missing image still fails)",
    )
    args = parser.parse_args(argv)
    if not validate(
        args.file, check_images=not args.skip_images, allow_denied=args.allow_denied
    ):
        sys.exit(1)


if __name__ == "__main__":
    main()
