# Changelog

## v0.6.0

### Changed

- The public demo is static files on S3 and CloudFront (`demo/`): the page of `web/`, with the answers of the API made in the visitor's browser (`demo/web/`). It no longer deploys the module.
- Settings: the password and two-factor authentication share one tab, Password and 2FA, as in the other `*-serverless` modules.

### Removed

- The reset of the demo: the function `<name>-reset`, its schedule, roles, log group and SSM parameter, and the input `reset_delay_hours`. A site that sets `reset_delay_hours` takes the line out; one that does not has nothing to do.

### Fixed

- The shifts of a schedule are drawn along the hours again: the content security policy of the page blocked the styles that place them.
- The list of the users shows "on call" and the schedules; it showed `[object HTMLSpanElement]`.

## v0.5.0

### Changed

- Every backup is full: one archive, `backups/<name>-<version>-<date>.tar.gz`, that holds the table, the users, the parameters and `manifest.json`, whatever the other backups hold. Before, a backup was a folder of separate objects, `backups/<id>/`. The archive goes up in parts (S3 multipart upload), over several invocations of the function for a big site; its state is in `state/<id>.json`. The column of the size in Settings → Backups is now the size of the archive.
- `scripts/restore_backup.py` reads the archive, from the bucket (`--backup`) or a downloaded copy (`--archive`).
- The function gets `SITE_NAME` for the name of the archive, and `s3:AbortMultipartUpload` on the backup bucket in place of the tagging permissions it no longer needs.
- The first backup after the upgrade deletes the incremental backups of the earlier versions; nothing to do by hand. The bucket then holds one archive for each backup kept.
- Settings → Backups lists the backups in two lines each, when and how, then what it holds and its size, with the buttons on the right (under it on a narrow screen), in place of a table too wide for the dialog.
- Backups are kept grandfather-father-son: after each backup stays the newest of each of the last 3 days, 3 weeks and 3 months that have one (and, with backups every few hours, of the last 3 hours), the rest is deleted; only periods no shorter than the backups count (every week: weeks and months; every month: months). Settings → Backups sets the numbers, 0 to 100 each, and offers only those periods, and shows in the list what each backup is kept as. The settings Keep, days and Keep at least are gone (`retention_days` and `keep_min` in `settings.json` are ignored). A failed backup goes once a newer one is done, or after 7 days.

### Added

- Settings → Backups downloads a backup: a link to its archive in S3, valid for an hour.

## v0.4.0

### Added

- A loading indicator (`web/loading.js`, `web/loading.css`). A site nobody has opened for a while answers slowly, a cold start of the Lambda functions and Cognito, and the page looked stuck for those seconds: now a spinner holds the page until it starts, a bar runs along the top while a request to the API or to Cognito takes longer than 0.3 s, and after 2.5 s a note says the server is waking up (in the language of the page). A quick request shows nothing; with reduced motion the bar pulses instead of running.

## v0.3.0

### Added

- Each backup names the version of the module that made it (`version` in `manifest.json`, `APP_VERSION` of the function `<name>-site-backup`): Settings → Backups shows it in the column Version and the version of the site above the settings, and `scripts/restore_backup.py` prints it in `--list` and before a restore. A backup goes back into that version or a newer one.

### Fixed

- Settings → Backups showed the word null where the demo note was not shown.
- The section names the SSM path and the file buckets of the stack itself, which `config.js` now carries (`backupContents`), instead of `/<name>/`.

## v0.2.0

### Added

- `site_backup`: backups of the whole site to a bucket of the module, `<name>-backups-<account>` (`site-backup.tf`, `lambda/site_backup.py`): the table, the Cognito users and groups, the files and the SSM parameters under `/<name>/`. Administrators set how often, when and how long to keep them in Settings → Backups, take one at once and delete one; `scripts/restore_backup.py` puts a backup back (README, Backups). Off by default; the demo shows the section turned off.

## v0.1.1

### Fixed

- The timer of the demo reset (`<name>-reset`) is made in the schedule group of the stack instead of the `default` group, so that `terraform destroy` deletes a waiting one with the group; before, it stayed in the account until it ran against a deleted function. The reset still wipes the timers of the engine and leaves its own timer alone.

## v0.1.0

### Added

- Alerts: raised by the integrations of a service, by a heartbeat monitor or by hand; unacknowledged, acknowledged or closed; deduplicated by a dedup key (or by summary and details), with a log of everything that happened to each. The list filters by status, service and favourite services and searches; several alerts are acknowledged, escalated or closed at once.
- Services with an escalation policy, maintenance mode (1, 4 or 24 hours), favourites, integration keys and heartbeat monitors. The keys take what GoAlert's take: the generic API (`/api/v2/generic/incoming`), Grafana (`/api/v2/grafana/incoming`) and Prometheus Alertmanager (`/api/v2/prometheusalertmanager/incoming`); resolved alerts close by themselves.
- Escalation policies: steps with a wait, targets (users, schedules, rotations, channels), repeats.
- Rotations, hourly, daily or weekly, of any length, with a hand-off at a wall-clock time in their time zone, "make active" and the next shifts.
- Schedules: rules by days and hours in their time zone (also over midnight) for users and rotations, overrides (add, remove, replace), a timeline of two weeks, and who is on call now.
- Users with contact methods (email, SMS, voice calls, Telegram, webhook), verified by a code, and notification rules with a delay; status updates on acknowledge and close; a calendar subscription of their shifts (iCalendar).
- Channels: Slack (incoming webhook), Telegram groups, webhooks and Amazon SNS topics (`sns_topic_arns`), as targets of a step; an SNS channel also gets the acknowledgement and closing of the alert.
- Amazon SNS integration keys (`/api/v2/sns/incoming`): an HTTPS subscription confirms itself and binds the key to its topic; every message is checked by the signature of SNS. CloudWatch alarms raise and close alerts, EventBridge events and any text raise them.
- Every notification carries a link that acknowledges or closes the alert without a sign-in.
- The escalation engine (`engine.tf`, `lambda/engine.py`) runs only when something is due: a one-off timer of EventBridge Scheduler per alert and per heartbeat monitor.
- Settings: language (English, Russian), password, two-factor authentication, users and the message log for administrators, and the version against the releases.
- The public demo in `demo/`: the escalations run and send nothing, the message log shows what would have gone out, and six hours after a change everything goes back to the examples of `seed/seed.json`.
