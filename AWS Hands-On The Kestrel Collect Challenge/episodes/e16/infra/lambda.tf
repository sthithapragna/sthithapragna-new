# The API's code, built by tools/build_api.py. Fixed file modes keep the zip,
# and so its hash, the same on Windows, macOS and the pipeline.
data "archive_file" "api" {
  type             = "zip"
  source_dir       = "${path.module}/../build/api"
  output_path      = "${path.module}/../build/api.zip"
  output_file_mode = "0644"
}

data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "api" {
  name               = "collect-api"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

# Writing its own logs.
resource "aws_iam_role_policy_attachment" "api_logs" {
  role       = aws_iam_role.api.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# Exactly the calls the code makes, on exactly these tables.
resource "aws_iam_role_policy" "api_data" {
  name = "collect-api-data"
  role = aws_iam_role.api.id

  policy = jsonencode({
    Version = "2012-10-17"

    Statement = [
      {
        Sid      = "ReadStores"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:Scan"]
        Resource = aws_dynamodb_table.stores.arn
      },
      {
        Sid      = "ReadAndCountSlots"
        Effect   = "Allow"
        Action   = ["dynamodb:Query", "dynamodb:GetItem", "dynamodb:PutItem"]
        Resource = aws_dynamodb_table.slots.arn
      },
      {
        Sid      = "Bookings"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:PutItem"]
        Resource = aws_dynamodb_table.bookings.arn
      },
      {
        Sid      = "MyBookings"
        Effect   = "Allow"
        Action   = "dynamodb:Query"
        Resource = "${aws_dynamodb_table.bookings.arn}/index/by_customer"
      },
    ]
  })
}

# Two weeks of logs, rather than Lambda's default of keeping them for ever.
resource "aws_cloudwatch_log_group" "api" {
  name              = "/aws/lambda/collect-api"
  retention_in_days = 14
}

resource "aws_lambda_function" "api" {
  function_name    = "collect-api"
  role             = aws_iam_role.api.arn
  runtime          = "python3.14"
  architectures    = ["arm64"]
  handler          = "app.handler"
  filename         = data.archive_file.api.output_path
  source_code_hash = data.archive_file.api.output_base64sha256
  memory_size      = 256
  timeout          = 10

  environment {
    variables = {
      STORES_TABLE   = aws_dynamodb_table.stores.name
      SLOTS_TABLE    = aws_dynamodb_table.slots.name
      BOOKINGS_TABLE = aws_dynamodb_table.bookings.name
    }
  }

  depends_on = [aws_cloudwatch_log_group.api, aws_iam_role_policy_attachment.api_logs]
}
