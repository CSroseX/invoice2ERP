# GitHub Actions OIDC trust and least-privilege deploy role.
#
# Lets GitHub Actions assume a short-lived AWS role on pushes to main without storing
# any long-lived AWS access keys in GitHub. IAM write permissions are intentionally
# omitted so CI can deploy site/Lambda/demo updates but cannot escalate its own access.

locals {
  tfstate_bucket_arn = "arn:aws:s3:::invoice2erp-tfstate-${data.aws_caller_identity.me.account_id}"
  tfstate_key        = "invoice2erp/terraform.tfstate"
  # GitHub uses immutable OIDC subjects (owner/repo IDs appended) for this repo.
  github_sub_prefix = "repo:CSroseX@115336076/invoice2ERP@1368325050"
}

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "github_deploy_assume" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["${local.github_sub_prefix}:ref:refs/heads/main"]
    }
  }
}

resource "aws_iam_role" "github_deploy" {
  name               = "invoice2erp-github-deploy"
  description        = "Assumed by GitHub Actions on main to deploy Invoice2ERP via Terraform"
  assume_role_policy = data.aws_iam_policy_document.github_deploy_assume.json
}

data "aws_iam_policy_document" "github_deploy" {
  # Terraform remote state and native S3 lockfile (no delete permission on the state file).
  statement {
    sid       = "TerraformStateList"
    actions   = ["s3:ListBucket"]
    resources = [local.tfstate_bucket_arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["invoice2erp/*"]
    }
  }
  statement {
    sid       = "TerraformStateReadWrite"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${local.tfstate_bucket_arn}/${local.tfstate_key}"]
  }
  statement {
    sid       = "TerraformStateLock"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${local.tfstate_bucket_arn}/${local.tfstate_key}.tflock"]
  }

  # Website S3 bucket: refresh metadata and sync files under site/ plus config.js.
  statement {
    sid = "SiteBucketMetadata"
    actions = [
      "s3:ListBucket",
      "s3:GetBucketLocation",
      "s3:GetBucketAcl",
      "s3:GetBucketCORS",
      "s3:GetBucketLogging",
      "s3:GetBucketObjectLockConfiguration",
      "s3:GetBucketPolicy",
      "s3:GetBucketPublicAccessBlock",
      "s3:GetBucketRequestPayment",
      "s3:GetBucketTagging",
      "s3:GetBucketVersioning",
      "s3:GetBucketWebsite",
      "s3:GetAccelerateConfiguration",
      "s3:GetEncryptionConfiguration",
      "s3:GetLifecycleConfiguration",
      "s3:GetReplicationConfiguration",
      "s3:PutBucketPublicAccessBlock",
    ]
    resources = [aws_s3_bucket.site.arn]
  }
  statement {
    sid = "SiteObjects"
    actions = [
      "s3:GetObject",
      "s3:GetObjectVersion",
      "s3:GetObjectTagging",
      "s3:PutObject",
      "s3:PutObjectTagging",
      "s3:DeleteObject",
    ]
    resources = ["${aws_s3_bucket.site.arn}/*"]
  }

  # Web and demo processing Lambdas: refresh and update code/config/URL.
  statement {
    sid = "LambdaDeploy"
    actions = [
      "lambda:GetFunction",
      "lambda:GetFunctionConfiguration",
      "lambda:GetFunctionCodeSigningConfig",
      "lambda:GetFunctionUrlConfig",
      "lambda:GetPolicy",
      "lambda:ListVersionsByFunction",
      "lambda:ListTags",
      "lambda:UpdateFunctionCode",
      "lambda:UpdateFunctionConfiguration",
      "lambda:UpdateFunctionUrlConfig",
      "lambda:AddPermission",
      "lambda:RemovePermission",
    ]
    resources = [
      aws_lambda_function.web.arn,
      aws_lambda_function.process.arn,
    ]
  }

  # DynamoDB table: read-only metadata refresh (CI never reads or writes invoice items).
  statement {
    sid = "DynamoDbMetadata"
    actions = [
      "dynamodb:DescribeTable",
      "dynamodb:DescribeContinuousBackups",
      "dynamodb:DescribeTimeToLive",
      "dynamodb:ListTagsOfResource",
    ]
    resources = [aws_dynamodb_table.invoices.arn]
  }

  # ECR repository: auth token, Terraform refresh, and push demo container image.
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid = "EcrProcessRepo"
    actions = [
      "ecr:DescribeRepositories",
      "ecr:ListTagsForResource",
      "ecr:GetLifecyclePolicy",
      "ecr:PutLifecyclePolicy",
      "ecr:DescribeImages",
      "ecr:BatchGetImage",
      "ecr:BatchCheckLayerAvailability",
      "ecr:GetDownloadUrlForLayer",
      "ecr:InitiateLayerUpload",
      "ecr:UploadLayerPart",
      "ecr:CompleteLayerUpload",
      "ecr:PutImage",
    ]
    resources = [aws_ecr_repository.process.arn]
  }

  # CloudWatch log group for the demo Lambda.
  statement {
    sid       = "LogsDescribe"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["arn:aws:logs:${var.region}:${data.aws_caller_identity.me.account_id}:log-group:*"]
  }
  statement {
    sid = "LogsProcessGroup"
    actions = [
      "logs:ListTagsForResource",
      "logs:PutRetentionPolicy",
    ]
    resources = [aws_cloudwatch_log_group.process.arn]
  }

  # Alerts (alerts.tf): read the topic and budget, update the alarms. The topic, subscription and
  # budget are created and changed by a local apply; CI cannot delete them or change billing.
  statement {
    sid = "AlertsTopicRead"
    actions = [
      "sns:GetTopicAttributes",
      "sns:GetSubscriptionAttributes",
      "sns:ListSubscriptionsByTopic",
      "sns:ListTagsForResource",
    ]
    resources = [aws_sns_topic.alerts.arn]
  }
  statement {
    sid = "AlertsAlarms"
    actions = [
      "cloudwatch:DescribeAlarms",
      "cloudwatch:ListTagsForResource",
      "cloudwatch:PutMetricAlarm",
    ]
    resources = ["arn:aws:cloudwatch:${var.region}:${data.aws_caller_identity.me.account_id}:alarm:invoice2erp-*"]
  }
  statement {
    sid       = "AlertsBudgetRead"
    actions   = ["budgets:ViewBudget", "budgets:ListTagsForResource"]
    resources = ["arn:aws:budgets::${data.aws_caller_identity.me.account_id}:budget/${aws_budgets_budget.monthly.name}"]
  }
  statement {
    sid       = "AlertsBudgetBillingRead"
    actions   = ["aws-portal:ViewBilling"]
    resources = ["*"]
  }

  # KMS alias lookup used by data.aws_kms_alias.ssm during refresh.
  statement {
    sid       = "KmsAliasLookup"
    actions   = ["kms:ListAliases"]
    resources = ["*"]
  }
  statement {
    sid       = "KmsDescribeSsmKey"
    actions   = ["kms:DescribeKey"]
    resources = [data.aws_kms_alias.ssm.target_key_arn]
  }

  # Read-only IAM refresh for the existing roles and OIDC provider.
  # No IAM write/policy-mutation permissions are granted to CI.
  statement {
    sid = "IamReadRoles"
    actions = [
      "iam:GetRole",
      "iam:GetRolePolicy",
      "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies",
      "iam:ListRoleTags",
    ]
    resources = [
      aws_iam_role.web.arn,
      aws_iam_role.process.arn,
      aws_iam_role.github_deploy.arn,
    ]
  }
  statement {
    sid       = "IamReadOidc"
    actions   = ["iam:GetOpenIDConnectProvider"]
    resources = [aws_iam_openid_connect_provider.github.arn]
  }

  # Scoped PassRole so Lambda updates can pass only the two app roles to Lambda.
  statement {
    sid     = "PassAppLambdaRoles"
    actions = ["iam:PassRole"]
    resources = [
      aws_iam_role.web.arn,
      aws_iam_role.process.arn,
    ]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "github_deploy" {
  name   = "invoice2erp-github-deploy"
  role   = aws_iam_role.github_deploy.id
  policy = data.aws_iam_policy_document.github_deploy.json
}

output "github_deploy_role_arn" {
  value = aws_iam_role.github_deploy.arn
}
