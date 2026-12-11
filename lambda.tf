resource "aws_cloudwatch_log_group" "lambda" {
  #checkov:skip=CKV_AWS_158:CloudWatch's own encryption is enough for these logs. A customer managed key would add a monthly charge.
  #checkov:skip=CKV_AWS_338:Thirty days is enough for this app and keeps the log bill small.
  name              = "/aws/lambda/${local.api_function}"
  retention_in_days = 30
}

# The code without the tests, for the API and the engine alike. In the stack
# root, as in the other stacks: CI carries the files a plan makes to the
# apply job, but nothing under .terraform/. Git ignores it.
locals {
  code_files = ["oncall.py", "store.py", "oncall_time.py", "engine.py", "notify.py", "ingest.py", "sns_message.py"]
}

data "archive_file" "code" {
  type = "zip"

  dynamic "source" {
    for_each = local.code_files

    content {
      content  = file("${path.module}/lambda/${source.value}")
      filename = source.value
    }
  }

  output_path      = "${path.root}/.build/${local.name}-code.zip"
  output_file_mode = "0644"
}

locals {
  # What both functions need to know.
  common_environment = {
    PYTHON_LAZY_IMPORTS = local.python_lazy_imports
    TABLE_NAME          = aws_dynamodb_table.main.name
    SITE_URL            = local.site_url
    DEMO                = tostring(var.demo)
    ENGINE_FUNCTION     = local.engine_function
    SCHEDULE_GROUP      = local.schedule_group
    ENGINE_FUNCTION_ARN = "arn:aws:lambda:${local.region}:${local.account_id}:function:${local.engine_function}"
    ENGINE_ROLE_ARN     = local.engine_scheduler_role
    ALERT_RETENTION     = tostring(var.alert_retention_days)
    MESSAGE_LOG_DAYS    = tostring(var.message_log_days)
    # The ways out that this site offers; empty turns one off.
    SENDER             = local.email ? var.sender_address : ""
    SMS_ORIGINATION    = local.sms ? var.sms_origination_identity : ""
    VOICE_ORIGINATION  = local.voice ? var.voice_origination_identity : ""
    TELEGRAM_PARAMETER = local.telegram ? local.telegram_parameter : ""
    WEBHOOKS           = tostring(local.webhooks)
    SNS_TOPICS         = local.sns ? join(",", var.sns_topic_arns) : ""
  }
}

resource "aws_lambda_function" "api" {
  #checkov:skip=CKV_AWS_50:X-Ray is disabled to avoid extra cost on a low-traffic app.
  #checkov:skip=CKV_AWS_115:Reserved concurrency is left to the account pool.
  #checkov:skip=CKV_AWS_116:This function is synchronous. Failures are returned to the caller.
  #checkov:skip=CKV_AWS_117:The function only calls public AWS endpoints and the release feed on GitHub.
  #checkov:skip=CKV_AWS_173:Environment values are resource names, not secrets.
  #checkov:skip=CKV_AWS_272:Code signing is not used for this internal function.
  function_name = local.api_function
  role          = aws_iam_role.lambda.arn
  runtime       = local.python_runtime
  architectures = ["arm64"]
  handler       = "oncall.handler"
  memory_size   = 512
  timeout       = 29

  filename         = data.archive_file.code.output_path
  source_code_hash = data.archive_file.code.output_base64sha256

  environment {
    variables = merge(local.common_environment, {
      # The demo only: what arm_reset needs to start the timer of the reset.
      RESET_SCHEDULE_NAME = local.reset ? local.reset_schedule_name : ""
      RESET_DELAY_HOURS   = tostring(var.reset_delay_hours)
      RESET_FUNCTION_ARN  = local.reset ? local.reset_function_arn : ""
      RESET_ROLE_ARN      = local.reset ? local.reset_scheduler_role_arn : ""
      VERSION             = local.version
      RELEASES_REPOSITORY = var.releases_repository
      USER_POOL_ID        = aws_cognito_user_pool.main.id
      ADMIN_GROUP         = aws_cognito_user_group.admins.name
    })
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.lambda.name
  }

  depends_on = [aws_iam_role_policy.lambda]
}
