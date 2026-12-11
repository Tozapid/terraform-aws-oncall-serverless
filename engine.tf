# The escalation engine (lambda/engine.py). Nothing runs on a schedule: an
# alert that is raised, acknowledged, escalated or closed starts the engine
# at once (the API invokes it in the background), and the engine sets a
# one-off timer of EventBridge Scheduler, schedule alert-<number> in the group
# <name>, for the next thing due: the next notification rule of a user or the
# next step of the escalation policy. The timer calls the engine with this
# role and deletes itself. A heartbeat monitor keeps a timer hb-<id> the same
# way, for the moment it expires. With no open alerts nothing runs at all.

resource "aws_scheduler_schedule_group" "engine" {
  name = local.schedule_group
}

resource "aws_cloudwatch_log_group" "engine" {
  #checkov:skip=CKV_AWS_158:CloudWatch's own encryption is enough for these logs. A customer managed key would add a monthly charge.
  #checkov:skip=CKV_AWS_338:Thirty days is enough for this app and keeps the log bill small.
  name              = "/aws/lambda/${local.engine_function}"
  retention_in_days = 30
}

resource "aws_lambda_function" "engine" {
  #checkov:skip=CKV_AWS_50:X-Ray is disabled to avoid extra cost on a low-traffic app.
  #checkov:skip=CKV_AWS_115:Reserved concurrency is left to the account pool.
  #checkov:skip=CKV_AWS_116:A failed run is logged; the timer of the alert is set again by the next run, and the API starts one on every change.
  #checkov:skip=CKV_AWS_117:The function calls public AWS endpoints and the webhooks of the users and channels.
  #checkov:skip=CKV_AWS_173:Environment values are names and addresses, not secrets.
  #checkov:skip=CKV_AWS_272:Code signing is not used for this internal function.
  function_name = local.engine_function
  role          = aws_iam_role.lambda.arn
  runtime       = local.python_runtime
  architectures = ["arm64"]
  handler       = "engine.handler"
  memory_size   = 256
  # A step with many people and slow webhooks.
  timeout = 120

  filename         = data.archive_file.code.output_path
  source_code_hash = data.archive_file.code.output_base64sha256

  environment {
    variables = local.common_environment
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.engine.name
  }

  depends_on = [aws_iam_role_policy.lambda]

  lifecycle {
    precondition {
      condition     = !local.email || (local.custom_domain && endswith(var.sender_address, "@${var.domain_name}"))
      error_message = "sender_address has to be on domain_name, which the stack makes an SES identity."
    }
  }
}

# A run is not retried: a retry could send a notification twice. The next
# timer, or the next change of the alert, runs the engine again.
resource "aws_lambda_function_event_invoke_config" "engine" {
  function_name          = aws_lambda_function.engine.function_name
  maximum_retry_attempts = 0
}

data "aws_iam_policy_document" "engine_scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "engine_scheduler" {
  name               = "${local.name}-engine-scheduler"
  assume_role_policy = data.aws_iam_policy_document.engine_scheduler_assume.json
}

resource "aws_iam_role_policy" "engine_scheduler" {
  name = "${local.name}-engine-scheduler"
  role = aws_iam_role.engine_scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = aws_lambda_function.engine.arn
    }]
  })
}

# The bot token goes into SSM, not into the environment of the functions.
resource "aws_ssm_parameter" "telegram" {
  #checkov:skip=CKV_AWS_337:The AWS managed SSM key is enough for the bot token.
  count = local.telegram ? 1 : 0

  name        = local.telegram_parameter
  description = "Token of the Telegram bot that sends the alerts."
  type        = "SecureString"
  value       = var.telegram_bot_token
}
