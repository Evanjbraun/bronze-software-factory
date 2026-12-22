# Bronze Software Factory on AWS. GitHub stays the code host; everything here is compute,
# state and secrets. Idle, it costs little: no NAT gateway, on-demand DynamoDB, and a
# dispatcher that runs only on events and timers.

data "aws_availability_zones" "available" {
  state = "available"
}

data "aws_caller_identity" "current" {}

# Networking: public subnets, so jobs reach GitHub, package registries and the model API
# without a NAT gateway. Jobs accept no inbound traffic and send only HTTPS.

resource "aws_vpc" "main" {
  cidr_block           = "10.42.0.0/16"
  enable_dns_hostnames = true
  tags                 = { Name = var.name }
}

resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id
}

resource "aws_subnet" "public" {
  count                   = 2
  vpc_id                  = aws_vpc.main.id
  cidr_block              = cidrsubnet(aws_vpc.main.cidr_block, 8, count.index)
  availability_zone       = data.aws_availability_zones.available.names[count.index]
  map_public_ip_on_launch = true
  tags                    = { Name = "${var.name}-public-${count.index}" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.main.id
  }
}

resource "aws_route_table_association" "public" {
  count          = 2
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

resource "aws_security_group" "jobs" {
  name        = "${var.name}-jobs"
  description = "Factory jobs: nothing inbound, HTTPS outbound"
  vpc_id      = aws_vpc.main.id
}

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.jobs.id
  description       = "GitHub, package registries and the model API"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

# State, artifacts, the ingest queue and secrets.

resource "aws_dynamodb_table" "tasks" {
  name         = "${var.name}-tasks"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "task"
  attribute {
    name = "task"
    type = "S"
  }
  point_in_time_recovery {
    enabled = true
  }
}

resource "aws_s3_bucket" "artifacts" {
  bucket_prefix = "${var.name}-"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    id     = "expire-jobs"
    status = "Enabled"
    filter {
      prefix = "jobs/"
    }
    expiration {
      days = var.artifact_retention_days
    }
  }
}

# The feed: what the factory publishes for the UI and `factory stop` (factory/feed.py). Kept
# apart from job artifacts so the UI's role reaches only this bucket.
resource "aws_s3_bucket" "feed" {
  bucket_prefix = "${var.name}-feed-"
  force_destroy = false # the event log is the factory's history; empty the bucket by hand first
}

resource "aws_s3_bucket_public_access_block" "feed" {
  bucket                  = aws_s3_bucket.feed.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "feed" {
  bucket = aws_s3_bucket.feed.id
  rule {
    id     = "archive-transcripts"
    status = "Enabled"
    filter {
      prefix = "transcripts/"
    }
    transition {
      days          = var.archive_after_days
      storage_class = var.archive_storage_class
    }
  }
  rule {
    id     = "expire-live-chunks"
    status = "Enabled"
    filter {
      prefix = "live/"
    }
    expiration {
      days = 2
    }
  }
}

# Submissions the factory couldn't take, parked for the maintainer, who fixes the cause and
# redrives them to the inbox. The control center shows how many wait here.
resource "aws_sqs_queue" "dead" {
  name                      = "${var.name}-inbox-dead"
  message_retention_seconds = 1209600
}

# The ingest path. Every source sends a Submission here; permission to send is the approval.
# The dispatcher reads it on every run; nothing invokes the dispatcher from it.
resource "aws_sqs_queue" "inbox" {
  name = "${var.name}-inbox"
  # A submission the dispatcher couldn't take, say because GitHub was down, comes back after
  # this; longer than the dispatcher's timeout, so no run takes one another is working on.
  visibility_timeout_seconds = 600
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dead.arn
    maxReceiveCount     = 15 # about two and a half hours of tries, then it's parked
  })
}

resource "aws_secretsmanager_secret" "model_key" {
  name_prefix             = "${var.name}-anthropic-api-key-"
  description             = "The Anthropic API key agent jobs use. Set its value yourself."
  recovery_window_in_days = 7
}

resource "aws_secretsmanager_secret" "app_key" {
  name_prefix             = "${var.name}-github-app-key-"
  description             = "The factory's GitHub App private key (PEM). Set its value yourself."
  recovery_window_in_days = 7
}

resource "random_password" "seal" {
  length  = 48
  special = false
}

