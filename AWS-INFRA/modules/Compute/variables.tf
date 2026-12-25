variable "project_name" {
  type = string
}

variable "aws_region" {
  type = string
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "app_sg_id" {
  type = string
}

variable "target_group_arn" {
  type = string
}

variable "instance_type" {
  type    = string
  default = "t3.small"
}

variable "backend_image_uri" {
  type        = string
  description = "Full ECR URI for the backend image"
}

variable "sandbox_image_uri" {
  type        = string
  description = "Full ECR URI for the sandbox image"
}

variable "min_size" {
  type    = number
  default = 1
}

variable "desired_capacity" {
  type    = number
  default = 1
}

variable "max_size" {
  type    = number
  default = 2
}

variable "app_port" {
  type    = number
  default = 8000
}