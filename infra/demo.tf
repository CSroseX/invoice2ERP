# Demo processing Lambda: a container image (EasyOCR + pipeline) behind its own Function URL.
#
# The two secrets are SecureString SSM parameters created outside Terraform, so their values
# never land in Terraform state:
#   /invoice2erp/openrouter-api-key   OpenRouter API key
#   /invoice2erp/turnstile-secret     Cloudflare Turnstile secret key
#
# First deploy (the Lambda needs an image in ECR before it can be created):
#   terraform -chdir=infra apply -target=aws_ecr_repository.process
#   bash tools/push_process_image.sh
#   terraform -chdir=infra apply

variable "openrouter_key_param" {
  type    = string
  default = "/invoice2erp/openrouter-api-key"
}

variable "turnstile_secret_param" {
  type    = string
  default = "/invoice2erp/turnstile-secret"
}

variable "openrouter_model" {
  type    = string
  default = "meta-llama/llama-3.3-70b-instruct"
}

variable "demo_extra_origins" {
  description = "Extra browser origins allowed to call the demo API (local preview)."
  type        = list(string)
  default     = ["http://127.0.0.1:8765"]
}

data "aws_caller_identity" "me" {}

resource "aws_ecr_repository" "process" {
  name                 = "invoice2erp-process"
  image_tag_mutability = "MUTABLE"
  force_delete         = true
}

# Keep only the newest image: storage is billed per GB-month.
resource "aws_ecr_lifecycle_policy" "process" {
  repository = aws_ecr_repository.process.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "keep only the latest image"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 1 }
      action       = { type = "expire" }
    }]
  })
}

data "aws_ecr_image" "process" {
  repository_name = aws_ecr_repository.process.name
  image_tag       = "latest"
}

# Logs hold one metadata line per request; keep them for one day.
resource "aws_cloudwatch_log_group" "process" {
  name              = "/aws/lambda/invoice2erp-process"
  retention_in_days = 1
}

resource "aws_iam_role" "process" {
  name               = "invoice2erp-process"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

data "aws_kms_alias" "ssm" {
  name = "alias/aws/ssm"
}

# Least privilege: read the two secrets and write to its own log group. No storage access.
data "aws_iam_policy_document" "process" {
  statement {
    actions = ["ssm:GetParameter"]
    resources = [for p in [var.openrouter_key_param, var.turnstile_secret_param] :
    "arn:aws:ssm:${var.region}:${data.aws_caller_identity.me.account_id}:parameter${p}"]
  }
  statement {
    actions   = ["kms:Decrypt"]
    resources = [data.aws_kms_alias.ssm.target_key_arn]
  }
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.process.arn}:*"]
  }
}

resource "aws_iam_role_policy" "process" {
  name   = "process-minimal"
  role   = aws_iam_role.process.id
  policy = data.aws_iam_policy_document.process.json
}

resource "aws_lambda_function" "process" {
  function_name = "invoice2erp-process"
  role          = aws_iam_role.process.arn
  package_type  = "Image"
  image_uri     = "${aws_ecr_repository.process.repository_url}@${data.aws_ecr_image.process.image_digest}"
  timeout       = 300
  memory_size   = 3008

  environment {
    variables = {
      OPENROUTER_KEY_PARAM   = var.openrouter_key_param
      TURNSTILE_SECRET_PARAM = var.turnstile_secret_param
      OPEN_ROUTER_MODEL      = var.openrouter_model
      PRIMARY_PROVIDER       = "OpenRouter"
    }
  }

  depends_on = [aws_cloudwatch_log_group.process, aws_iam_role_policy.process]
}

resource "aws_lambda_function_url" "process" {
  function_name      = aws_lambda_function.process.function_name
  authorization_type = "NONE"
  # The Lambda Web Adapter streams the NDJSON progress events as they happen.
  invoke_mode = "RESPONSE_STREAM"

  cors {
    allow_origins = concat([trimsuffix(aws_lambda_function_url.web.function_url, "/")], var.demo_extra_origins)
    allow_methods = ["POST"]
    allow_headers = ["content-type", "x-turnstile-token"]
    max_age       = 3600
  }
}

resource "aws_lambda_permission" "process_url_invoke" {
  statement_id           = "AllowPublicUrlInvoke"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.process.function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "process_url_invoke_function" {
  statement_id             = "AllowPublicUrlInvokeFunction"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.process.function_name
  principal                = "*"
  invoked_via_function_url = true
}

output "demo_api_url" {
  value = aws_lambda_function_url.process.function_url
}

output "process_repository_url" {
  value = aws_ecr_repository.process.repository_url
}

variable "turnstile_site_key" {
  description = "Cloudflare Turnstile site key (public; it is sent to every browser)."
  type        = string
  default     = "0x4AAAAAAG3cHGKTpchrJxgD"
}

# Tells the demo page where the processing API is. Generated here because the API address
# is only known after the Function URL exists.
resource "aws_s3_object" "demo_config" {
  bucket        = aws_s3_bucket.site.id
  key           = "config.js"
  content_type  = "application/javascript"
  cache_control = "no-cache"
  content = "window.INVOICE2ERP = ${jsonencode({
    demoApi          = aws_lambda_function_url.process.function_url
    turnstileSiteKey = var.turnstile_site_key
  })};\n"
}
