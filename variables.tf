variable "name" {
  type        = string
  description = "Prefix of every resource name; bucket names add the account id."
}

variable "demo" {
  type        = bool
  default     = false
  description = "Public demo: the sign-in screen shows and fills in the demo sign-in, the settings hide the password and two-factor authentication, administrators may look at the users but not change them, and the escalations run but send nothing: the message log shows what would have gone out."
}

variable "domain_name" {
  type        = string
  default     = ""
  description = "Name of the page, such as oncall.example.com, in the Route 53 zone route53_zone_name. Empty: the page answers at its CloudFront address (the demo)."
}

variable "route53_zone_name" {
  type        = string
  default     = ""
  description = "Public Route 53 zone of domain_name; the stack writes the certificate's validation, the alias records and the records of the SES identity there."
}

variable "admin_email" {
  type        = string
  description = "Sign-in of the first user, an administrator. Self sign-up is off; administrators invite the others on the page."
}

variable "admin_password" {
  type        = string
  default     = ""
  sensitive   = true
  description = "Permanent password of the first user, published in the demo and put back by the reset. Empty: Cognito mails admin_email a temporary password instead."
}

variable "reset_delay_hours" {
  type        = number
  default     = 0
  description = "Hours after the first change through the API that the demo goes back to its initial state: the table is wiped and the examples of seed/seed.json written again, the first user gets admin_password back and other users go. 0: no reset. Nothing runs on a schedule: a demo nobody changes is not reset."

  validation {
    condition     = var.reset_delay_hours >= 0
    error_message = "reset_delay_hours is a number of hours, 0 for no reset."
  }
}

variable "sender_address" {
  type        = string
  default     = ""
  description = "From address of the alert mails and of the verification codes, such as alert@oncall.example.com, on domain_name, which the stack makes an SES identity (ses.tf). Empty, or the demo: no SES identity and no mails."

  validation {
    condition     = var.sender_address == "" || can(regex("^[^@\\s]+@[^@\\s]+$", var.sender_address))
    error_message = "sender_address is an email address or empty."
  }
}

variable "ses_identity" {
  type        = bool
  default     = true
  description = "Makes domain_name an SES identity for the mails of sender_address (ses.tf). False when the caller manages the SES identity of the domain itself."
}

variable "sms_origination_identity" {
  type        = string
  default     = ""
  description = "Phone number, sender id or pool of AWS End User Messaging SMS (its id or ARN) that sends the SMS of the alerts. Empty: SMS is not offered. Every message is paid; see README → Cost."
}

variable "voice_origination_identity" {
  type        = string
  default     = ""
  description = "Phone number or pool of AWS End User Messaging that can make voice calls, which read the alert out. Empty: voice calls are not offered."
}

variable "telegram_bot_token" {
  type        = string
  default     = ""
  sensitive   = true
  description = "Token of a Telegram bot (from @BotFather) that sends the alerts to users and to channels; it goes into an SSM SecureString. Empty: Telegram is not offered."
}

variable "sns_topic_arns" {
  type        = list(string)
  default     = []
  description = "ARNs of the Amazon SNS topics that channels may publish the alerts and their status updates to, in any region or account whose topic policy allows this stack's role. Empty: SNS channels are not offered. Receiving from SNS needs nothing here: a topic subscribes the address of an integration key of the type sns."

  validation {
    condition     = alltrue([for arn in var.sns_topic_arns : can(regex("^arn:aws[a-z-]*:sns:[a-z0-9-]+:[0-9]{12}:[A-Za-z0-9_-]{1,256}(\\.fifo)?$", arn))])
    error_message = "sns_topic_arns holds ARNs of SNS topics, such as arn:aws:sns:eu-central-1:123456789012:alerts."
  }
}

variable "alert_retention_days" {
  type        = number
  default     = 180
  description = "Days a closed alert and its log stay in the table before DynamoDB removes them (TTL)."

  validation {
    condition     = var.alert_retention_days >= 1
    error_message = "alert_retention_days is at least 1."
  }
}

variable "message_log_days" {
  type        = number
  default     = 30
  description = "Days the message log (Settings → Messages) keeps a notification that went out."
}

variable "releases_repository" {
  type        = string
  default     = "Tozapid/terraform-aws-oncall-serverless"
  description = "GitHub repository (owner/name) whose releases the settings compare the version of the site with. Empty turns the check off."
}

variable "access_logs_bucket" {
  type        = string
  default     = ""
  description = "Bucket that the access logs of the distribution go to, under cloudfront/<name>/, such as the logs_bucket of an overview of the account (Tozapid/terraform-aws-account-serverless). Its policy has to let delivery.logs.amazonaws.com write there. Empty: no access logs."
}

variable "site_backup" {
  type        = bool
  default     = false
  description = "Backups of the whole site to a bucket of the module, <name>-backups-<account>: the table, the users, the files and the SSM parameters under /<name>/ (site-backup.tf). How often, when and how long to keep them, the administrators set on the page (Settings → Backups). For production; the demo shows the settings turned off."
}
