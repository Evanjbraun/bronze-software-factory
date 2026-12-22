variable "name" {
  description = "Prefix for every resource, and the project tag."
  type        = string
  default     = "bronze-factory"
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "app_client_id" {
  description = "The factory's GitHub App client ID. Not secret; its private key goes in Secrets Manager."
  type        = string
}

variable "image_tag" {
  description = "The job image tag pushed to this deployment's ECR repository."
  type        = string
  default     = "latest"
}

variable "lambda_zip" {
  description = "The dispatcher package from scripts/build_lambda.py."
  type        = string
  default     = "../../dist/lambda.zip"
}

variable "inbox_schedule" {
  description = "How often the dispatcher looks for new submissions. Every other run takes them too."
  type        = string
  default     = "rate(1 minute)"
}

variable "sweep_schedule" {
  description = "How often the dispatcher sweeps for timeouts, reviews and merges. Events wake it too."
  type        = string
  default     = "rate(10 minutes)"
}

variable "limits" {
  description = "FACTORY_* limits for the dispatcher, such as { FACTORY_MAX_OPEN_PRS = \"6\" }."
  type        = map(string)
  default     = {}
}

variable "sizes" {
  description = "Fargate CPU units and memory (MiB) for each kind of job."
  type        = map(object({ cpu = number, memory = number }))
  default = {
    agent   = { cpu = 2048, memory = 4096 }
    check   = { cpu = 1024, memory = 2048 }
    publish = { cpu = 512, memory = 1024 }
  }
}

variable "ephemeral_storage_gib" {
  description = "Disk for each job's clone, worktrees and dependencies."
  type        = number
  default     = 30
}

variable "log_retention_days" {
  type    = number
  default = 14
}

variable "artifact_retention_days" {
  description = "How long job inputs, results and bundles stay in S3."
  type        = number
  default     = 30
}

variable "archive_after_days" {
  description = "Agent transcripts move to cold storage after this many days in the feed."
  type        = number
  default     = 30
}

variable "archive_storage_class" {
  description = "Cold storage for transcripts. GLACIER_IR still opens in milliseconds; GLACIER and DEEP_ARCHIVE cost less but take hours to restore."
  type        = string
  default     = "GLACIER_IR"
  validation {
    condition     = contains(["STANDARD_IA", "GLACIER_IR", "GLACIER", "DEEP_ARCHIVE"], var.archive_storage_class)
    error_message = "Use STANDARD_IA, GLACIER_IR, GLACIER or DEEP_ARCHIVE."
  }
}
