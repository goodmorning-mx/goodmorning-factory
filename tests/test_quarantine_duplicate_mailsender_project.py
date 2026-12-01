from __future__ import annotations

import copy

import unittest

from scripts.quarantine_duplicate_mailsender_project import (
    EXPECTED_APPLICATIONS,
    EXPECTED_PRODUCT,
    QUARANTINE_APPLICATION_NAMES,
    RepairError,
    quarantine_duplicate,
)


CANONICAL = "kbxknlce2sqa6xt6bhpaplya"
DUPLICATE = "ox46jiruc7dzhyjey1y3a5o6"
APP_DATA = {
    "mailsender-api-dev": ("https://api.dev.mailsender.goodmorning.mx", "/backend"),
    "mailsender-frontend-dev": (None, "/frontend"),
    "mailsender-seo-dev": (None, "/seo"),
    "mailsender-frontend-gateway-dev": ("https://dev.mailsender.goodmorning.mx", "/gateway"),
}


def project_data(project_uuid: str, app_prefix: str) -> dict[str, dict]:
    applications = []
    for index, name in enumerate(sorted(EXPECTED_APPLICATIONS)):
        fqdn, base_directory = APP_DATA[name]
        applications.append({
            "uuid": f"{app_prefix}{index:02d}".ljust(24, "a"),
            "name": name,
            "git_repository": "goodmorning-mx/mailsender",
            "git_branch": "dev",
            "fqdn": fqdn,
            "base_directory": base_directory,
            "dockerfile_location": "/Dockerfile",
        })
    return {
        "dev": {
            "applications": applications,
            "postgresqls": [{
                "uuid": f"pg-{app_prefix}".ljust(24, "p"),
                "name": "mailsender-postgres-dev",
                "image": "postgres:16-alpine",
            }],
            "redis": [], "mysqls": [], "mariadbs": [], "mongodbs": [], "services": [],
        },
        "production": {
            "applications": [], "postgresqls": [], "redis": [], "services": [],
        },
    }


class FakeCoolify:
    def __init__(self) -> None:
        self.projects = [
            {"id": 80, "uuid": CANONICAL, "name": EXPECTED_PRODUCT},
            {"id": 81, "uuid": DUPLICATE, "name": EXPECTED_PRODUCT},
        ]
        self.environments = {
            CANONICAL: project_data(CANONICAL, "c"),
            DUPLICATE: project_data(DUPLICATE, "d"),
        }
        self.calls: list[tuple[str, str, dict | None]] = []

    def request(self, method: str, path: str, body: dict | None = None):
        self.calls.append((method, path, body))
        if method == "GET" and path == "/projects":
            return copy.deepcopy(self.projects)
        if method == "GET" and path in {f"/projects/{CANONICAL}/environments", f"/projects/{DUPLICATE}/environments"}:
            project_uuid = path.split("/")[2]
            return [{"name": name, "uuid": f"{project_uuid}-{name}"} for name in self.environments[project_uuid]]
        if method == "GET" and path.startswith("/projects/"):
            parts = path.split("/")
            project_uuid, env_uuid = parts[2], parts[3]
            environment_name = env_uuid.rsplit("-", 1)[-1]
            return copy.deepcopy(self.environments[project_uuid][environment_name])
        if method == "PATCH" and path.startswith("/applications/"):
            app_uuid = path.rsplit("/", 1)[-1]
            for project in self.environments.values():
                for app in project["dev"]["applications"]:
                    if app["uuid"] == app_uuid:
                        app.update(body or {})
                        if body and body.get("domains") == "":
                            app["fqdn"] = None
                        return {"message": "Application updated."}
            raise AssertionError(f"Unknown fake application: {app_uuid}")
        if method == "PATCH" and path.startswith("/databases/"):
            database_uuid = path.rsplit("/", 1)[-1]
            for project in self.environments.values():
                for database in project["dev"]["postgresqls"]:
                    if database["uuid"] == database_uuid:
                        database.update(body or {})
                        return {"message": "Database updated."}
            raise AssertionError(f"Unknown fake database: {database_uuid}")
        if method == "GET" and path.startswith("/applications/"):
            app_uuid = path.rsplit("/", 1)[-1]
            for project in self.environments.values():
                for app in project["dev"]["applications"]:
                    if app["uuid"] == app_uuid:
                        return copy.deepcopy(app)
            raise AssertionError(f"Unknown fake application: {app_uuid}")
        if method == "POST" and path.endswith("/stop"):
            app_uuid = path.split("/")[-2]
            for project in self.environments.values():
                for app in project["dev"]["applications"]:
                    if app["uuid"] == app_uuid:
                        app["status"] = "exited"
            return {"message": "Stop request queued."}
        if method == "PATCH" and path == f"/projects/{DUPLICATE}":
            for project in self.projects:
                if project["uuid"] == DUPLICATE:
                    project["name"] = body["name"]
            return {"uuid": DUPLICATE, "name": body["name"]}
        raise AssertionError(f"Unexpected Coolify request: {method} {path}")


