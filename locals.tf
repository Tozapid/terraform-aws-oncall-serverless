locals {
  name       = var.name
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  web_bucket = "${local.name}-web-${local.account_id}"

  # The page on its own domain, or on the CloudFront address without one.
  custom_domain = var.domain_name != ""
  site_host     = local.custom_domain ? var.domain_name : aws_cloudfront_distribution.web.domain_name
  site_url      = "https://${local.site_host}"

  reset = var.reset_delay_hours > 0

  # What goes out. The demo runs the escalations and writes what it would
  # send into the message log, but sends nothing.
  email    = !var.demo && var.sender_address != ""
  sms      = !var.demo && var.sms_origination_identity != ""
  voice    = !var.demo && var.voice_origination_identity != ""
  telegram = !var.demo && var.telegram_bot_token != ""
  # Webhooks, Slack and Telegram go out over HTTPS from the engine.
  webhooks = !var.demo
  # SNS topics the engine may publish to, as channels.
  sns = !var.demo && length(var.sns_topic_arns) > 0
  # The SES identity of domain_name, unless the caller manages it.
  ses_identity = local.email && var.ses_identity

  # Every function runs on one Python. Its imports are lazy (PEP 810): a
  # module loads when first used, so a cold start skips the modules a
  # request does not need.
  python_runtime      = "python3.15"
  python_lazy_imports = "all"

  # The version of this deployment: the newest entry of CHANGELOG.md.
  version = regex("(?m)^## (v[0-9]+\\.[0-9]+\\.[0-9]+)(?:\\s|$)", file("${path.module}/CHANGELOG.md"))[0]

  api_function    = "${local.name}-api"
  engine_function = "${local.name}-engine"
  # The timers of the escalations and of the heartbeat monitors: one-off
  # schedules of EventBridge Scheduler in a group of their own (engine.tf).
  schedule_group        = local.name
  engine_scheduler_role = "arn:aws:iam::${local.account_id}:role/${local.name}-engine-scheduler"
  telegram_parameter    = "/${local.name}/telegram-bot-token"

  csp = join("; ", [
    "default-src 'self'",
    # Only the two libraries of the page, not all of jsDelivr.
    "script-src 'self' https://cdn.jsdelivr.net/npm/amazon-cognito-identity-js@6.3.15/ https://cdn.jsdelivr.net/npm/qrcode-generator@1.4.4/",
    "style-src 'self'",
    "img-src 'self' data:",
    "connect-src 'self' https://cognito-idp.${local.region}.amazonaws.com",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ])
}
