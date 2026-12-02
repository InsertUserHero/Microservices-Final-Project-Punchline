#!/bin/sh
# Creates the 7 Punchline Kafka topics with their partition counts and retention.
# usage: create_topics.sh <bootstrap-server> <replication-factor>
# Exits non-zero if any topic could not be created, so a Kubernetes Job retries.
set -eu

BOOTSTRAP="$1"
RF="$2"
KT=/opt/kafka/bin/kafka-topics.sh

HOUR=3600000
DAY=86400000

echo "Waiting for Kafka at $BOOTSTRAP ..."
i=0
until "$KT" --bootstrap-server "$BOOTSTRAP" --list >/dev/null 2>&1; do
  i=$((i + 1))
  if [ "$i" -ge 60 ]; then
    echo "Kafka did not become ready in time" >&2
    exit 1
  fi
  sleep 2
done

# name:partitions:retention_ms
for spec in \
  "game.events:6:$((24 * HOUR))" \
  "answers.submitted:6:$((24 * HOUR))" \
  "votes.cast:12:$((24 * HOUR))" \
  "matchup.results:6:$((7 * DAY))" \
  "scores.updated:6:$((7 * DAY))" \
  "metrics.requests:6:$((3 * DAY))" \
  "dlq:3:$((7 * DAY))"; do
  name=$(echo "$spec" | cut -d: -f1)
  parts=$(echo "$spec" | cut -d: -f2)
  retention=$(echo "$spec" | cut -d: -f3)
  "$KT" --bootstrap-server "$BOOTSTRAP" --create --if-not-exists \
    --topic "$name" --partitions "$parts" --replication-factor "$RF" \
    --config "retention.ms=$retention"
  echo "ok: $name ($parts partitions, retention ${retention} ms)"
done

echo "All topics ready."
