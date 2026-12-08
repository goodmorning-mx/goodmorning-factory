import json
from pathlib import Path
import unittest

from scripts.reconcile_advanced_product import MANAGED_SECRET_BINDINGS


class MailSenderSesManifestTests(unittest.TestCase):
    def test_ses_credentials_are_scoped_to_disabled_production_worker(self):
        manifest = json.loads((Path(__file__).parents[1] / "production/mailsender.json").read_text())
        apps = {app["name"]: app for app in manifest["applications"]}
        worker_env = {item["key"]: item for item in apps["worker"]["environment"]}
        api_env = {item["key"]: item for item in apps["api"]["environment"]}

        self.assertEqual(apps["worker"]["role"], "worker")
        self.assertEqual(worker_env["MAIL_SENDING_ENABLED"]["value"], "false")
        self.assertEqual(worker_env["MAIL_TRANSPORT"]["value"], "disabled")
        self.assertEqual(worker_env["SES_REGION"]["value"], "us-east-1")
        self.assertEqual(worker_env["SES_CONFIGURATION_SET"]["value"], "goodmorning-mailsender-production")
        self.assertEqual(worker_env["AWS_ACCESS_KEY_ID"]["source"], "managed_secret")
        self.assertTrue(worker_env["AWS_ACCESS_KEY_ID"]["optional"])
        self.assertEqual(worker_env["AWS_SECRET_ACCESS_KEY"]["source"], "managed_secret")
        self.assertTrue(worker_env["AWS_SECRET_ACCESS_KEY"]["optional"])
        self.assertFalse({"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "SES_REGION", "SES_CONFIGURATION_SET"}.intersection(api_env))
        self.assertEqual(
            MANAGED_SECRET_BINDINGS[worker_env["AWS_ACCESS_KEY_ID"]["binding"]],
            "GOODMORNING_MANAGED_MAILSENDER_PRODUCTION_AWS_ACCESS_KEY_ID",
        )
        self.assertEqual(
            MANAGED_SECRET_BINDINGS[worker_env["AWS_SECRET_ACCESS_KEY"]["binding"]],
            "GOODMORNING_MANAGED_MAILSENDER_PRODUCTION_AWS_SECRET_ACCESS_KEY",
        )

    def test_ses_policy_only_allows_mail_sender_identity_and_configuration_set(self):
        policy = json.loads(
            (Path(__file__).parents[1] / "production/mailsender-ses-sending-policy.template.json").read_text()
        )
        statement = policy["Statement"][0]

        self.assertEqual(statement["Action"], "ses:SendEmail")
        self.assertEqual(
            statement["Resource"],
            [
                "arn:aws:ses:us-east-1:REPLACE_WITH_AWS_ACCOUNT_ID:identity/notify.goodmorning.mx",
                "arn:aws:ses:us-east-1:REPLACE_WITH_AWS_ACCOUNT_ID:configuration-set/goodmorning-mailsender-production",
            ],
        )
        self.assertEqual(statement["Condition"]["StringLike"]["ses:FromAddress"], "*@notify.goodmorning.mx")
