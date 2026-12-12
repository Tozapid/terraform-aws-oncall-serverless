data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

# One role for the API and the engine: the API raises, acknowledges and
# closes alerts and sends the verification codes and test messages that the
# engine sends too.
data "aws_iam_policy_document" "lambda" {
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.lambda.arn}:*", "${aws_cloudwatch_log_group.engine.arn}:*"]
  }

  statement {
    sid = "Table"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:BatchGetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:DeleteItem",
      "dynamodb:Query",
      "dynamodb:BatchWriteItem",
      "dynamodb:TransactWriteItems",
    ]
    resources = [aws_dynamodb_table.main.arn, "${aws_dynamodb_table.main.arn}/index/*"]
  }

  # The timers of the alerts and the heartbeat monitors (engine.tf).
  statement {
    sid = "Timers"
    actions = [
      "scheduler:CreateSchedule",
      "scheduler:UpdateSchedule",
      "scheduler:DeleteSchedule",
      "scheduler:GetSchedule",
    ]
    resources = ["arn:aws:scheduler:${local.region}:${local.account_id}:schedule/${local.schedule_group}/*"]
  }

  statement {
    sid       = "PassTheEngineRole"
    actions   = ["iam:PassRole"]
    resources = [local.engine_scheduler_role]

    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["scheduler.amazonaws.com"]
    }
  }

  # The API starts the engine in the background after a change of an alert.
  statement {
    sid       = "StartTheEngine"
    actions   = ["lambda:InvokeFunction"]
    resources = ["arn:aws:lambda:${local.region}:${local.account_id}:function:${local.engine_function}"]
  }

  # In the SES sandbox the recipient has to be a verified identity too.
  dynamic "statement" {
    for_each = local.email ? [var.sender_address] : []

    content {
      sid       = "SendMail"
      actions   = ["ses:SendEmail"]
      resources = ["arn:aws:ses:${local.region}:${local.account_id}:identity/*"]

      condition {
        test     = "StringEquals"
        variable = "ses:FromAddress"
        values   = [statement.value]
      }
    }
  }

  dynamic "statement" {
    for_each = local.sms || local.voice ? [1] : []

    content {
      sid = "SendSmsAndCalls"
      actions = [
        "sms-voice:SendTextMessage",
        "sms-voice:SendVoiceMessage",
      ]
      resources = ["*"]
    }
  }

  # Only the topics listed: a channel cannot point the engine at another one.
  # A topic encrypted with a customer managed KMS key also needs that key's
  # policy to let this role use it (kms:GenerateDataKey*, kms:Decrypt).
  dynamic "statement" {
    for_each = local.sns ? [1] : []

    content {
      sid       = "PublishToTopics"
      actions   = ["sns:Publish"]
      resources = var.sns_topic_arns
    }
  }

  dynamic "statement" {
    for_each = local.telegram ? [1] : []

    content {
      sid       = "TelegramToken"
      actions   = ["ssm:GetParameter"]
      resources = [aws_ssm_parameter.telegram[0].arn]
    }
  }

  statement {
    sid = "ManageUsers"
    actions = [
      "cognito-idp:ListUsers",
      "cognito-idp:ListUsersInGroup",
      "cognito-idp:AdminGetUser",
      "cognito-idp:AdminSetUserMFAPreference",
      "cognito-idp:AdminCreateUser",
      "cognito-idp:AdminDeleteUser",
      "cognito-idp:AdminDisableUser",
      "cognito-idp:AdminEnableUser",
      "cognito-idp:AdminSetUserPassword",
      "cognito-idp:AdminAddUserToGroup",
      "cognito-idp:AdminRemoveUserFromGroup",
    ]
    resources = [aws_cognito_user_pool.main.arn]
  }

  # The demo only: the first change starts the timer of the reset (reset.tf),
  # in the group of the stack, so that destroying the stack deletes a waiting
  # one with the group.
  dynamic "statement" {
    for_each = local.reset ? [1] : []

    content {
      sid       = "ScheduleTheReset"
      actions   = ["scheduler:CreateSchedule"]
      resources = ["arn:aws:scheduler:${local.region}:${local.account_id}:schedule/${local.schedule_group}/${local.reset_schedule_name}"]
    }
  }

  dynamic "statement" {
    for_each = local.reset ? [1] : []

    content {
      sid       = "PassTheResetRole"
      actions   = ["iam:PassRole"]
      resources = [local.reset_scheduler_role_arn]

      condition {
        test     = "StringEquals"
        variable = "iam:PassedToService"
        values   = ["scheduler.amazonaws.com"]
      }
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = "${local.name}-api"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy" "lambda" {
  name   = "${local.name}-api"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda.json
}
