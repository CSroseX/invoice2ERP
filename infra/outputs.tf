output "site_url" {
  value = aws_lambda_function_url.web.function_url
}

output "bucket_name" {
  value = aws_s3_bucket.site.id
}

output "table_name" {
  value = aws_dynamodb_table.invoices.name
}
