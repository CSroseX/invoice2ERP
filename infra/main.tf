terraform {
  required_version = ">= 1.10"
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 6.0" }
    random  = { source = "hashicorp/random", version = "~> 3.6" }
    archive = { source = "hashicorp/archive", version = "~> 2.4" }
  }

  backend "s3" {
    bucket       = "invoice2erp-tfstate-471932413684"
    key          = "invoice2erp/terraform.tfstate"
    region       = "ap-southeast-2"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region  = var.region
  profile = var.aws_profile != "" ? var.aws_profile : null
}

# Bucket names are global across AWS, so add a random suffix.
resource "random_id" "suffix" {
  byte_length = 4
}

# Private bucket that holds the website files.
resource "aws_s3_bucket" "site" {
  bucket = "invoice2erp-site-${random_id.suffix.hex}"
}

resource "aws_s3_bucket_public_access_block" "site" {
  bucket                  = aws_s3_bucket.site.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Identity the Lambda runs as. Only the Lambda service may assume it.
data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "web" {
  name               = "invoice2erp-web"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

# Least privilege: read objects from this one bucket, nothing else.
data "aws_iam_policy_document" "web_s3" {
  statement {
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.site.arn}/*"]
  }
  # Without ListBucket, S3 answers "access denied" (not "not found") for missing keys.
  statement {
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.site.arn]
  }
}

resource "aws_iam_role_policy" "web_s3" {
  name   = "read-site-bucket"
  role   = aws_iam_role.web.id
  policy = data.aws_iam_policy_document.web_s3.json
}

# Lets the Lambda write its logs to CloudWatch.
resource "aws_iam_role_policy_attachment" "web_logs" {
  role       = aws_iam_role.web.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# Terraform zips the handler for us.
# The Lambda package: the handler and API, plus the ERP export mapping and the erp.py
# oracle it imports (both copied unchanged to the zip root).
data "archive_file" "web" {
  type        = "zip"
  output_path = "${path.module}/web.zip"

  source {
    content  = file("${path.module}/../backend/web/handler.py")
    filename = "handler.py"
  }
  source {
    content  = file("${path.module}/../backend/web/api.py")
    filename = "api.py"
  }
  source {
    content  = file("${path.module}/../src/erp_export.py")
    filename = "erp_export.py"
  }
  source {
    content  = file("${path.module}/../erp.py")
    filename = "erp.py"
  }
}

resource "aws_lambda_function" "web" {
  function_name    = "invoice2erp-web"
  role             = aws_iam_role.web.arn
  runtime          = "python3.13"
  handler          = "handler.handler"
  filename         = data.archive_file.web.output_path
  source_code_hash = data.archive_file.web.output_base64sha256
  timeout          = 10
  memory_size      = 128

  environment {
    variables = {
      SITE_BUCKET   = aws_s3_bucket.site.id
      INVOICE_TABLE = "invoice2erp-invoices"
    }
  }
}

# The public HTTPS address. Auth NONE because this is a public website.
resource "aws_lambda_function_url" "web" {
  function_name      = aws_lambda_function.web.function_name
  authorization_type = "NONE"
}

# Public URLs need both permissions to let anonymous callers in.
resource "aws_lambda_permission" "url_invoke" {
  statement_id           = "AllowPublicUrlInvoke"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.web.function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "url_invoke_function" {
  statement_id             = "AllowPublicUrlInvokeFunction"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.web.function_name
  principal                = "*"
  invoked_via_function_url = true
}

# Uploads every file in ../site (placeholder page for now).
resource "aws_s3_object" "site_files" {
  for_each     = fileset("${path.module}/../site", "**")
  bucket       = aws_s3_bucket.site.id
  key          = each.value
  source       = "${path.module}/../site/${each.value}"
  etag         = filemd5("${path.module}/../site/${each.value}")
  content_type = lookup({ html = "text/html", css = "text/css", js = "application/javascript", json = "application/json", svg = "image/svg+xml" }, regex("[^.]+$", each.value), "application/octet-stream")
}

# ---- Invoice data -------------------------------------------------------
# Provisioned (not on-demand) capacity: 5 RCU + 5 WCU sits inside the
# always-free allowance of 25 each.
resource "aws_dynamodb_table" "invoices" {
  name           = "invoice2erp-invoices"
  billing_mode   = "PROVISIONED"
  read_capacity  = 5
  write_capacity = 5
  hash_key       = "id"

  attribute {
    name = "id"
    type = "S"
  }
}

data "aws_iam_policy_document" "web_dynamodb" {
  statement {
    actions   = ["dynamodb:GetItem", "dynamodb:Scan"]
    resources = [aws_dynamodb_table.invoices.arn]
  }
}

resource "aws_iam_role_policy" "web_dynamodb" {
  name   = "read-invoice-table"
  role   = aws_iam_role.web.id
  policy = data.aws_iam_policy_document.web_dynamodb.json
}