resource "aws_secretsmanager_secret" "seal" {
  name_prefix             = "${var.name}-job-seal-"
  description             = "Keys each job's S3 folder name, so one job can't name another's."
  recovery_window_in_days = 7
}

resource "aws_secretsmanager_secret_version" "seal" {
  secret_id     = aws_secretsmanager_secret.seal.id
  secret_string = random_password.seal.result
}

resource "aws_cloudwatch_log_group" "jobs" {
  name              = "/${var.name}/jobs"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "dispatcher" {
  name              = "/aws/lambda/${var.name}-dispatcher"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "relay" {
  name              = "/aws/lambda/${var.name}-relay"
  retention_in_days = var.log_retention_days
}

# Jobs on ECS Fargate.

resource "aws_ecr_repository" "jobs" {
  name                 = "${var.name}-jobs"
  image_tag_mutability = "MUTABLE"
  force_delete         = true
  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "jobs" {
  repository = aws_ecr_repository.jobs.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "keep the last 10 images"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 10 }
      action       = { type = "expire" }
    }]
  })
}

resource "aws_ecs_cluster" "main" {
  name = var.name
}

data "aws_iam_policy_document" "ecs_tasks" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

# Every job's role: read and write objects under jobs/, but never list the bucket, so a job
# can reach only folders it can name.
resource "aws_iam_role" "job" {
  name               = "${var.name}-job"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks.json
}

resource "aws_iam_role_policy" "job" {
  role = aws_iam_role.job.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["s3:GetObject", "s3:PutObject"]
      Resource = "${aws_s3_bucket.artifacts.arn}/jobs/*"
    }]
  })
}

locals {
  image = "${aws_ecr_repository.jobs.repository_url}:${var.image_tag}"
  # Each kind of job gets only its own secret: agents the model key, publishers the app key,
  # checks nothing.
  definitions = {
    agent = {
      secrets     = [{ name = "ANTHROPIC_API_KEY", valueFrom = aws_secretsmanager_secret.model_key.arn }]
      environment = [{ name = "FACTORY_MODEL_AUTH", value = "api" }]
      secret_arns = [aws_secretsmanager_secret.model_key.arn]
    }
    check = {
      secrets     = []
      environment = []
      secret_arns = []
    }
    publish = {
      secrets     = [{ name = "GITHUB_APP_PRIVATE_KEY", valueFrom = aws_secretsmanager_secret.app_key.arn }]
      environment = [{ name = "GITHUB_APP_CLIENT_ID", value = var.app_client_id }]
      secret_arns = [aws_secretsmanager_secret.app_key.arn]
    }
  }
}

# The execution role pulls the image, writes logs and injects the job's secret at start.
resource "aws_iam_role" "execution" {
  for_each           = local.definitions
  name               = "${var.name}-${each.key}-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  for_each   = local.definitions
  role       = aws_iam_role.execution[each.key].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "execution_secrets" {
  for_each = { for k, d in local.definitions : k => d if length(d.secret_arns) > 0 }
  role     = aws_iam_role.execution[each.key].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = each.value.secret_arns
    }]
  })
}

resource "aws_ecs_task_definition" "jobs" {
  for_each                 = local.definitions
  family                   = "${var.name}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.sizes[each.key].cpu
  memory                   = var.sizes[each.key].memory
  execution_role_arn       = aws_iam_role.execution[each.key].arn
  task_role_arn            = aws_iam_role.job.arn
  ephemeral_storage {
    size_in_gib = var.ephemeral_storage_gib
  }
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  container_definitions = jsonencode([{
    name        = "job"
    image       = local.image
    essential   = true
    secrets     = each.value.secrets
    environment = each.value.environment
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.jobs.name
        awslogs-region        = var.region
        awslogs-stream-prefix = each.key
      }
    }
  }])
}

# The dispatcher: one Lambda function, the only writer of task records.

data "aws_iam_policy_document" "lambda" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "dispatcher" {
  name               = "${var.name}-dispatcher"
  assume_role_policy = data.aws_iam_policy_document.lambda.json
}

