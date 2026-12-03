# An HTTP API in front of collect-api. Every route is listed, so a route we
# haven't written yet is a 404 from API Gateway, not a call to our code.
resource "aws_apigatewayv2_api" "http" {
  name          = "collect-http-api"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "api" {
  api_id                 = aws_apigatewayv2_api.http.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.api.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "api" {
  for_each = toset([
    "GET /api/health",
    "GET /api/stores",
    "GET /api/stores/{store_id}/slots",
  ])

  api_id    = aws_apigatewayv2_api.http.id
  route_key = each.key
  target    = "integrations/${aws_apigatewayv2_integration.api.id}"
}

# The default stage: no stage name in the URL, and every change goes live.
resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.http.id
  name        = "$default"
  auto_deploy = true
}

# Let this API, and only this API, call the function.
resource "aws_lambda_permission" "http_api" {
  statement_id  = "AllowCollectHttpApi"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.http.execution_arn}/*/*"
}

output "api_endpoint" {
  value = aws_apigatewayv2_api.http.api_endpoint
}
