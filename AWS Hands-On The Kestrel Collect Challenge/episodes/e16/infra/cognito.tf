# Kestrel customers, signing in with their email address.
resource "aws_cognito_user_pool" "users" {
  name                     = "collect-users"
  user_pool_tier           = "ESSENTIALS"
  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]
  deletion_protection      = "ACTIVE"

  password_policy {
    minimum_length    = 12
    require_lowercase = true
    require_uppercase = true
    require_numbers   = true
    require_symbols   = false
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }
}

# The storefront. A browser can't keep a secret, so there isn't one: the
# authorisation code flow with PKCE proves the sign-in instead.
resource "aws_cognito_user_pool_client" "web" {
  name                                 = "collect-web"
  user_pool_id                         = aws_cognito_user_pool.users.id
  generate_secret                      = false
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", "email"]
  supported_identity_providers         = ["COGNITO"]
  callback_urls                        = ["https://${var.domain_name}/auth/callback", "http://localhost:8000/auth/callback"]
  logout_urls                          = ["https://${var.domain_name}/", "http://localhost:8000/"]
  explicit_auth_flows                  = ["ALLOW_REFRESH_TOKEN_AUTH"]
  prevent_user_existence_errors        = "ENABLED"
  read_attributes                      = ["email", "email_verified"]
  write_attributes                     = ["email"]
  access_token_validity                = 60
  id_token_validity                    = 60

  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }
}

# Cognito's sign-in pages, at <prefix>.auth.us-east-1.amazoncognito.com
resource "aws_cognito_user_pool_domain" "auth" {
  domain                = "kestrel-collect-${var.site_suffix}"
  user_pool_id          = aws_cognito_user_pool.users.id
  managed_login_version = 2
}

# Managed login needs a style for each app client. Cognito's own will do.
resource "aws_cognito_managed_login_branding" "web" {
  client_id    = aws_cognito_user_pool_client.web.id
  user_pool_id = aws_cognito_user_pool.users.id

  use_cognito_provided_values = true
}

output "auth_url" {
  value = "https://${aws_cognito_user_pool_domain.auth.domain}.auth.us-east-1.amazoncognito.com"
}

output "web_client_id" {
  value = aws_cognito_user_pool_client.web.id
}
