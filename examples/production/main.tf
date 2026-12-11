# Production: your own domain, mail through SES, optionally SMS, voice calls
# and Telegram, no public sign-in and no reset. Pin the module to a release;
# a newer release is a change of version.
terraform {
  required_version = ">= 1.10.0"

  backend "s3" {
    encrypt      = true
    use_lockfile = true
  }

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = "eu-central-1"
}

# CloudFront and its certificate live in us-east-1.
provider "aws" {
  alias  = "global"
  region = "us-east-1"
}

variable "telegram_bot_token" {
  type        = string
  default     = ""
  sensitive   = true
  description = "Token of the Telegram bot from @BotFather (TF_VAR_telegram_bot_token); empty leaves Telegram out."
}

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

  # Alert mails; the module makes domain_name an SES identity. "" sends none.
  sender_address = "alert@oncall.example.com"

  # A phone number of AWS End User Messaging SMS and voice (see README);
  # every message is paid. "" leaves SMS and calls out.
  sms_origination_identity   = ""
  voice_origination_identity = ""

  telegram_bot_token = var.telegram_bot_token

  # SNS topics that channels may publish to. Receiving from SNS needs
  # nothing here: subscribe the address of an SNS key to the topic.
  sns_topic_arns = []
}

output "site_url" {
  description = "Address of the page."
  value       = module.oncall.site_url
}

output "integration_base_url" {
  description = "Base address of the integrations."
  value       = module.oncall.integration_base_url
}
