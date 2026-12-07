#!/usr/bin/env python3
"""Read Mail Sender's aggregate queue age without exposing message contents."""
from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from scripts.reconcile_advanced_product import (
    Coolify,
    ReconcileError,
    _field,
    _items,
    _strip_coolify_literal_quotes,
    _unique,
    _uuid,
)


def oldest_pending_age(environment: str) -> int:
    if environment not in {"dev", "production"}:
        raise ValueError("Environment must be dev or production.")
    suffix = "prod" if environment == "production" else "dev"
    client = Coolify(
        os.environ["COOLIFY_BASE_URL"],
        os.environ["COOLIFY_API_TOKEN"],
        apply=False,
    )
    applications = _items(client.get("/applications"))
    application = _unique(applications, f"mailsender-api-{suffix}", "Mail Sender API application")
    if application is None:
        raise ReconcileError(f"Mail Sender {environment} API application is missing.")
    application_uuid = urllib.parse.quote(_uuid(application, "Mail Sender API application"), safe="")
    envs = _items(client.get(f"/applications/{application_uuid}/envs"))
    variable = next((item for item in envs if _field(item, "key") == "MAILSENDER_OPERATOR_TOKEN"), None)
    token: Any = _field(variable, "real_value") if variable else None
    if isinstance(token, str):
        token = _strip_coolify_literal_quotes(token)
    if not isinstance(token, str) or not token or token == "[REDACTED]":
        raise ReconcileError("Mail Sender operator credential is unavailable; queue alert cannot be checked.")

    hostname = "api.mailsender.goodmorning.mx" if suffix == "prod" else "api.dev.mailsender.goodmorning.mx"
    request = urllib.request.Request(
        f"https://{hostname}/v1/operator/queue-health",
        headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            if response.status != 200:
                raise ReconcileError(f"Mail Sender queue health returned HTTP {response.status}.")
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ReconcileError(f"Mail Sender queue health returned HTTP {exc.code}.") from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        raise ReconcileError("Mail Sender queue health could not be read over HTTPS.") from None
    age = result.get("oldest_pending_age_seconds") if isinstance(result, dict) else None
    if not isinstance(age, int) or age < 0:
        raise ReconcileError("Mail Sender returned an invalid queue age.")
    return age


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment", required=True, choices=("dev", "production"))
    args = parser.parse_args()
    print(oldest_pending_age(args.environment))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
