# Step 3: the claim intake service.
# POST /claims (API Gateway) -> Lambda -> DynamoDB + S3 -> SNS claim-submitted

locals {
  claim_intake_service = "${local.name_prefix}-claim-intake"
  claim_intake_count   = local.deploy.claim-intake ? 1 : 0
}

# ---------------------------------------------------------------- data owned by the service

resource "aws_dynamodb_table" "claims" {
  count = local.claim_intake_count

  name         = "${local.name_prefix}-claims"
  billing_mode = "PAY_PER_REQUEST" # no idle cost
  hash_key     = "claim_id"

  attribute {
    name = "claim_id"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }
}

# Bucket names are global, so the account ID keeps this one unique.
resource "aws_s3_bucket" "documents" {
  count = local.claim_intake_count

  bucket        = "${local.name_prefix}-documents-${data.aws_caller_identity.current.account_id}"
  force_destroy = true # dev only: lets `terraform destroy` remove uploaded documents
}

resource "aws_s3_bucket_public_access_block" "documents" {
  count = local.claim_intake_count

  bucket                  = aws_s3_bucket.documents[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "documents" {
  count = local.claim_intake_count

  bucket = aws_s3_bucket.documents[0].id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Claim documents are personal data: don't keep them longer than needed.
resource "aws_s3_bucket_lifecycle_configuration" "documents" {
  count = local.claim_intake_count

  bucket = aws_s3_bucket.documents[0].id

  rule {
    id     = "expire-documents"
    status = "Enabled"

    filter {
      prefix = "claims/"
    }

    expiration {
      days = var.document_retention_days
    }
  }
}

# ---------------------------------------------------------------- function

data "archive_file" "claim_intake" {
  count = local.claim_intake_count

  type        = "zip"
  source_dir  = "${path.root}/../../../services/claim_intake/src"
  output_path = "${path.root}/build/claim_intake.zip"
  excludes    = ["**/__pycache__/**"]
}

resource "aws_cloudwatch_log_group" "claim_intake" {
  count = local.claim_intake_count

  name              = "/aws/lambda/${local.claim_intake_service}"
  retention_in_days = 14
}

resource "aws_lambda_function" "claim_intake" {
  count = local.claim_intake_count

  function_name    = local.claim_intake_service
  role             = aws_iam_role.claim_intake[0].arn
  runtime          = "python3.12"
  architectures    = ["arm64"] # cheaper per GB-second than x86
  handler          = "claim_intake_service.handler.handler"
  filename         = data.archive_file.claim_intake[0].output_path
  source_code_hash = data.archive_file.claim_intake[0].output_base64sha256
  memory_size      = 256
  timeout          = 10

  environment {
    variables = {
      TABLE_NAME  = aws_dynamodb_table.claims[0].name
      BUCKET_NAME = aws_s3_bucket.documents[0].bucket
      TOPIC_ARN   = module.topic["claim-submitted"].arn
    }
  }

  tracing_config {
    mode = "Active" # X-Ray
  }

  depends_on = [aws_cloudwatch_log_group.claim_intake]
}

# ---------------------------------------------------------------- permissions (least privilege)

resource "aws_iam_role" "claim_intake" {
  count = local.claim_intake_count

  name                 = local.claim_intake_service
  assume_role_policy   = data.aws_iam_policy_document.lambda_assume.json
  permissions_boundary = var.lambda_permissions_boundary
}

data "aws_iam_policy_document" "claim_intake" {
  count = local.claim_intake_count

  statement {
    sid       = "OwnTable"
    actions   = ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.claims[0].arn]
  }

  statement {
    sid       = "StoreDocuments"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.documents[0].arn}/claims/*"]
  }

  statement {
    sid       = "PublishClaimSubmitted"
    actions   = ["sns:Publish"]
    resources = [module.topic["claim-submitted"].arn]
  }

  # The topic is encrypted with the AWS-managed SNS key; publishing needs to use it via SNS.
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
    resources = ["${aws_cloudwatch_log_group.claim_intake[0].arn}:*"]
  }

  statement {
    sid       = "Tracing"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "claim_intake" {
  count = local.claim_intake_count

  name   = "claim-intake-service"
  role   = aws_iam_role.claim_intake[0].id
  policy = data.aws_iam_policy_document.claim_intake[0].json
}

# ---------------------------------------------------------------- HTTP API

resource "aws_apigatewayv2_api" "public" {
  count = local.claim_intake_count

  name          = "${local.name_prefix}-api"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "claim_intake" {
  count = local.claim_intake_count

  api_id                 = aws_apigatewayv2_api.public[0].id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.claim_intake[0].invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "submit_claim" {
  count = local.claim_intake_count

  api_id    = aws_apigatewayv2_api.public[0].id
  route_key = "POST /claims"
  target    = "integrations/${aws_apigatewayv2_integration.claim_intake[0].id}"
}

resource "aws_apigatewayv2_stage" "default" {
  count = local.claim_intake_count

  api_id      = aws_apigatewayv2_api.public[0].id
  name        = "$default"
  auto_deploy = true

  # A public endpoint on a personal account: cap traffic so nobody can run up a bill.
  default_route_settings {
    throttling_burst_limit = var.api_burst_limit
    throttling_rate_limit  = var.api_rate_limit
  }
}

resource "aws_lambda_permission" "api" {
  count = local.claim_intake_count

  statement_id  = "AllowApiGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.claim_intake[0].function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.public[0].execution_arn}/*/*/claims"
}
