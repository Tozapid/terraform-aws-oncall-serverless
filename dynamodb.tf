# One table for everything (lambda/store.py describes the items):
#
#   pk = SVC#<id>, POLICY#<id>, ROT#<id>, SCHED#<id>, CHAN#<id>  sk = META
#        a service, an escalation policy, a rotation, a schedule, a channel;
#        a service also holds its integration keys (sk = KEY#<id>) and
#        heartbeat monitors (sk = HB#<id>), a schedule its overrides
#        (sk = OVR#<end>#<id>);
#   pk = USER#<email>  sk = PROFILE, CM#<id>, RULE#<id>, FAV#<service>
#        a user, their contact methods, notification rules and favourites;
#   pk = ALERT#<number>  sk = META, LOG#<time>#<rand>
#        an alert with the state of its escalation, and its log;
#   pk = TOKEN#<secret>  the integration keys, heartbeats, calendars and the
#        links of the notifications, looked up by their secret;
#   pk = DEDUP#<service>#<hash>  the open alert of a dedup key;
#   pk = MSG  sk = <time>#<rand>  the message log.
#
# The index "gsi1" lists the items of a kind: gsi1pk = SVC, POLICY, ROT,
# SCHED, CHAN, USER by name, and ALERT#open or ALERT#closed by time.
resource "aws_dynamodb_table" "main" {
  #checkov:skip=CKV_AWS_119:An AWS owned key avoids a dedicated KMS charge.
  #checkov:skip=CKV_AWS_28:Point-in-time recovery is on outside the demo, which the reset rebuilds.
  name         = local.name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  attribute {
    name = "gsi1pk"
    type = "S"
  }

  attribute {
    name = "gsi1sk"
    type = "S"
  }

  global_secondary_index {
    name = "gsi1"
    # key_schema in place of hash_key and range_key, deprecated in the index.
    key_schema {
      attribute_name = "gsi1pk"
      key_type       = "HASH"
    }
    key_schema {
      attribute_name = "gsi1sk"
      key_type       = "RANGE"
    }
    projection_type = "ALL"
  }

  # Closed alerts with their logs, the message log, past overrides and the
  # links of old notifications go when "expires" (epoch seconds) has passed.
  ttl {
    attribute_name = "expires"
    enabled        = true
  }

  # The reset rebuilds the demo; a backup of it has nothing to bring back.
  point_in_time_recovery {
    enabled = !var.demo
  }

  server_side_encryption {
    enabled = true
  }
}
