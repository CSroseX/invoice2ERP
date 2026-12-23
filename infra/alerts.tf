# Alerts: a monthly cost budget and three Lambda alarms, all emailed to var.alert_email.
# Everything here fits the free allowances (2 budgets, 10 alarms, 1,000 SNS emails a month).

variable "alert_email" {
  description = "Address that receives budget and alarm emails. Set it outside the repo (TF_VAR_alert_email)."
  type        = string
  sensitive   = true
}

variable "monthly_budget_usd" {
  description = "Monthly spend that triggers the budget emails, before credits."
  type        = number
  default     = 1
}

# ── Budget: counts cost before credits, so it warns while free-plan credits are being used up.
resource "aws_budgets_budget" "monthly" {
  name         = "invoice2erp-monthly"
  budget_type  = "COST"
  limit_amount = format("%.2f", var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_types {
    include_credit = false
    include_refund = false
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }
}

# ── SNS topic for alarm emails. Not KMS-encrypted: CloudWatch cannot publish to a topic using the
# AWS managed SNS key, and a customer managed key costs money. Alarm emails carry no document data.
resource "aws_sns_topic" "alerts" {
  name = "invoice2erp-alerts"
}

data "aws_iam_policy_document" "alerts_topic" {
  statement {
    sid       = "CloudWatchAlarmsPublish"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.me.account_id]
    }
  }
}

resource "aws_sns_topic_policy" "alerts" {
  arn    = aws_sns_topic.alerts.arn
  policy = data.aws_iam_policy_document.alerts_topic.json
}

# The address must confirm the subscription from the email AWS sends.
resource "aws_sns_topic_subscription" "alerts_email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# ── Lambda alarms. "Errors" counts invocations that crashed or timed out, not HTTP error responses.
locals {
  lambda_error_alarms = {
    process = aws_lambda_function.process.function_name
    web     = aws_lambda_function.web.function_name
  }
}

resource "aws_cloudwatch_metric_alarm" "lambda_errors" {
  for_each            = local.lambda_error_alarms
  alarm_name          = "${each.value}-errors"
  alarm_description   = "${each.value} failed at least once in 5 minutes (crash or timeout)."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = each.value }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

# The demo times out at 300 s; warn when one document takes over 100 s.
resource "aws_cloudwatch_metric_alarm" "process_slow" {
  alarm_name          = "${aws_lambda_function.process.function_name}-slow"
  alarm_description   = "A demo document took over 100 s (timeout is ${aws_lambda_function.process.timeout} s)."
  namespace           = "AWS/Lambda"
  metric_name         = "Duration"
  dimensions          = { FunctionName = aws_lambda_function.process.function_name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 100000
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}
