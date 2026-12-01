"""Quarantine a verified duplicate Mail Sender DEV project through Coolify's API.

This keeps the duplicate PostgreSQL volume intact, disables its app auto-deploy,
removes duplicate public domains, stops only its duplicate applications, and
renames the project so the normal Resources V3 reconciler can select the
canonical project unambiguously.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


EXPECTED_PRODUCT = "mailsender"
EXPECTED_REPOSITORY = "goodmorning-mx/mailsender"
EXPECTED_BRANCH = "dev"
EXPECTED_QUARANTINE_NAME = "mailsender-duplicate"
EXPECTED_QUARANTINE_DATABASE_NAME = "mailsender-postgres-duplicate-dev"
EXPECTED_APPLICATIONS = {
    "mailsender-api-dev",
    "mailsender-frontend-dev",
    "mailsender-seo-dev",
    "mailsender-frontend-gateway-dev",
}
QUARANTINE_APPLICATION_NAMES = {
    name: name.removesuffix("-dev") + "-duplicate-dev"
    for name in EXPECTED_APPLICATIONS
}
CANONICAL_APPLICATION_NAMES = {value: key for key, value in QUARANTINE_APPLICATION_NAMES.items()}
PUBLIC_DOMAINS = {
    "mailsender-api-dev": "https://api.dev.mailsender.goodmorning.mx",
    "mailsender-frontend-gateway-dev": "https://dev.mailsender.goodmorning.mx",
}
EXPECTED_BASE_DIRECTORIES = {
    "mailsender-api-dev": "/services/mailsender/backend",
    "mailsender-frontend-dev": "/frontend",
    "mailsender-seo-dev": "/seo",
    "mailsender-frontend-gateway-dev": "/services/mailsender/frontend",
}
LEGACY_BASE_DIRECTORIES = {
    "mailsender-api-dev": "/backend",
    "mailsender-frontend-gateway-dev": "/gateway",
}
UUID_RE = re.compile(r"^[a-z0-9]{20,32}$")


class RepairError(RuntimeError):
    pass


class CoolifyAPI:
    def __init__(self, base_url: str, token: str) -> None:
        self.base_url = base_url.rstrip("/") + "/api/v1"
        self.token = token

    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=30) as response:
                raw = response.read()
        except (HTTPError, URLError, TimeoutError) as exc:
            # Do not include response bodies: Coolify can return resource metadata.
            status = getattr(exc, "code", "network-error")
            raise RepairError(f"Coolify {method} {path} failed ({status}).") from None
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            raise RepairError(f"Coolify {method} {path} returned invalid JSON.") from None


def _list(value: Any, name: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise RepairError(f"Coolify response has an invalid {name} list.")
    return value


def _resource_list(environment: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = environment.get(key, [])
    return _list(value, key)


def _environment_map(api: CoolifyAPI, project_uuid: str) -> dict[str, dict[str, Any]]:
    rows = _list(api.request("GET", f"/projects/{project_uuid}/environments"), "environments")
    result = {str(row.get("name")): row for row in rows}
    if set(result) != {"dev", "production"}:
        raise RepairError("Each duplicate project must contain only dev and production environments.")
    return result


def _environment_details(api: CoolifyAPI, project_uuid: str, environment: dict[str, Any]) -> dict[str, Any]:
    env_uuid = str(environment.get("uuid", ""))
    if not env_uuid:
        raise RepairError("Coolify returned an environment without a UUID.")
    result = api.request("GET", f"/projects/{project_uuid}/{env_uuid}")
    if not isinstance(result, dict):
        raise RepairError("Coolify returned invalid environment details.")
    return result


def _canonical_app_name(name: str) -> str:
    return CANONICAL_APPLICATION_NAMES.get(name, name)


def _app_signature(environment: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    applications = _resource_list(environment, "applications")
    signature = []
    for app in applications:
        name = _canonical_app_name(str(app.get("name", "")))
        base_directory = str(app.get("base_directory", ""))
        if base_directory in {EXPECTED_BASE_DIRECTORIES[name], LEGACY_BASE_DIRECTORIES.get(name)}:
            base_directory = EXPECTED_BASE_DIRECTORIES[name]
        signature.append((
            name,
            str(app.get("git_repository", "")),
            str(app.get("git_branch", "")),
            base_directory,
        ))
    return sorted(signature)


def _postgres_signature(environment: dict[str, Any]) -> list[tuple[str, str]]:
    databases = _resource_list(environment, "postgresqls")
    return sorted((str(db.get("name", "")), str(db.get("image", ""))) for db in databases)


def _verify_project_shape(
    api: CoolifyAPI,
    project_uuid: str,
    *,
    allow_cleared_domains: bool = False,
    allow_renamed_database: bool = False,
    allow_quarantined_apps: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    environments = _environment_map(api, project_uuid)
    dev = _environment_details(api, project_uuid, environments["dev"])
    production = _environment_details(api, project_uuid, environments["production"])
    apps = _resource_list(dev, "applications")
    allowed_names = set(EXPECTED_APPLICATIONS)
    if allow_quarantined_apps:
        allowed_names |= set(QUARANTINE_APPLICATION_NAMES.values())
    actual_names = {str(app.get("name", "")) for app in apps}
    if len(apps) != len(EXPECTED_APPLICATIONS) or not actual_names <= allowed_names:
        raise RepairError("The duplicate DEV project no longer has the expected four Mail Sender applications.")
    if {_canonical_app_name(name) for name in actual_names} != EXPECTED_APPLICATIONS:
        raise RepairError("The duplicate DEV project no longer has one copy of each expected Mail Sender application.")
    for app in apps:
        if app.get("git_branch") != EXPECTED_BRANCH:
            raise RepairError("A duplicate application no longer tracks the expected DEV branch.")
        repository = str(app.get("git_repository", "")).rstrip("/").removesuffix(".git")
        if not repository.endswith(EXPECTED_REPOSITORY):
            raise RepairError("A duplicate application no longer uses the Mail Sender repository.")
        name = _canonical_app_name(str(app.get("name", "")))
        if name in PUBLIC_DOMAINS:
            domain = str(app.get("fqdn") or "").rstrip("/")
            allowed = {PUBLIC_DOMAINS[name], ""} if allow_cleared_domains else {PUBLIC_DOMAINS[name]}
            if domain not in allowed:
                raise RepairError("A public domain changed since the duplicate was inspected.")
        base_directory = str(app.get("base_directory", ""))
        allowed_base_directories = {EXPECTED_BASE_DIRECTORIES[name]}
        if name in LEGACY_BASE_DIRECTORIES:
            allowed_base_directories.add(LEGACY_BASE_DIRECTORIES[name])
        if base_directory not in allowed_base_directories:
            raise RepairError("A Mail Sender application base directory changed since it was inspected.")
        if app.get("dockerfile_location") != "/Dockerfile":
            raise RepairError("A Mail Sender application Dockerfile path changed since it was inspected.")
    postgres = _postgres_signature(dev)
    expected_database_names = {"mailsender-postgres-dev"}
    if allow_renamed_database:
        expected_database_names.add(EXPECTED_QUARANTINE_DATABASE_NAME)
    if len(postgres) != 1 or postgres[0][0] not in expected_database_names:
        raise RepairError("The duplicate DEV project has an unexpected PostgreSQL resource set.")
    if any(_resource_list(dev, key) for key in ("redis", "mysqls", "mariadbs", "mongodbs", "services")):
        raise RepairError("The duplicate DEV project contains an unexpected resource type.")
    if any(_resource_list(production, key) for key in ("applications", "postgresqls", "redis", "services")):
        raise RepairError("The duplicate production environment is not empty.")
    return dev, apps


def quarantine_duplicate(api: CoolifyAPI, canonical_uuid: str, duplicate_uuid: str) -> dict[str, Any]:
    for value in (canonical_uuid, duplicate_uuid):
        if not UUID_RE.fullmatch(value):
            raise RepairError("Project UUID input has an invalid format.")
    if canonical_uuid == duplicate_uuid:
        raise RepairError("Canonical and duplicate project UUIDs must differ.")

    projects = _list(api.request("GET", "/projects"), "projects")
    project_by_uuid = {str(item.get("uuid", "")): item for item in projects}
    canonical_project = project_by_uuid.get(canonical_uuid)
    duplicate_project = project_by_uuid.get(duplicate_uuid)
    if canonical_project is None or canonical_project.get("name") != EXPECTED_PRODUCT:
        raise RepairError("The canonical Coolify project is missing or has changed its name.")
    if duplicate_project is None or duplicate_project.get("name") not in {EXPECTED_PRODUCT, EXPECTED_QUARANTINE_NAME}:
        raise RepairError("The duplicate Coolify project is missing or has an unexpected name.")
    mail_projects = [item for item in projects if item.get("name") == EXPECTED_PRODUCT]
    if len(mail_projects) != (2 if duplicate_project.get("name") == EXPECTED_PRODUCT else 1):
        raise RepairError("Coolify has an unexpected number of projects named mailsender.")
    existing_quarantine = [item for item in projects if item.get("name") == EXPECTED_QUARANTINE_NAME]
    if any(item.get("uuid") != duplicate_uuid for item in existing_quarantine):
        raise RepairError("The quarantine project name is already used by another project.")

    try:
        canonical_id = int(canonical_project["id"])
        duplicate_id = int(duplicate_project["id"])
    except (KeyError, TypeError, ValueError):
        raise RepairError("Coolify did not return numeric project IDs for the confirmed pair.") from None
    # Keep the earlier Coolify record as canonical. This stable rule avoids
    # choosing between byte-for-byte duplicate projects by runtime health.
    if canonical_id >= duplicate_id:
        raise RepairError("The canonical UUID must be the earlier Coolify project record.")

    canonical_dev, _ = _verify_project_shape(api, canonical_uuid)
    duplicate_dev, duplicate_apps = _verify_project_shape(
        api,
        duplicate_uuid,
        allow_cleared_domains=True,
        allow_renamed_database=True,
        allow_quarantined_apps=True,
    )
    if _app_signature(canonical_dev) != _app_signature(duplicate_dev):
        raise RepairError("The two DEV application sets are not exact duplicates.")
    canonical_postgres = _postgres_signature(canonical_dev)
    duplicate_postgres = _postgres_signature(duplicate_dev)
    if len(canonical_postgres) != 1 or len(duplicate_postgres) != 1 or canonical_postgres[0][1] != duplicate_postgres[0][1]:
        raise RepairError("The two DEV PostgreSQL resources are not equivalent.")

    stopped: list[str] = []
    for app in duplicate_apps:
        app_uuid = str(app.get("uuid", ""))
        app_name = str(app.get("name", ""))
        if not app_uuid:
            raise RepairError("Coolify returned an application without a UUID.")
        app_name = _canonical_app_name(app_name)
        update: dict[str, Any] = {
            "name": QUARANTINE_APPLICATION_NAMES[app_name],
            "is_auto_deploy_enabled": False,
            "instant_deploy": False,
        }
        if app.get("fqdn"):
            update["domains"] = ""
        api.request("PATCH", f"/applications/{app_uuid}", update)
        api.request("POST", f"/applications/{app_uuid}/stop")
        stopped_confirmed = False
        for attempt in range(60):
            state = api.request("GET", f"/applications/{app_uuid}")
            if not isinstance(state, dict):
                raise RepairError("Coolify returned invalid application status while stopping the duplicate.")
            if not str(state.get("status", "")).startswith("running"):
                stopped_confirmed = True
                break
            if attempt < 59:
                time.sleep(2)
        if not stopped_confirmed:
            raise RepairError("Coolify did not confirm an application stopped; the duplicate was not renamed.")
        stopped.append(app_name)

    canonical_dev = _environment_details(api, canonical_uuid, _environment_map(api, canonical_uuid)["dev"])
    canonical_apps = _resource_list(canonical_dev, "applications")
    aligned_paths: list[str] = []
    for app in canonical_apps:
        app_name = str(app.get("name", ""))
        desired_base_directory = EXPECTED_BASE_DIRECTORIES.get(app_name)
        if desired_base_directory is None:
            raise RepairError("The canonical DEV project contains an unexpected application.")
        current_base_directory = str(app.get("base_directory", ""))
        if current_base_directory not in {desired_base_directory, LEGACY_BASE_DIRECTORIES.get(app_name)}:
            raise RepairError("The canonical application base directory changed outside the reviewed migration.")
        if app.get("dockerfile_location") != "/Dockerfile":
            raise RepairError("The canonical application Dockerfile location changed outside the reviewed migration.")
        if current_base_directory != desired_base_directory:
            app_uuid = str(app.get("uuid", ""))
            api.request(
                "PATCH",
                f"/applications/{app_uuid}",
                {
                    "base_directory": desired_base_directory,
                    "dockerfile_location": "/Dockerfile",
                    "instant_deploy": False,
                },
            )
        refreshed = api.request("GET", f"/applications/{app.get('uuid', '')}")
        if not isinstance(refreshed, dict) or refreshed.get("base_directory") != desired_base_directory:
            raise RepairError("Coolify did not confirm the canonical application path update.")
        if current_base_directory != desired_base_directory:
            aligned_paths.append(app_name)

    # Rename the duplicate database resource without deleting its PostgreSQL
    # database or volume. This lets Factory discover only the canonical DB.
    duplicate_db = _resource_list(duplicate_dev, "postgresqls")[0]
    duplicate_db_uuid = str(duplicate_db.get("uuid", ""))
    if not duplicate_db_uuid:
        raise RepairError("Coolify returned a PostgreSQL resource without a UUID.")
    if duplicate_db.get("name") != EXPECTED_QUARANTINE_DATABASE_NAME:
        api.request(
            "PATCH",
            f"/databases/{duplicate_db_uuid}",
            {"name": EXPECTED_QUARANTINE_DATABASE_NAME, "instant_deploy": False},
        )
        renamed_dev = _environment_details(api, duplicate_uuid, _environment_map(api, duplicate_uuid)["dev"])
        renamed_databases = _resource_list(renamed_dev, "postgresqls")
        if len(renamed_databases) != 1 or renamed_databases[0].get("name") != EXPECTED_QUARANTINE_DATABASE_NAME:
            raise RepairError("Coolify did not confirm the duplicate PostgreSQL resource rename.")

    # Only rename the project after Coolify accepted all app stops and the DB rename.
    if duplicate_project.get("name") != EXPECTED_QUARANTINE_NAME:
        api.request("PATCH", f"/projects/{duplicate_uuid}", {"name": EXPECTED_QUARANTINE_NAME})
    final_projects = _list(api.request("GET", "/projects"), "projects")
    final_matching = [item for item in final_projects if item.get("name") == EXPECTED_PRODUCT]
    if len(final_matching) != 1 or final_matching[0].get("uuid") != canonical_uuid:
        raise RepairError("Coolify did not retain a single canonical Mail Sender project.")
    quarantine = [item for item in final_projects if item.get("uuid") == duplicate_uuid]
    if len(quarantine) != 1 or quarantine[0].get("name") != EXPECTED_QUARANTINE_NAME:
        raise RepairError("Coolify did not confirm the duplicate project quarantine.")

    return {
        "status": "quarantined",
        "canonical_project": EXPECTED_PRODUCT,
        "duplicate_project": EXPECTED_QUARANTINE_NAME,
        "duplicate_database": EXPECTED_QUARANTINE_DATABASE_NAME,
        "stopped_applications": sorted(stopped),
        "duplicate_database_preserved": True,
        "aligned_canonical_application_paths": sorted(aligned_paths),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--canonical-project-uuid", required=True)
    parser.add_argument("--duplicate-project-uuid", required=True)
    args = parser.parse_args()
    token = os.environ.get("COOLIFY_API_TOKEN", "")
    base_url = os.environ.get("COOLIFY_BASE_URL", "")
    if not token or not base_url:
        print("COOLIFY_API_TOKEN and COOLIFY_BASE_URL are required.", file=sys.stderr)
        return 2
    try:
        result = quarantine_duplicate(CoolifyAPI(base_url, token), args.canonical_project_uuid, args.duplicate_project_uuid)
    except RepairError as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, sort_keys=True))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
