# The six pilot stores and the test store.
resource "aws_dynamodb_table" "stores" {
  name                        = "collect-stores"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "store_id"
  deletion_protection_enabled = true

  attribute {
    name = "store_id"
    type = "S"
  }
}

# One row per slot that has bookings. No row means nobody has booked it yet.
resource "aws_dynamodb_table" "slots" {
  name                        = "collect-slots"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "store_id"
  range_key                   = "slot_start"
  deletion_protection_enabled = true

  attribute {
    name = "store_id"
    type = "S"
  }

  attribute {
    name = "slot_start"
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }
}

resource "aws_dynamodb_table" "bookings" {
  name                        = "collect-bookings"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "booking_id"
  deletion_protection_enabled = true

  attribute {
    name = "booking_id"
    type = "S"
  }

  attribute {
    name = "customer_id"
    type = "S"
  }

  attribute {
    name = "slot_start"
    type = "S"
  }

  attribute {
    name = "store_day"
    type = "S"
  }

  # "My bookings": one customer's bookings, in slot order.
  global_secondary_index {
    name            = "by_customer"
    projection_type = "ALL"

    key_schema {
      attribute_name = "customer_id"
      key_type       = "HASH"
    }

    key_schema {
      attribute_name = "slot_start"
      key_type       = "RANGE"
    }
  }

  # Grace's list: one store's bookings for one UK day ("0023#2026-10-24").
  global_secondary_index {
    name            = "by_store_day"
    projection_type = "ALL"

    key_schema {
      attribute_name = "store_day"
      key_type       = "HASH"
    }

    key_schema {
      attribute_name = "slot_start"
      key_type       = "RANGE"
    }
  }

  point_in_time_recovery {
    enabled = true
  }
}
