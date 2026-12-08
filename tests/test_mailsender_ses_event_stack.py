import json
from pathlib import Path
import unittest


class MailSenderSesEventStackTests(unittest.TestCase):
    def test_stack_connects_configuration_set_to_authenticated_api_destination(self):
        template = json.loads(
            (Path(__file__).parents[1] / "production/mailsender-ses-events.template.json").read_text()
        )
        resources = template["Resources"]

        self.assertEqual(resources["MailSenderConfigurationSet"]["Type"], "AWS::SES::ConfigurationSet")
        destination = resources["MailSenderSesEventDestination"]
        self.assertEqual(destination["Type"], "AWS::SES::ConfigurationSetEventDestination")
        self.assertEqual(
            set(destination["Properties"]["EventDestination"]["MatchingEventTypes"]),
            {"SEND", "DELIVERY", "BOUNCE", "COMPLAINT", "REJECT", "DELIVERY_DELAY"},
        )

        connection = resources["MailSenderEventConnection"]["Properties"]
        self.assertEqual(connection["AuthorizationType"], "API_KEY")
        auth = connection["AuthParameters"]["ApiKeyAuthParameters"]
        self.assertEqual(auth["ApiKeyName"], "Authorization")
        self.assertEqual(
            auth["ApiKeyValue"]["Fn::Sub"],
            "Bearer {{resolve:secretsmanager:${EventTokenSecretArn}:SecretString}}",
        )
        self.assertNotIn("MAILSENDER_EVENT_TOKEN", json.dumps(template))

        api_destination = resources["MailSenderApiDestination"]["Properties"]
        self.assertEqual(api_destination["HttpMethod"], "POST")
        self.assertEqual(
            api_destination["InvocationEndpoint"],
            "https://api.mailsender.goodmorning.mx/v1/events/ses",
        )
        role = resources["MailSenderEventInvokeRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"][0]
        self.assertEqual(role["Action"], "events:InvokeApiDestination")
        self.assertEqual(role["Resource"], {"Fn::GetAtt": ["MailSenderApiDestination", "Arn"]})
        rule = resources["MailSenderSesEventRule"]["Properties"]
        self.assertEqual(rule["Targets"][0]["RetryPolicy"]["MaximumEventAgeInSeconds"], 86400)
        self.assertIn("Email Complaint Received", rule["EventPattern"]["detail-type"])
        self.assertEqual(
            rule["EventPattern"]["detail"]["mail"]["tags"]["ses:configuration-set"],
            ["goodmorning-mailsender-production"],
        )


if __name__ == "__main__":
    unittest.main()
