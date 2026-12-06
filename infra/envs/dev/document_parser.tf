# Step 4: the document parser service.
# SQS document-parser (ClaimSubmitted) -> Lambda -> reads the document from S3 -> DynamoDB -> SNS claim-document-parsed
#
# The package bundles pypdf, so build it before plan/apply:
#   python scripts/build_lambda.py document_parser

locals {
  document_parser_service = "${local.name_prefix}-document-parser"
  document_parser_count   = local.deploy.document-parser ? 1 : 0
}

resource "aws_dynamodb_table" "parsed_claims" {
  count = local.document_parser_count

  name         = "${local.name_prefix}-parsed-claims"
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

# ---------------------------------------------------------------- function

data "archive_file" "document_parser" {
  count = local.document_parser_count

  type        = "zip"
  source_dir  = "${path.root}/../../../services/document_parser/build/package"
  output_path = "${path.root}/build/document_parser.zip"
  excludes    = ["**/__pycache__/**"]
}

resource "aws_cloudwatch_log_group" "document_parser" {
  count = local.document_parser_count

  name              = "/aws/lambda/${local.document_parser_service}"
  retention_in_days = 14
}

resource "aws_lambda_function" "document_parser" {
  count = local.document_parser_count

  function_name    = local.document_parser_service
  role             = aws_iam_role.document_parser[0].arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "document_parser_service.handler.handler"
  filename         = data.archive_file.document_parser[0].output_path
  source_code_hash = data.archive_file.document_parser[0].output_base64sha256
  memory_size      = 512 # PDF parsing is CPU-bound; more memory also means more CPU
  timeout          = 30  # the queue's 180 s visibility timeout is 6x this

  environment {
    variables = {
      TABLE_NAME = aws_dynamodb_table.parsed_claims[0].name
      TOPIC_ARN  = module.topic["claim-document-parsed"].arn
    }
  }

  tracing_config {
    mode = "Active"
  }

  depends_on = [aws_cloudwatch_log_group.document_parser]
}

resource "aws_lambda_event_source_mapping" "document_parser" {
  count = local.document_parser_count

  event_source_arn        = module.queue["document-parser"].queue_arn
  function_name           = aws_lambda_function.document_parser[0].arn
  batch_size              = 10
  function_response_types = ["ReportBatchItemFailures"] # retry only the messages that failed

  scaling_config {
    maximum_concurrency = 2 # the minimum; plenty for a portfolio and caps the blast radius
  }
}

# ---------------------------------------------------------------- permissions (least privilege)

resource "aws_iam_role" "document_parser" {
  count = local.document_parser_count

  name                 = local.document_parser_service
  assume_role_policy   = data.aws_iam_policy_document.lambda_assume.json
  permissions_boundary = var.lambda_permissions_boundary
}

data "aws_iam_policy_document" "document_parser" {
  count = local.document_parser_count

  statement {
    sid       = "ConsumeQueue"
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"]
    resources = [module.queue["document-parser"].queue_arn]
  }

  statement {
    sid       = "OwnTable"
    actions   = ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.parsed_claims[0].arn]
  }

  statement {
    sid       = "ReadDocuments"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.documents[0].arn}/claims/*"]
  }

  statement {
    sid       = "PublishClaimDocumentParsed"
    actions   = ["sns:Publish"]
    resources = [module.topic["claim-document-parsed"].arn]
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
    resources = ["${aws_cloudwatch_log_group.document_parser[0].arn}:*"]
  }

  statement {
    sid       = "Tracing"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "document_parser" {
  count = local.document_parser_count

  name   = "document-parser-service"
  role   = aws_iam_role.document_parser[0].id
  policy = data.aws_iam_policy_document.document_parser[0].json
}
