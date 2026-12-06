# Step 4: the document parser service.
# SQS document-parser (ClaimSubmitted) -> Lambda -> reads the document from S3 -> DynamoDB -> SNS claim-document-parsed
#
# With var.document_extractor = "llm", the Lambda also masks personal data with a Bedrock
# Guardrail and asks Claude (an EU inference profile) to read the masked document.
#
# The package bundles pypdf and the Anthropic SDK, so build it before plan/apply:
#   python scripts/build_lambda.py document_parser

locals {
  document_parser_service = "${local.name_prefix}-document-parser"
  document_parser_count   = local.deploy.document-parser ? 1 : 0

  # A model call takes seconds, so the timeout leaves room for a batch of 5 plus SDK retries.
  # The queue's visibility timeout is 6x this (main.tf), as AWS recommends.
  document_parser_timeout = 120

  # Personal data the Guardrail masks before document text reaches the model. URLs because
  # they often contain a name; bank details because claim letters ask for the payout there.
  document_parser_masked_pii = ["NAME", "EMAIL", "PHONE", "ADDRESS", "URL", "INTERNATIONAL_BANK_ACCOUNT_NUMBER"]
}

# ---------------------------------------------------------------- Bedrock

resource "aws_bedrock_guardrail" "document_parser" {
  count = local.document_parser_count

  name                      = local.document_parser_service
  description               = "Masks personal data in claim documents and blocks prompt attacks before Claude reads them."
  blocked_input_messaging   = "This claim document was blocked as a possible prompt attack."
  blocked_outputs_messaging = "Blocked." # outputs aren't checked: the model's answer is closed enums, a date and a number

  sensitive_information_policy_config {
    dynamic "pii_entities_config" {
      for_each = toset(local.document_parser_masked_pii)
      content {
        type   = pii_entities_config.value
        action = "ANONYMIZE"
      }
    }
  }

  content_policy_config {
    filters_config {
      type            = "PROMPT_ATTACK"
      input_strength  = "HIGH"
      output_strength = "NONE" # prompt-attack filtering only applies to input
    }
  }
}

# The EU profile and the foundation models (one per EU region) it can route a request to.
data "aws_bedrock_inference_profile" "document_parser" {
  count = local.document_parser_count

  inference_profile_id = var.document_parser_model_id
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
  timeout          = local.document_parser_timeout

  environment {
    variables = {
      TABLE_NAME                  = aws_dynamodb_table.parsed_claims[0].name
      TOPIC_ARN                   = module.topic["claim-document-parsed"].arn
      EXTRACTOR                   = var.document_extractor
      MODEL_ID                    = var.document_parser_model_id
      MODEL_EFFORT                = var.document_parser_model_effort
      MODEL_INPUT_PRICE_PER_MTOK  = tostring(var.document_parser_model_price_per_mtok.input)
      MODEL_OUTPUT_PRICE_PER_MTOK = tostring(var.document_parser_model_price_per_mtok.output)
      GUARDRAIL_ID                = aws_bedrock_guardrail.document_parser[0].guardrail_id
      # The working draft: Terraform is the only thing that edits the Guardrail, so the
      # draft is always what's in this file. No version resource to keep in step.
      GUARDRAIL_VERSION = "DRAFT"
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
  batch_size              = 5                           # a model call per document: a full batch must fit in the timeout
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

  # Granted whatever var.document_extractor says, so switching extractor is a variable, not an IAM change.
  statement {
    sid       = "MaskPersonalData"
    actions   = ["bedrock:ApplyGuardrail"]
    resources = [aws_bedrock_guardrail.document_parser[0].guardrail_arn]
  }

  statement {
    sid       = "InvokeThroughEuProfile"
    actions   = ["bedrock:InvokeModel"]
    resources = [data.aws_bedrock_inference_profile.document_parser[0].inference_profile_arn]
  }

  # A cross-region profile runs the request on a foundation model in one of its regions;
  # the condition allows those models only through this profile, never directly.
  statement {
    sid       = "ModelsBehindTheProfile"
    actions   = ["bedrock:InvokeModel"]
    resources = [for model in data.aws_bedrock_inference_profile.document_parser[0].models : model.model_arn]

    condition {
      test     = "StringEquals"
      variable = "bedrock:InferenceProfileArn"
      values   = [data.aws_bedrock_inference_profile.document_parser[0].inference_profile_arn]
    }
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
