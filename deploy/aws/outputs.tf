output "queue_url" {
  description = "The ingest queue. Set FACTORY_QUEUE_URL to this for `factory aws submit`."
  value       = aws_sqs_queue.inbox.url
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
  description = "Job inputs and results, and report.md, the morning report."
  value       = aws_s3_bucket.artifacts.bucket
}

output "dispatcher" {
  value = aws_lambda_function.dispatcher.function_name
}

output "cluster" {
  value = aws_ecs_cluster.main.name
}
