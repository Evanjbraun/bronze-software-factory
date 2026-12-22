output "queue_url" {
  description = "The ingest queue. Set FACTORY_QUEUE_URL to this for `factory aws submit`."
  value       = aws_sqs_queue.inbox.url
}

output "parked_queue_url" {
  description = "Submissions the factory couldn't take. Fix the cause, then redrive them to the ingest queue."
  value       = aws_sqs_queue.dead.url
}

output "ecr_repository_url" {
  description = "Push the job image here."
  value       = aws_ecr_repository.jobs.repository_url
}

output "model_key_secret_arn" {
  description = "Put the Anthropic API key here."
  value       = aws_secretsmanager_secret.model_key.arn
}

output "app_key_secret_arn" {
  description = "Put the GitHub App's private key (PEM) here."
  value       = aws_secretsmanager_secret.app_key.arn
}

output "artifacts_bucket" {
  description = "Job inputs, results and bundles."
  value       = aws_s3_bucket.artifacts.bucket
}

output "feed" {
  description = "Set FACTORY_FEED to this for `factory status`, `factory stop` and `factory resume`."
  value       = "s3://${aws_s3_bucket.feed.bucket}"
}

output "ui_role_arn" {
  description = "Assume this role to read the feed and press Stop; it can do nothing else."
  value       = aws_iam_role.ui.arn
}

output "dispatcher" {
  value = aws_lambda_function.dispatcher.function_name
}

output "cluster" {
  value = aws_ecs_cluster.main.name
}
