output "app_url" {
  value = "https://${module.cloudfront.cloudfront_domain_name}"
}

output "alb_dns_name" {
  value = module.alb.alb_dns_name
}

output "frontend_bucket_name" {
  value = module.s3.bucket_id
}