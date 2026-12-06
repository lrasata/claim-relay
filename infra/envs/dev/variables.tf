variable "region" {
  description = "AWS region to deploy to."
  type        = string
  default     = "eu-central-1" # Frankfurt
}

variable "environment" {
  description = "Environment name, used in resource names (claim-relay-<environment>-...)."
  type        = string
  default     = "dev"

  validation {
    condition     = can(regex("^[a-z0-9-]{2,10}$", var.environment))
    error_message = "environment must be 2-10 lower-case letters, digits or dashes."
  }
}

variable "alert_email" {
  description = "Email address for dead-letter-queue alarms and budget warnings."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alert_email))
    error_message = "alert_email must be a valid email address."
  }
}

variable "monthly_budget_usd" {
  description = "Monthly spend limit for the whole AWS account. You get an email at 80% (forecast) and 100% (actual)."
  type        = number
  default     = 5
}

variable "document_retention_days" {
  description = "Days before uploaded claim documents are deleted from S3 (they contain personal data)."
  type        = number
  default     = 30
}

variable "api_rate_limit" {
  description = "Steady-state requests per second allowed on the public API."
  type        = number
  default     = 5
}

variable "api_burst_limit" {
  description = "Short burst of requests allowed on the public API."
  type        = number
  default     = 10
}

variable "services" {
  description = "Services to deploy. Add them one at a time, in order: claim-intake, document-parser, coverage-check, notification, audit. The dashboard is created once all five are deployed."
  type        = set(string)
  default     = ["claim-intake", "document-parser", "coverage-check", "notification", "audit"]

  validation {
    condition     = alltrue([for s in var.services : contains(["claim-intake", "document-parser", "coverage-check", "notification", "audit"], s)])
    error_message = "services may only contain: claim-intake, document-parser, coverage-check, notification, audit."
  }

  validation {
    condition     = !contains(var.services, "document-parser") || contains(var.services, "claim-intake")
    error_message = "document-parser reads documents from the claim intake service's bucket, so deploy claim-intake first."
  }
}

variable "lambda_permissions_boundary" {
  description = "ARN of the permissions boundary for Lambda roles. Set in CI (from infra/ci); leave null for local applies."
  type        = string
  default     = null
}

variable "adjuster_email" {
  description = "Where review emails go, and the address they're sent from. Defaults to alert_email. Must be verified in SES (AWS emails a link on apply)."
  type        = string
  default     = null
}

variable "audit_retention_days" {
  description = "Days before audit events are deleted (they contain claimant names and emails). 0 keeps them forever."
  type        = number
  default     = 365
}

variable "document_extractor" {
  description = "How the document parser reads claim documents: \"keyword\" rules, or \"llm\" (Bedrock Guardrails + Claude). Switch to llm only after enabling model access in Bedrock (see infra/README.md)."
  type        = string
  default     = "keyword"

  validation {
    condition     = contains(["keyword", "llm"], var.document_extractor)
    error_message = "document_extractor must be \"keyword\" or \"llm\"."
  }
}

variable "document_parser_model_id" {
  description = "Bedrock inference profile the document parser calls. The eu. profile keeps requests inside EU regions."
  type        = string
  default     = "eu.anthropic.claude-haiku-5-5"
}

variable "document_parser_model_effort" {
  description = "Claude's effort level for claim extraction (low, medium, high): higher thinks longer and costs more. Chosen with the eval."
  type        = string
  default     = "low"

  validation {
    condition     = contains(["low", "medium", "high"], var.document_parser_model_effort)
    error_message = "document_parser_model_effort must be low, medium or high."
  }
}

variable "document_parser_model_price_per_mtok" {
  description = "USD per million tokens, only for the EstimatedCostUsd metric. Defaults are Anthropic's list prices for Haiku 5.5; check Bedrock's pricing page for your region."
  type        = object({ input = number, output = number })
  default     = { input = 0.10, output = 0.50 }
}
