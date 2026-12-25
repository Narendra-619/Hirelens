variable "project_name" {
  type = string
}

variable "aws_region" {
  type = string
}

variable "alb_arn_suffix" {
  type = string
}

variable "target_group_arn_suffix" {
  type = string
}

variable "asg_name" {
  type = string
}

variable "alert_email" {
  type        = string
  description = "Email address for CloudWatch alarm notifications"
}