resource "aws_iam_role_policy_attachment" "dispatcher_logs" {
  role       = aws_iam_role.dispatcher.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy" "dispatcher" {
  role = aws_iam_role.dispatcher.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Scan"]
        Resource = aws_dynamodb_table.tasks.arn
      },
      {
        Effect   = "Allow"
        Action   = ["sqs:ReceiveMessage", "sqs:DeleteMessage"]
        Resource = aws_sqs_queue.inbox.arn
      },
      {
        # To park a message that isn't a submission, and to count what's parked.
        Effect   = "Allow"
        Action   = ["sqs:SendMessage", "sqs:GetQueueAttributes"]
        Resource = aws_sqs_queue.dead.arn
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject"]
        Resource = "${aws_s3_bucket.artifacts.arn}/*"
      },
      {
        # Without it, S3 answers a read of a result not yet written with "access denied"
        # instead of "not found", and the dispatcher can't tell a running job from an error.
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [aws_s3_bucket.artifacts.arn, aws_s3_bucket.feed.arn]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject"]
        Resource = "${aws_s3_bucket.feed.arn}/*"
      },
      {
        # Fold each finished day of the event log into one file, then delete its run files.
        Effect   = "Allow"
        Action   = ["s3:DeleteObject"]
        Resource = "${aws_s3_bucket.feed.arn}/events/*"
      },
      {
        Effect   = "Allow"
        Action   = ["ecs:RunTask"]
        Resource = [for d in aws_ecs_task_definition.jobs : "${d.arn_without_revision}:*"]
      },
      {
        Effect    = "Allow"
        Action    = ["ecs:StopTask", "ecs:DescribeTasks"]
        Resource  = "*"
        Condition = { ArnEquals = { "ecs:cluster" = aws_ecs_cluster.main.arn } }
      },
      {
        # RunTask with tags needs this too. ECS evaluates it only while creating a resource,
        # and doesn't give it the ecs:cluster key, so it's limited to RunTask instead.
        Effect    = "Allow"
        Action    = ["ecs:TagResource"]
        Resource  = "*"
        Condition = { StringEquals = { "ecs:CreateAction" = "RunTask" } }
      },
      {
        Effect   = "Allow"
        Action   = ["iam:PassRole"]
        Resource = concat([aws_iam_role.job.arn], [for r in aws_iam_role.execution : r.arn])
      },
      {
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = [aws_secretsmanager_secret.app_key.arn, aws_secretsmanager_secret.seal.arn]
      },
    ]
  })
}

# The UI's identity: it reads the feed and can press Stop, nothing else. People in this
# account with permission to assume it get credentials that expire within the hour.
resource "aws_iam_role" "ui" {
  name = "${var.name}-ui"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { AWS = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:root" }
    }]
  })
}

resource "aws_iam_role_policy" "ui" {
  role = aws_iam_role.ui.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = aws_s3_bucket.feed.arn
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = "${aws_s3_bucket.feed.arn}/*"
      },
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject"]
        Resource = "${aws_s3_bucket.feed.arn}/control.json"
      },
    ]
  })
}

resource "aws_lambda_function" "dispatcher" {
  function_name    = "${var.name}-dispatcher"
  role             = aws_iam_role.dispatcher.arn
  runtime          = "python3.13"
  handler          = "factory.aws.handler.handler"
  filename         = var.lambda_zip
  source_code_hash = filebase64sha256(var.lambda_zip)
  timeout          = 300
  memory_size      = 512
  # One dispatcher at a time. New AWS accounts may need a concurrency quota increase for this.
  reserved_concurrent_executions = 1
  environment {
    variables = merge({
      FACTORY_TABLE            = aws_dynamodb_table.tasks.name
      FACTORY_BUCKET           = aws_s3_bucket.artifacts.bucket
      FACTORY_FEED             = "s3://${aws_s3_bucket.feed.bucket}"
      FACTORY_CLUSTER          = aws_ecs_cluster.main.name
      FACTORY_TASK_DEFINITIONS = jsonencode({ for k, d in aws_ecs_task_definition.jobs : k => d.arn })
      FACTORY_SUBNETS          = join(",", aws_subnet.public[*].id)
      FACTORY_SECURITY_GROUPS  = aws_security_group.jobs.id
      FACTORY_APP_CLIENT_ID    = var.app_client_id
      FACTORY_APP_KEY_SECRET   = aws_secretsmanager_secret.app_key.arn
      FACTORY_SEAL_SECRET      = aws_secretsmanager_secret.seal.arn
      FACTORY_INBOX_URL        = aws_sqs_queue.inbox.url
      FACTORY_PARKED_URL       = aws_sqs_queue.dead.url
    }, var.limits)
  }
  depends_on = [aws_cloudwatch_log_group.dispatcher]
}

