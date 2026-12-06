variable "name_prefix" {
  description = "Prefix for resource names, e.g. claim-relay-dev."
  type        = string
}

variable "event_name" {
  description = "Kebab-case topic name, e.g. claim-submitted."
  type        = string
}

variable "event_type" {
  description = "Event type as it appears in the envelope, e.g. ClaimSubmitted."
  type        = string
}
