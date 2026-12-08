# Mail Sender SES production setup

Mail Sender production remains disabled until SES identity, DNS, permissions,
event delivery, and a controlled send/bounce have been verified. The Factory
production manifest keeps `MAIL_SENDING_ENABLED=false` and
`MAIL_TRANSPORT=disabled` while declaring the worker-only SES runtime contract.

## Runtime bindings

Set these secrets in the Factory GitHub `production` environment:

- `GOODMORNING_MANAGED_MAILSENDER_PRODUCTION_AWS_ACCESS_KEY_ID`
- `GOODMORNING_MANAGED_MAILSENDER_PRODUCTION_AWS_SECRET_ACCESS_KEY`

Factory injects them only into `mailsender-worker-prod` through managed secret
bindings. The credentials are optional until created, so an empty binding does
not prevent the disabled production service from reconciling. Never add these
values to the API, frontend, a manifest, or repository variables.

The worker uses `us-east-1` and the SES configuration set
`goodmorning-mailsender-production`. Its IAM principal must have only
`ses:SendEmail`, scoped to both the `notify.goodmorning.mx` identity and the
`goodmorning-mailsender-production` configuration set in `us-east-1`, and
restricted with `ses:FromAddress` to that sender domain. Start from
[`production/mailsender-ses-sending-policy.template.json`](../production/mailsender-ses-sending-policy.template.json)
and replace the account ID placeholder before attaching the policy. Do not
grant SES identity management, account configuration, or wildcard SES
permissions to the runtime principal.

## SES event path

The worker includes the configured Configuration Set on every SES API send.
Configure that set to publish `SEND`, `DELIVERY`, `BOUNCE`, and `COMPLAINT`
events to EventBridge. Route those events to
`https://api.mailsender.goodmorning.mx/v1/events/ses` through an authenticated
HTTPS API destination. Use the production `MAILSENDER_EVENT_TOKEN` as a Bearer
credential; retrieve it through the approved Coolify API workflow and never log
it. Mail Sender stores EventBridge event IDs idempotently and distinguishes SES
acceptance from recipient delivery.

`production/mailsender-ses-events.template.json` provisions the configuration
set, its SES EventBridge event destination, a rule filtered to that
configuration set, the authenticated API destination, and an invocation role
limited to that API destination. Before deploying the stack:

1. Copy the production `MAILSENDER_EVENT_TOKEN` from the approved Coolify secret
   read workflow into an AWS Secrets Manager secret. Store the token as the
   entire `SecretString`; do not put it in a shell command, CloudFormation
   parameter value, or GitHub file.
2. Validate the template with
   `aws cloudformation validate-template --region us-east-1
   --template-body file://production/mailsender-ses-events.template.json`.
3. Set `EVENT_TOKEN_SECRET_ARN` to the non-secret ARN from Secrets Manager and
   deploy it with:

   ```sh
   aws cloudformation deploy \
     --region us-east-1 \
     --template-file production/mailsender-ses-events.template.json \
     --stack-name goodmorning-mailsender-ses-events \
     --capabilities CAPABILITY_IAM \
     --parameter-overrides EventTokenSecretArn="$EVENT_TOKEN_SECRET_ARN"
   ```

   The stack's provisioning role needs `secretsmanager:GetSecretValue` on only
   that token secret, in addition to the CloudFormation resource permissions.
4. Confirm the stack outputs, SES configuration set destination, EventBridge
   rule, API destination, and successful authenticated HTTPS invocation before
   running a controlled send. The rule matches only SES events tagged with
   `goodmorning-mailsender-production`.

The template does not enable Mail Sender delivery. If the event rule must be
rolled back, disable the rule first; this stops event delivery without
changing message data or the SES identity. Keep the stack and configuration set
in place while any production sender references that configuration set.

## DNS and release gate

Create the SES identity for `notify.goodmorning.mx` in `us-east-1`, publish the
identity verification and DKIM records returned by SES, and publish a DMARC
TXT policy for the same domain. Verify DNS propagation and SES production access
before attempting a controlled test send. Use the SES mailbox simulator for a
bounce test. Keep production delivery disabled until the message and bounce are
visible in the operator panel and duplicate events remain idempotent.

The DNS records are account-specific and must be obtained from the SES identity
response; do not copy placeholder or example DKIM values into DNS.