# The transcript relay. Jobs write transcripts only into their own sealed folder; S3 calls the
# relay for each file, and it copies those whose seal matches their job into the feed.

resource "aws_iam_role" "relay" {
  name               = "${var.name}-relay"
  assume_role_policy = data.aws_iam_policy_document.lambda.json
}

resource "aws_iam_role_policy_attachment" "relay_logs" {
  role       = aws_iam_role.relay.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy" "relay" {
  role = aws_iam_role.relay.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = "${aws_s3_bucket.artifacts.arn}/jobs/*"
      },
      {
        Effect = "Allow"
        Action = ["s3:PutObject"]
        Resource = [
          "${aws_s3_bucket.feed.arn}/live/*",
          "${aws_s3_bucket.feed.arn}/transcripts/*",
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = aws_secretsmanager_secret.seal.arn
      },
    ]
  })
}

resource "aws_lambda_function" "relay" {
  function_name    = "${var.name}-relay"
  role             = aws_iam_role.relay.arn
  runtime          = "python3.13"
  handler          = "factory.aws.relay.handler"
  filename         = var.lambda_zip
  source_code_hash = filebase64sha256(var.lambda_zip)
  timeout          = 30
  memory_size      = 256
  environment {
    variables = {
      FACTORY_BUCKET      = aws_s3_bucket.artifacts.bucket
      FACTORY_FEED        = "s3://${aws_s3_bucket.feed.bucket}"
      FACTORY_SEAL_SECRET = aws_secretsmanager_secret.seal.arn
    }
  }
  depends_on = [aws_cloudwatch_log_group.relay]
}

resource "aws_lambda_permission" "relay" {
  statement_id   = "artifacts"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.relay.function_name
  principal      = "s3.amazonaws.com"
  source_arn     = aws_s3_bucket.artifacts.arn
  source_account = data.aws_caller_identity.current.account_id
}

resource "aws_s3_bucket_notification" "transcripts" {
  bucket = aws_s3_bucket.artifacts.id
  lambda_function {
    lambda_function_arn = aws_lambda_function.relay.arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "jobs/"
    filter_suffix       = ".jsonl"
  }
  lambda_function {
    lambda_function_arn = aws_lambda_function.relay.arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "jobs/"
    filter_suffix       = ".jsonl.gz"
  }
  depends_on = [aws_lambda_permission.relay]
}

# What wakes the dispatcher: the inbox timer, jobs stopping, and the sweep. All invoke it
# asynchronously, so one that arrives during a run waits and Lambda tries it again. An SQS
# trigger instead would hide each refused submission for the visibility timeout and count
# the refusal toward parking it.

# Every run is a full pass and the timers come round again, so a failed or long-delayed
# invocation isn't worth running late.
resource "aws_lambda_function_event_invoke_config" "dispatcher" {
  function_name                = aws_lambda_function.dispatcher.function_name
  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 900
}

resource "aws_cloudwatch_event_rule" "job_stopped" {
  name = "${var.name}-job-stopped"
  event_pattern = jsonencode({
    source        = ["aws.ecs"]
    "detail-type" = ["ECS Task State Change"]
    detail = {
      clusterArn = [aws_ecs_cluster.main.arn]
      lastStatus = ["STOPPED"]
    }
  })
}

resource "aws_cloudwatch_event_target" "job_stopped" {
  rule = aws_cloudwatch_event_rule.job_stopped.name
  arn  = aws_lambda_function.dispatcher.arn
}

resource "aws_lambda_permission" "job_stopped" {
  statement_id  = "job-stopped"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.dispatcher.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.job_stopped.arn
}

data "aws_iam_policy_document" "scheduler" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name               = "${var.name}-scheduler"
  assume_role_policy = data.aws_iam_policy_document.scheduler.json
}

resource "aws_iam_role_policy" "scheduler" {
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["lambda:InvokeFunction"]
      Resource = aws_lambda_function.dispatcher.arn
    }]
  })
}

resource "aws_scheduler_schedule" "sweep" {
  name                = "${var.name}-sweep"
  schedule_expression = var.sweep_schedule
  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = aws_lambda_function.dispatcher.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ source = "sweep" })
  }
}

# Takes new submissions. With nothing in the inbox, its run ends in about a second.
resource "aws_scheduler_schedule" "inbox" {
  name                = "${var.name}-inbox"
  schedule_expression = var.inbox_schedule
  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = aws_lambda_function.dispatcher.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ source = "inbox" })
  }
}
