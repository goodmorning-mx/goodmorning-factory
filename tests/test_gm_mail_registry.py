import json
from pathlib import Path

from scripts.advanced_product_contract import validate_manifest
from scripts.module_contract import load_module_release_registry, validate_product_modules


def test_gm_mail_release_is_formally_registered_and_installable():
    registry = load_module_release_registry()
    module = next(item for item in registry["modules"] if item["name"] == "gm-mail")
    release = module["release_candidates"]["0.1.0"]
    assert module["repository"] == "goodmorning-mx/gm-mail"
    assert module["backend_package"] == "gm-mail"
    assert release == {
        "version": "0.1.0",
        "tag": "v0.1.0",
        "commit_sha": "af0bbd5dbce37fc1b99941abaf48f0d379535c02",
        "formal_release": True,
        "checks_passed": True,
        "installable": True,
        "blockers": [],
    }


def test_cv_and_esim_mail_sender_tenants_are_backend_only_and_environment_scoped():
    root = Path(__file__).parents[1]
    registry = load_module_release_registry()
    paths = [root / "products/cv.json", root / "production/cv.json", root / "products/esim.json"]
    for path in paths:
        manifest = json.loads(path.read_text())
        result = validate_manifest(manifest)
        modules = validate_product_modules(manifest["modules"], release_registry=registry)
        if path.name != "esim.json":
            mail_module = next(item for item in modules if item["name"] == "gm-mail")
            assert mail_module["source_commit"] == "af0bbd5dbce37fc1b99941abaf48f0d379535c02"
        assert result["mail_sender"]["from"] in result["mail_sender"]["senders"]
        assert result["mail_sender"]["daily_quota"] > 0
        api = next(item for item in result["applications"] if item["role"] == "api")
        token = next(item for item in api["environment"] if item["key"] == "GM_MAIL_PRODUCT_TOKEN")
        assert token["source"] == "generated_secret"
        assert not any(
            item["key"] == "GM_MAIL_PRODUCT_TOKEN"
            for app in result["applications"] if app["role"] == "frontend"
            for item in app["environment"]
        )
