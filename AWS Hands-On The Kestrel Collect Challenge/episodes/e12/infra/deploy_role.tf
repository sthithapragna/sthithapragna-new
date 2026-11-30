# A second role, for deploying the storefront. Only a job running in the
# production environment can assume it, and it can only write the site.
data "aws_iam_policy_document" "github_deploy_trust" {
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
      values   = ["${local.github_repo_sub}:environment:production"]
    }
  }
}

resource "aws_iam_role" "github_deploy" {
  name                 = "collect-github-deploy"
  description          = "Deploys the storefront from ${var.github_owner}/${var.github_repo}, production environment only"
  assume_role_policy   = data.aws_iam_policy_document.github_deploy_trust.json
  max_session_duration = 3600
}

# Exactly what tools/deploy.py does, on this one bucket.
resource "aws_iam_role_policy" "github_deploy_site" {
  name = "deploy-storefront"
  role = aws_iam_role.github_deploy.id

  policy = jsonencode({
    Version = "2012-10-17"

    Statement = [
      {
        Sid      = "ListReleases"
        Effect   = "Allow"
        Action   = "s3:ListBucket"
        Resource = aws_s3_bucket.site.arn
      },
      {
        Sid      = "WriteReleasesAndPage"
        Effect   = "Allow"
        Action   = "s3:PutObject"
        Resource = ["${aws_s3_bucket.site.arn}/releases/*", "${aws_s3_bucket.site.arn}/index.html"]
      },
      {
        Sid      = "PruneOldReleases"
        Effect   = "Allow"
        Action   = "s3:DeleteObject"
        Resource = "${aws_s3_bucket.site.arn}/releases/*"
      },
    ]
  })
}
