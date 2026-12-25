module "vpc" {
  source = "./modules/VPC"

  project_name         = var.project_name
  vpc_cidr             = var.vpc_cidr
  azs                  = var.azs
  public_subnet_cidrs  = var.public_subnet_cidrs
  private_subnet_cidrs = var.private_subnet_cidrs
}
module "security" {
  source = "./modules/security"

  project_name = var.project_name
  vpc_id       = module.vpc.vpc_id
}

module "alb" {
  source = "./modules/ALB"

  project_name      = var.project_name
  vpc_id            = module.vpc.vpc_id
  public_subnet_ids = module.vpc.public_subnet_ids
  alb_sg_id         = module.security.alb_sg_id
}

module "compute" {
  source = "./modules/Compute"

  project_name       = var.project_name
  aws_region         = var.aws_region
  private_subnet_ids = module.vpc.private_subnet_ids
  app_sg_id          = module.security.app_sg_id
  target_group_arn   = module.alb.target_group_arn
  backend_image_uri  = var.backend_image_uri
  sandbox_image_uri  = var.sandbox_image_uri
}

module "s3" {
  source = "./modules/S3"

  project_name = var.project_name
  bucket_name  = var.frontend_bucket_name
}

module "cloudfront" {
  source = "./modules/CloudFront"

  project_name                = var.project_name
  bucket_id                   = module.s3.bucket_id
  bucket_arn                  = module.s3.bucket_arn
  bucket_regional_domain_name = module.s3.bucket_regional_domain_name
  alb_dns_name                = module.alb.alb_dns_name
}

module "cloudwatch" {
  source = "./modules/CloudWatch"

  project_name            = var.project_name
  aws_region              = var.aws_region
  alb_arn_suffix          = module.alb.alb_arn_suffix
  target_group_arn_suffix = module.alb.target_group_arn_suffix
  asg_name                = module.compute.asg_name
  alert_email             = var.alert_email
}