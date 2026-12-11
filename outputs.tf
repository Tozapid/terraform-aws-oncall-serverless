output "site_url" {
  description = "Address of the page"
  value       = local.site_url
}

output "cloudfront_url" {
  description = "CloudFront address of the page"
  value       = "https://${aws_cloudfront_distribution.web.domain_name}"
}

output "integration_base_url" {
  description = "Base address of the integrations that monitoring systems call: <base>/generic/incoming?token=..., /grafana/incoming, /prometheusalertmanager/incoming, /heartbeat/<token>"
  value       = "${local.site_url}/api/v2"
}

output "user_pool_id" {
  description = "Cognito user pool of the page"
  value       = aws_cognito_user_pool.main.id
}

output "cognito_client_id" {
  description = "Public app client id used by the browser"
  value       = aws_cognito_user_pool_client.web.id
}

output "function_name" {
  description = "Lambda function of the API"
  value       = aws_lambda_function.api.function_name
}

output "engine_function_name" {
  description = "Lambda function of the escalation engine"
  value       = aws_lambda_function.engine.function_name
}

output "table_name" {
  description = "DynamoDB table with the services, policies, schedules, users and alerts"
  value       = aws_dynamodb_table.main.name
}

output "admin_username" {
  description = "Email of the first user"
  value       = var.admin_email
}
