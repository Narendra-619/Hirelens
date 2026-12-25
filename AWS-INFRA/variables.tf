variable "project_name" {
  type        = string
  description = "Prefix for resource names and tags"
  default     = "hirelens"
}

variable "vpc_cidr" {
  type        = string
  description = "CIDR block for the VPC"
  default     = "10.0.0.0/16"
}

variable "azs" {
  type        = list(string)
  description = "Availability zones in ap-south-1"
  default     = ["ap-south-1a", "ap-south-1b"]
}

variable "public_subnet_cidrs" {
  type        = list(string)
  description = "CIDR blocks for public subnets (ALB + NAT)"
  default     = ["10.0.1.0/24", "10.0.2.0/24"]
}

variable "private_subnet_cidrs" {
  type        = list(string)
  description = "CIDR blocks for private subnets (ASG / EC2)"
  default     = ["10.0.11.0/24", "10.0.12.0/24"]
}

variable "aws_region" {
  type    = string
  default = "ap-south-1"
}

variable "backend_image_uri" {
  type        = string
  description = "Full ECR URI for the backend image (e.g. 123456789012.dkr.ecr.ap-south-1.amazonaws.com/resume-screener-backend:latest)"
}

variable "sandbox_image_uri" {
  type        = string
  description = "Full ECR URI for the sandbox image"
}

variable "frontend_bucket_name" {
  type        = string
  description = "Globally unique S3 bucket name for the frontend"
}
variable "alert_email" {
  type        = string
  description = "Email for CloudWatch alarm notifications"
}