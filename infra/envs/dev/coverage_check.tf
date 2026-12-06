# Step 5: the coverage check service.
# SQS coverage-check (ClaimDocumentParsed) -> Lambda -> policy terms (own table) -> DynamoDB -> SNS coverage-assessed

locals {
  coverage_check_service = "${local.name_prefix}-coverage-check"
  coverage_check_count   = local.deploy.coverage-check ? 1 : 0

  # The policy catalogue lives next to the service's code and is loaded into its own table.
  policies = { for policy in jsondecode(file("${path.root}/../../../services/coverage_check/policies.json")) : policy.policy_id => policy }
}

# ---------------------------------------------------------------- data owned by the service

resource "aws_dynamodb_table" "assessments" {
  count = local.coverage_check_count

  name         = "${local.name_prefix}-assessments"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "claim_id"

  attribute {
    name = "claim_id"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }
}

resource "aws_dynamodb_table" "policies" {
  count = local.coverage_check_count

  name         = "${local.name_prefix}-policies"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "policy_id"

  attribute {
    name = "policy_id"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }
}

resource "aws_dynamodb_table_item" "policy" {
  for_each = local.deploy.coverage-check ? local.policies : {}

  table_name = aws_dynamodb_table.policies[0].name
  hash_key   = aws_dynamodb_table.policies[0].hash_key
  item = jsonencode({
    policy_id      = { S = each.value.policy_id }
    product_name   = { S = each.value.product_name }
    covered_perils = { L = [for peril in each.value.covered_perils : { S = peril }] }
    deductible     = { N = tostring(each.value.deductible) }
    coverage_limit = { N = tostring(each.value.coverage_limit) }
    valid_from     = { S = each.value.valid_from }
    valid_to       = { S = each.value.valid_to }
  })
}

# ---------------------------------------------------------------- function

data "archive_file" "coverage_check" {
  count = local.coverage_check_count

  type        = "zip"
  source_dir  = "${path.root}/../../../services/coverage_check/src"
  output_path = "${path.root}/build/coverage_check.zip"
  excludes    = ["**/__pycache__/**"]
}

resource "aws_cloudwatch_log_group" "coverage_check" {
  count = local.coverage_check_count

  name              = "/aws/lambda/${local.coverage_check_service}"
  retention_in_days = 14
}

resource "aws_lambda_function" "coverage_check" {
  count = local.coverage_check_count

  function_name    = local.coverage_check_service
  role             = aws_iam_role.coverage_check[0].arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "coverage_check_service.handler.handler"
  filename         = data.archive_file.coverage_check[0].output_path
  source_code_hash = data.archive_file.coverage_check[0].output_base64sha256
  memory_size      = 256
  timeout          = 30 # the queue's 180 s visibility timeout is 6x this

  environment {
    variables = {
      ASSESSMENTS_TABLE = aws_dynamodb_table.assessments[0].name
      POLICIES_TABLE    = aws_dynamodb_table.policies[0].name
      TOPIC_ARN         = module.topic["coverage-assessed"].arn
    }
  }

  tracing_config {
    mode = "Active"
  }

  depends_on = [aws_cloudwatch_log_group.coverage_check]
}

resource "aws_lambda_event_source_mapping" "coverage_check" {
  count = local.coverage_check_count

  event_source_arn        = module.queue["coverage-check"].queue_arn
  function_name           = aws_lambda_function.coverage_check[0].arn
  batch_size              = 10
  function_response_types = ["ReportBatchItemFailures"]

  scaling_config {
    maximum_concurrency = 2
  }
}

# ---------------------------------------------------------------- permissions (least privilege)

resource "aws_iam_role" "coverage_check" {
  count = local.coverage_check_count

  name                 = local.coverage_check_service
  assume_role_policy   = data.aws_iam_policy_document.lambda_assume.json
  permissions_boundary = var.lambda_permissions_boundary
}

data "aws_iam_policy_document" "coverage_check" {
  count = local.coverage_check_count

  statement {
    sid       = "ConsumeQueue"
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"]
    resources = [module.queue["coverage-check"].queue_arn]
  }

  statement {
    sid       = "OwnAssessmentsTable"
    actions   = ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.assessments[0].arn]
  }

  statement {
    sid       = "ReadPolicies"
    actions   = ["dynamodb:GetItem"]
    resources = [aws_dynamodb_table.policies[0].arn]
  }

  statement {
    sid       = "PublishCoverageAssessed"
    actions   = ["sns:Publish"]
    resources = [module.topic["coverage-assessed"].arn]
  }

  statement {
    sid       = "UseSnsKey"
    actions   = ["kms:GenerateDataKey*", "kms:Decrypt"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["sns.${var.region}.amazonaws.com"]
    }
  }

  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.coverage_check[0].arn}:*"]
  }

  statement {
    sid       = "Tracing"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "coverage_check" {
  count = local.coverage_check_count

  name   = "coverage-check-service"
  role   = aws_iam_role.coverage_check[0].id
  policy = data.aws_iam_policy_document.coverage_check[0].json
}
