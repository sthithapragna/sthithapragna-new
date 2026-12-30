# Episode 22: one client can't flood the site or the API.
#
# The Free plan's web ACL (episode 05) belongs to the plan, so Terraform only
# refers to it (cdn.tf). This adds one rule to it, and owns only that rule.
# The Free plan allows 5 rules in all, AWS's managed rules included.
resource "aws_wafv2_web_acl_rule" "rate_limit" {
  web_acl_arn = data.aws_wafv2_web_acl.free_plan.arn
  name        = "collect-rate-limit"
  priority    = 10

  # More than 1,000 requests in five minutes from one IP address: block that
  # address until it slows down. A customer clicking around sends a few dozen.
  # Five minutes is the only window the CloudFront Free plan allows: a shorter
  # one fails with WAFFeatureNotIncludedInPricingPlanException. AWS WAF checks
  # about every 10 seconds, so a flood gets through for a little while before
  # the blocking starts, and an address stays blocked until its five-minute
  # count falls back under the limit.
  action {
    block {}
  }

  statement {
    rate_based_statement {
      limit                 = 1000
      evaluation_window_sec = 300
      aggregate_key_type    = "IP"
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "collect-rate-limit"
    sampled_requests_enabled   = true
  }
}
