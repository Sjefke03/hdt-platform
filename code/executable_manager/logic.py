import requests as _requests


def parse_image_ref(image_uri: str):
    """Return (name, tag) by stripping any registry host prefix."""
    path = image_uri.split("/", 1)[-1]
    name, _, tag = path.partition(":")
    return name, tag or "latest"


def registry_status(registry_url: str, db_models: list) -> dict:
    """Cross-reference DB models with the Docker Distribution registry API."""
    try:
        resp = _requests.get(f"{registry_url}/v2/_catalog", timeout=5)
        catalog = resp.json().get("repositories", []) if resp.status_code == 200 else []
    except Exception as exc:
        return {"error": f"Registry unreachable: {exc}", "executables_with_status": [], "orphans": []}

    db_image_names = set()
    executables_with_status = []
    for m in db_models:
        # Only the docker format has an image in the registry at all; an sbml
        # executable carries its document in the database, so it is simply not
        # part of this cross-reference (and has no image_uri to parse).
        if ((m.get("executable") or {}).get("format") or "docker") != "docker":
            continue
        name, tag = parse_image_ref(m.get("image_uri") or "")
        db_image_names.add(name)
        in_registry = False
        try:
            r = _requests.get(f"{registry_url}/v2/{name}/tags/list", timeout=5)
            if r.status_code == 200:
                in_registry = tag in (r.json().get("tags") or [])
        except Exception:
            pass
        executables_with_status.append({**m, "in_registry": in_registry, "registry_tag": tag})

    orphans = [repo for repo in catalog if repo not in db_image_names]
    return {"executables_with_status": executables_with_status, "orphans": orphans}
