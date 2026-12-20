# On call

On-call scheduling and alert escalation of your own, running serverless on AWS: services that take alerts from Grafana, Prometheus Alertmanager, Amazon SNS (CloudWatch alarms, EventBridge), any script and heartbeat monitors; escalation policies of steps; rotations and schedules with overrides; users who are notified by email, SMS, voice call, Telegram or webhook until someone acknowledges; Slack, Telegram, webhook and SNS channels. It does what [GoAlert](https://github.com/target/goalert) does, and its integration addresses take what GoAlert's take, so a monitoring system moves over by changing an address.

Everything is Terraform and AWS managed services: no servers and no database to keep running. The escalation engine runs only when something is due, so an installation costs cents a month plus the SMS and calls it sends (see [Cost](#cost)).

## Demo

**<https://d36zd33mg2b11d.cloudfront.net>**

The demo is **static files**: the real page of [`web/`](web) with no server behind it, so nothing has to wake up and no sign-in is asked. Raise an alert and watch it walk its escalation policy, acknowledge, close and escalate, change services, policies, rotations and schedules, add an override, edit the contact methods, switch the language: the answers of the API, the escalations and who is on call are worked out in your browser ([`demo/web/api.js`](demo/web/api.js)) over the examples of [`seed/seed.json`](seed/seed.json). **Nothing is sent**: the message log in the settings shows what would have gone out. The addresses of the integration keys, heartbeat monitors and calendars are there to look at; nothing answers them. What you change stays in your browser; **Start over** at the bottom of the page brings the examples back. Every section of the settings is there to look at and click through: the password, two-factor authentication and the backups answer "Not available in the demo" to a change.

## Features

- **Alerts**: unacknowledged, acknowledged or closed, each with a log of everything that happened to it: created, notified whom and how, escalated, acknowledged, closed, failed sends. The list filters by status, by service and by favourite services, and searches. Several alerts are acknowledged, escalated or closed at once; closed alerts page back to `alert_retention_days`.
- **Deduplication**: an alert with the dedup key of an open one (by default its summary and details) does not raise a new one; `action=close` with the key closes it.
- **Services**, each with an escalation policy, **maintenance mode** for 1, 4 or 24 hours (alerts are raised, nobody is notified), favourites, who is on call at each step now, and:
  - **integration keys**: the generic API, Grafana and Prometheus Alertmanager, at the addresses GoAlert uses, and Amazon SNS: an HTTPS subscription of a topic, checked by the signature of SNS (see [Amazon SNS](#amazon-sns));
  - **heartbeat monitors**: a job calls the address at least once per interval; when it does not, an alert is raised, and its next call closes the alert.
- **Escalation policies**: steps with a wait in minutes, each notifying users, the people on call in a schedule or rotation, and channels; repeated up to five times from the first step. Escalating by hand moves to the next step at once.
- **Rotations**: hourly, daily or weekly, of any length, handing off at a wall-clock time in their own time zone (daylight saving time included); reorder the participants, make one active, see the next shifts.
- **Schedules**: rules by days of the week and hours in the schedule's time zone (also over midnight) that put users and rotations on call; **overrides** add someone, take someone off or put someone in another's place for a while; a timeline of two weeks.
- **Users**: contact methods (email, SMS, voice call, Telegram, webhook), each verified by a code; **notification rules** with a delay ("SMS at once, a call after 5 minutes"); status updates when an alert they were told about is acknowledged or closed; a **calendar subscription** of their shifts for Google, Apple or Outlook; who is on call now.
- **Channels**: Slack (an incoming webhook), Telegram groups, webhooks and Amazon SNS topics, as targets of a step. An SNS channel also gets the acknowledgement and the closing of each alert it was sent.
- **A link in every notification** acknowledges or closes the alert without a sign-in; the Telegram messages carry the buttons.
- **Settings**: language (English, Russian), password and two-factor authentication (TOTP), and for administrators the users (invite, administrator, new password, reset of 2FA, disable, delete) and the message log; the version and the releases after it.

## How it works

```mermaid
flowchart LR
  B[Browser] --> CF[CloudFront]
  CF -->|page| WEB[(S3: page)]
  CF -->|/api/*| API[API Gateway] --> L[Lambda: API]
  B -->|sign in| COG[Cognito]
  M[Grafana, Alertmanager, scripts] -->|/api/v2/...| API
  L <--> DB[(DynamoDB)]
  L -->|alert raised, acknowledged| E[Lambda: engine]
  L & E -->|one-off timer per alert| S[EventBridge Scheduler] -->|due| E
  E <--> DB
  E --> SES[SES: email]
  E --> SMS[End User Messaging: SMS, voice]
  E --> TG[Telegram, Slack, webhooks]
  E -->|Publish| SNSO[SNS topics]
  SNSI[SNS topic: CloudWatch, EventBridge] -->|HTTPS subscription| API
```

| Part | Service |
| --- | --- |
| Page | S3 + CloudFront, on its own domain or on the `*.cloudfront.net` address |
| Sign-in | Cognito user pool, no self sign-up, optional TOTP; group `admins` |
| API | API Gateway HTTP API with a Cognito JWT authorizer, Lambda `lambda/oncall.py` (Python, arm64); the integrations, the link of a notification and the calendar feed take a token of their own instead |
| Data | DynamoDB on demand, one table and one index: services, policies, rotations, schedules, overrides, users, contact methods, rules, alerts and their logs, the message log; closed alerts expire by TTL |
| Escalation | `lambda/engine.py`, started by the API and by one-off EventBridge Scheduler timers (`engine.tf`) |
| Email | SES, from `sender_address` on `domain_name` (Easy DKIM, MAIL FROM, DMARC) |
| SMS and calls | AWS End User Messaging SMS and voice, from `sms_origination_identity` and `voice_origination_identity` |
| Telegram | a bot of yours; its token is an SSM SecureString |

### Escalation

Nothing polls. When an alert is raised, the API starts the engine for it. The engine works out what is due now: the step it is at, who that step reaches (users, the people on call in its schedules and rotations, at this moment), which of their notification rules are due, and the channels. It saves the alert's escalation state with a version check, so two runs never send the same notification twice, and only then sends. Then it sets one timer in EventBridge Scheduler for the next thing due (a delayed rule, the next step, a repeat), named after the alert and the time. A timer deletes itself when it has run. Acknowledging or closing deletes the timer and sends the status updates. A heartbeat monitor works the same way: each call moves its timer, and a timer that goes off raises the alert.

An EventBridge Scheduler timer costs $1 per million runs, and the first 14 million a month are free.

### Integrations

A key belongs to a service; its address carries its token:

| Type | Address | Takes |
| --- | --- | --- |
| Generic API | `<site>/api/v2/generic/incoming?token=<key>` | `summary`, `details`, `dedup`, `action=close` as query parameters, a form or JSON |
| Grafana | `<site>/api/v2/grafana/incoming?token=<key>` | a Grafana webhook contact point; resolved alerts close |
| Prometheus Alertmanager | `<site>/api/v2/prometheusalertmanager/incoming?token=<key>` | an Alertmanager webhook receiver; resolved alerts close |
| Amazon SNS | `<site>/api/v2/sns/incoming?token=<key>` | an HTTPS subscription of a topic (not raw delivery); see [Amazon SNS](#amazon-sns) |
| Heartbeat | `<site>/api/v2/heartbeat/<token>` | `GET` or `POST`, nothing else |

The token may also come as `Authorization: Bearer <key>`. These are the paths of GoAlert, so a monitoring system set up for GoAlert needs only the new host and key.

```bash
curl -X POST '<site>/api/v2/generic/incoming?token=<key>' -d summary='Disk full on db-1' -d details='/var at 98%' -d dedup=db-1-disk
```

## Use the module

The root of this repository is the module. It makes no providers: the caller passes `aws` (the region of everything but CloudFront) and `aws.global` (`us-east-1`, CloudFront and its certificate). Every release of [`CHANGELOG.md`](CHANGELOG.md) is a tag `vX.Y.Z`; a site takes a newer version by a newer `version` (or `ref`), and Settings → Version shows the version of the module and the releases after it.

```hcl
module "oncall" {
  source  = "Tozapid/oncall-serverless/aws"
  version = "0.1.0"

  providers = {
    aws        = aws
    aws.global = aws.global
  }

  name              = "oncall"
  domain_name       = "oncall.example.com"
  route53_zone_name = "example.com"
  admin_email       = "you@example.com"
  sender_address    = "alert@oncall.example.com"

  sms_origination_identity   = "<phone number id>"
  voice_origination_identity = "<phone number id>"
  telegram_bot_token         = var.telegram_bot_token
}
```

[`examples/production/main.tf`](examples/production/main.tf) is that with its providers and backend. The inputs:

| Variable | Default | What it is |
| --- | --- | --- |
| `name` | — | Prefix of every resource name; bucket names add the account id |
| `admin_email` | — | The first user, an administrator |
| `admin_password` | `""` | Its permanent password; empty: Cognito mails a temporary one |
| `domain_name`, `route53_zone_name` | `""` | The page's name and its public Route 53 zone; empty: the `*.cloudfront.net` address |
| `sender_address` | `""` | From address of the alert mails and codes, on `domain_name`; empty: no email |
| `ses_identity` | `true` | The module makes `domain_name` the SES identity (`ses.tf`); `false` when the caller manages it |
| `sms_origination_identity` | `""` | Phone number, sender id or pool of End User Messaging for SMS; empty: no SMS |
| `voice_origination_identity` | `""` | Phone number or pool that can make voice calls; empty: no calls |
| `telegram_bot_token` | `""` | Token of a Telegram bot; empty: no Telegram |
| `sns_topic_arns` | `[]` | SNS topics the channels may publish to; empty: no SNS channels (receiving needs nothing) |
| `alert_retention_days`, `message_log_days` | `180`, `30` | How long closed alerts and the message log are kept |
| `demo` | `false` | Public demo: the sign-in published and filled in, nothing sent, no password change or two-factor authentication, read-only administration |
| `access_logs_bucket` | `""` | Bucket of the CloudFront access logs |
| `site_backup` | `false` | Backups of the whole site to `<name>-backups-<account>` (see [Backups](#backups)) |
| `releases_repository` | `Tozapid/terraform-aws-oncall-serverless` | The releases Settings → Version compares with; empty: no check |

Slack channels and webhooks need nothing from the module. The zips of the functions are built at plan time in `.build/` of the root module.

The domain needs a public Route 53 zone in the same account, where the module validates the certificate and writes the alias records. With `sender_address`, it makes `domain_name` an SES identity: Easy DKIM, a MAIL FROM domain `mail.<domain_name>` and DMARC, in the same zone. A new SES account is in the sandbox and mails only verified addresses: ask AWS for production access. Sign in with the temporary password Cognito mails to `admin_email` and invite the others in Settings → Users.

### SMS and voice calls

AWS End User Messaging (`pinpoint-sms-voice-v2`) sends them from an origination identity that you request in its console: a toll-free or 10DLC number for the United States, a long code or a sender id elsewhere. A number that can make voice calls serves both. The account starts in the SMS sandbox, which reaches only verified destination numbers, and with a monthly spending limit of $1: ask for production access and a higher limit. Every message and call is paid by the destination country.

### Amazon SNS

**Receiving.** Add a key of the type Amazon SNS to a service and subscribe its address to the topic:

```bash
aws sns subscribe --topic-arn <topic ARN> --protocol https --notification-endpoint '<address of the key>'
```

SNS sends the confirmation first; the function checks its signature and confirms the subscription by itself, and the key takes only that topic from then on. Each message is checked against the signature of SNS (the certificate comes only from `sns.<region>.amazonaws.com`), so a key whose address leaked still takes nothing but messages of its topic. What a message raises:

| Message | Alert |
| --- | --- |
| A CloudWatch alarm | `ALARM` raises one per alarm, `OK` closes it, `INSUFFICIENT_DATA` does nothing |
| An EventBridge event | its detail type and resources, the event as JSON in the details |
| JSON with `summary` | as the generic API: `details`, `dedup`, `action=close` |
| Any other text | the subject, or the first line, and the text |

A topic in another account works as well: SNS delivers over HTTPS to any address. The module needs no setting for it.

**Sending.** List the topics in `sns_topic_arns`; the role of the functions may publish only to those, and a channel takes only one of them. A step that targets the channel publishes each alert, and the channel also gets its acknowledgement and closing. The message is the JSON of a webhook (`type`, `text`, `alert` with its id, status, service and links) for SQS, Lambda and HTTPS subscribers, text for email and SMS subscribers, with the message attributes `type`, `status`, `service` and `alert` for subscription filters. A FIFO topic gets the alert as its message group. A topic in another account needs a topic policy that lets the role publish, and a topic encrypted with a customer managed KMS key needs that key to let the role use it.

### Telegram

Create a bot with [@BotFather](https://t.me/BotFather) and pass its token. A user writes `/start` to the bot and adds their chat id as a contact method; a group or channel the bot is in becomes a channel by its id or `@name`. The messages carry the buttons Acknowledge and Close.

### The demo

[`demo/`](demo) is the root module of the public demo, and it does **not** deploy the module: only a private bucket and a CloudFront distribution (`demo/site.tf`) at its CloudFront address. It serves `web/` as it is, with two changes: `index.html` loads `demo/web/kit.js` and `demo/web/api.js` in place of the Cognito library, and `config.js` carries the examples. `kit.js`, the same in every `*-serverless` module, stands in for the sign-in, answers `/api` and keeps the changes in the browser; `api.js` holds the rules of this API. **A change of the API that the page relies on goes into `demo/web/api.js` too.** No Lambda, API Gateway, Cognito or DynamoDB.

The demo used to be the module itself. `demo/moved.tf` keeps its bucket and distribution, and so its address; the rest is destroyed. The CI refuses a plan that destroys a data bucket, the table or the user pool, so the first apply after this change is done by hand ([From a workstation](#from-a-workstation)).

The module keeps the input `demo` for anyone who wants a public demo with a server; nothing resets its data.

## Deploy

### What you need

1. An S3 bucket for Terraform state (the S3 backend with the native lockfile, Terraform 1.10+).
2. The GitHub OIDC provider in the AWS account and a role for this repository that trusts only jobs of the GitHub environment `demo`. Its permissions: everything named with the `name` prefix (`s3:*` on `arn:aws:s3:::oncall-serverless-*`, the table, functions, roles with `iam:PassRole`, log groups, SSM parameters, EventBridge Scheduler groups and schedules), API Gateway, Cognito and CloudFront (their ids are generated), log delivery for API access logs, and the state objects under the state key prefix. The demo needs no ACM, Route 53, SES or End User Messaging; production adds them.
3. In the GitHub repository: the environment `demo`, and the variables `AWS_ROLE_ARN` (the role) and `TF_STATE_BUCKET` (the state bucket). There are no secrets. Optionally `ACCESS_LOGS_BUCKET`.

### GitHub Actions

[`.github/workflows/terraform.yml`](.github/workflows/terraform.yml) only calls the shared workflow of [Tozapid/demo-ci-cd-skeleton](https://github.com/Tozapid/demo-ci-cd-skeleton), with `working_directory: demo`:

- every push and pull request: `terraform fmt` and `terraform validate` of `demo/` and, through `tests/module/`, of the module; the Lambda tests; the page's syntax check;
- pull requests from this repository: `terraform plan` in the environment `demo`;
- a preview of a pull request, by hand, as `oncall-serverless-pr<number>`;
- a push to `main` or a manual run: plan and apply in the environment `demo`;
- after `main` is deployed: the tag and the GitHub release of the newest `CHANGELOG.md` entry, once.

The jobs get AWS credentials from GitHub's OIDC token: no AWS key is stored anywhere.

### From a workstation

```bash
cd demo
terraform init \
  -backend-config="bucket=<state bucket>" \
  -backend-config="key=terraform-aws-oncall-serverless/terraform.tfstate" \
  -backend-config="region=eu-central-1"
terraform apply
```

## Backups

With `site_backup = true` (production; the demo shows the section with made-up backups) the module backs up the whole site to a bucket of its own, `<name>-backups-<account>` (`site-backup.tf`, encrypted with the AWS managed key `aws/s3`):

- the DynamoDB table, every item as DynamoDB JSON;
- the Cognito users with their attributes, groups and two-factor state, and the groups (Cognito gives no passwords and no authenticator secrets);
- the SSM parameters under `/<name>/`, those of the module and those put by hand, with their SecureString values.

Every backup is full: one archive, `backups/<name>-<version>-<id>.tar.gz` (the id is the UTC time it started, such as `20261215T030000Z`), with `table.jsonl`, `users.json`, `ssm.json` and `manifest.json`. It does not depend on any other backup: any one can be deleted or put back alone. Settings → Backups downloads it, and `tar -xzf` opens it. The state of each backup is in `state/<id>.json`; a long one goes up in parts over several invocations of the function. The incremental backups of the earlier versions (`backups/<id>/` and `blobs/`) are deleted after the first full one.

The function `<name>-site-backup` (`lambda/site_backup.py`, the same in every module of this family) runs on the EventBridge Scheduler schedule `<name>-site-backup`, every day at 03:00 UTC at first. Administrators change it in Settings → Backups: on or off, every few hours, every day, every week or every month, the time and the time zone, and how many backups to keep: the newest of each of the last days, weeks and months that have one (3, 3 and 3 at first, about three months back), and with backups every few hours of the last hours too; only periods no shorter than the backups count, so backups every week keep weeks and months, every month months. The function rewrites the schedule, and Terraform leaves its time alone. After each backup it deletes those no rule keeps (one backup often counts as a day, a week and a month at once), and a failed one once a newer backup is done or after 7 days. The section lists the backups with their state and size, takes one at once ("Back up now"), downloads one and deletes one.

Each backup names the version of the module it was made by (the column Version of the section, `version` in `manifest.json`): put it back into that version or a newer one, whose code reads the older records. A backup is put back by hand, from the bucket or from a downloaded archive, with [`scripts/restore_backup.py`](scripts/restore_backup.py) (Python 3 with boto3, the credentials of an administrator of the account). It restores only what it is told to:

```bash
scripts/restore_backup.py --bucket <name>-backups-<account> --list
scripts/restore_backup.py --bucket <name>-backups-<account> --backup latest --dry-run \
  --table <name> --wipe --ssm --pool <user pool id>
scripts/restore_backup.py --archive <name>-<version>-<id>.tar.gz --dry-run --table <name>
```

`--table` writes the items over those of the same key (`--wipe` first deletes those the backup does not have), `--ssm` overwrites the parameters, `--pool` makes the users and groups that are missing (Cognito mails them a temporary password; `--suppress-invitations` does not) and leaves existing users alone. A restored user signs in with a new password and pairs the authenticator again.

The bucket costs what it stores: the table and the users are kilobytes to megabytes. A daily backup is a few seconds of Lambda.

## Access and security

- `/api/*` takes only a Cognito token (JWT authorizer); the Lambda also wants a verified email in it. Every signed-in user sees the whole team, as in GoAlert; a user's contact methods and rules are changed by that user or an administrator.
- The public routes take a token of their own: `/api/v2/*` the integration key or the token of a heartbeat monitor, `/api/public/act` a link of a notification (valid 30 days, for one alert), `/api/calendar/*` a calendar token that the user can replace. Tokens are random 128-bit values.
- A contact method is notified only after it is verified with a code sent to it, so nobody can send alerts to someone else's phone.
- The Telegram token is an SSM SecureString; the functions may send mail only from `sender_address`.
- The page builds its DOM itself and its content security policy allows scripts only from itself and two pinned jsDelivr packages with subresource integrity.

## Tests

```bash
cd lambda && python3 -m unittest discover -v -p '*_test.py'
```

The tests use no network: DynamoDB, EventBridge Scheduler, Lambda and the senders are faked. They cover the times of rotations and schedules across daylight saving time, the escalation engine step by step, the API, the integrations and the examples of the static demo.

## Cost

| Service | Test environment (demo) | Production, light use* |
| --- | --- | --- |
| Lambda, EventBridge Scheduler, API Gateway, Cognito, CloudFront | — | free allowances |
| DynamoDB on demand, S3, CloudWatch Logs | — | a few cents |
| SES | — | $0.10 per 1,000 mails |
| SNS | — | the first million publishes a month free, then $0.50 a million; delivery to HTTPS free for the first 100,000 |
| End User Messaging | — | per message and minute, by country (from under $0.01 to over $0.10 an SMS), and a monthly fee per phone number |
| **Total** | **under $0.01 a month** | **under $1 a month plus SMS and calls** |

\* A team of ten, a few dozen alerts a day. Telegram, Slack, webhooks and email cost nothing or next to nothing, so they are the cheap way to be woken up; SMS and calls are best kept for a later step. A WAF web ACL is left out on purpose: it alone would cost about $5–6 a month. Prices change; check the AWS pricing pages for your region.

## Repository

| Path | What it is |
| --- | --- |
| `lambda.tf`, `iam.tf`, `lambda/oncall.py` | The API and its permissions |
| `lambda/store.py`, `lambda/oncall_time.py` | The table, and the times of rotations and schedules |
| `engine.tf`, `lambda/engine.py`, `lambda/notify.py` | The escalation engine, its timers and the senders |
| `lambda/ingest.py`, `lambda/sns_message.py` | The integrations: generic, Grafana, Alertmanager, SNS, and the signature of SNS |
| `ses.tf` | The SES identity of `domain_name` (production with `sender_address`) |
| `apigateway.tf`, `cognito.tf` | The API and the users |
| `dynamodb.tf`, `s3.tf` | The table and the page bucket |
| `cloudfront.tf`, `dns.tf`, `frontend.tf`, `web/` | The distribution, the domain, the page and its translations (`i18n.js`) |
| `seed/seed.json` | The examples of the static demo |
| `main.tf`, `terraform.tf`, `variables.tf`, `outputs.tf` | The module: its providers (`aws`, `aws.global`), inputs and outputs |
| `demo/` | The public demo: static files, with `demo/web/` in place of the API |
| `tests/module/` | A call of the module for `terraform validate` in the CI |
| `examples/production/` | A starting point for production |

## Limitations

- No mobile app and no push notifications: Telegram is the free way to get an alert on a phone.
- No two-way SMS: an SMS carries the link that acknowledges the alert, not a reply code.
- No GraphQL API and no Mattermost, Twilio or OIDC sign-in, which GoAlert also has.
- An EventBridge Scheduler timer fires within about a minute of its time; a wait is never shorter than 30 seconds.

## License

[MIT](LICENSE)