class QuarantineDuplicateMailSenderProjectTests(unittest.TestCase):
    def test_quarantine_disables_and_stops_duplicate_apps_but_preserves_database(self) -> None:
        api = FakeCoolify()

        result = quarantine_duplicate(api, CANONICAL, DUPLICATE)

        self.assertEqual(result["status"], "quarantined")
        self.assertTrue(result["duplicate_database_preserved"])
        self.assertEqual(result["duplicate_database"], "mailsender-postgres-duplicate-dev")
        self.assertEqual(len(result["stopped_applications"]), 4)
        self.assertEqual(sum(method == "POST" and path.endswith("/stop") for method, path, _ in api.calls), 4)
        self.assertEqual(sum(method == "PATCH" and path.startswith("/applications/") for method, path, _ in api.calls), 6)
        self.assertEqual(next(project for project in api.projects if project["uuid"] == CANONICAL)["name"], EXPECTED_PRODUCT)
        self.assertEqual(next(project for project in api.projects if project["uuid"] == DUPLICATE)["name"], "mailsender-duplicate")
        duplicate_database = api.environments[DUPLICATE]["dev"]["postgresqls"][0]
        self.assertEqual(duplicate_database["name"], "mailsender-postgres-duplicate-dev")
        self.assertEqual(duplicate_database["image"], "postgres:16-alpine")
        duplicate_apps = api.environments[DUPLICATE]["dev"]["applications"]
        self.assertEqual(
            {app["name"] for app in duplicate_apps},
            set(QUARANTINE_APPLICATION_NAMES.values()),
        )
        canonical_apps = api.environments[CANONICAL]["dev"]["applications"]
        self.assertEqual(
            {app["name"] for app in canonical_apps if app["base_directory"].startswith("/services/")},
            {"mailsender-api-dev", "mailsender-frontend-gateway-dev"},
        )

    def test_quarantine_is_safe_to_retry_after_project_apps_and_database_are_renamed(self) -> None:
        api = FakeCoolify()
        quarantine_duplicate(api, CANONICAL, DUPLICATE)

        result = quarantine_duplicate(api, CANONICAL, DUPLICATE)

        self.assertEqual(result["status"], "quarantined")
        self.assertEqual(next(project for project in api.projects if project["uuid"] == DUPLICATE)["name"], "mailsender-duplicate")

    def test_refuses_to_quarantine_when_project_pair_is_ambiguous(self) -> None:
        api = FakeCoolify()
        api.projects.append({"id": 82, "uuid": "z" * 24, "name": EXPECTED_PRODUCT})

        with self.assertRaisesRegex(RepairError, "unexpected number of projects"):
            quarantine_duplicate(api, CANONICAL, DUPLICATE)

        self.assertFalse(any(method in {"PATCH", "POST"} for method, _, _ in api.calls))

    def test_refuses_nonidentical_apps_before_any_mutation(self) -> None:
        api = FakeCoolify()
        api.environments[DUPLICATE]["dev"]["applications"][0]["git_repository"] = "other/product"

        with self.assertRaisesRegex(RepairError, "Mail Sender repository"):
            quarantine_duplicate(api, CANONICAL, DUPLICATE)

        self.assertFalse(any(method in {"PATCH", "POST"} for method, _, _ in api.calls))

    def test_refuses_unexpected_canonical_build_path_before_any_mutation(self) -> None:
        api = FakeCoolify()
        api.environments[CANONICAL]["dev"]["applications"][0]["base_directory"] = "/unexpected"

        with self.assertRaisesRegex(RepairError, "base directory changed"):
            quarantine_duplicate(api, CANONICAL, DUPLICATE)

        self.assertFalse(any(method in {"PATCH", "POST"} for method, _, _ in api.calls))
