#!/usr/bin/env bash
set -euo pipefail

bin=/opt/kafka/bin
admin=127.0.0.1:19092
config=/broker/server.properties
if [[ ! -f /var/lib/kafka/data/meta.properties ]]; then
    source /broker/bootstrap.env
    "$bin/kafka-storage.sh" format --config "$config" --cluster-id "$CLUSTER_ID" \
        --add-scram "SCRAM-SHA-512=[name=gateway,password=$WS_KAFKA_SASL_PASSWORD]" \
        --add-scram "SCRAM-SHA-512=[name=dispatcher,password=$WS_DISPATCHER_KAFKA_SASL_PASSWORD]" \
        --add-scram "SCRAM-SHA-512=[name=consumer,password=$MESSAGES_CONSUMER_KAFKA_SASL_PASSWORD]" \
        --add-scram "SCRAM-SHA-512=[name=publisher,password=$MESSAGES_PUBLISHER_KAFKA_SASL_PASSWORD]"
fi

rm -f /tmp/provisioned
"$bin/kafka-server-start.sh" "$config" &
broker=$!
trap 'kill -TERM "$broker" 2>/dev/null || true' TERM INT EXIT
until "$bin/kafka-topics.sh" --bootstrap-server "$admin" --list >/dev/null 2>&1; do
    kill -0 "$broker"
    sleep 2
done
for topic in messaging.commands.v1 messaging.events.v1; do
    "$bin/kafka-topics.sh" --bootstrap-server "$admin" --create --if-not-exists \
        --topic "$topic" --partitions 3 --replication-factor 1
    "$bin/kafka-topics.sh" --bootstrap-server "$admin" --create --if-not-exists \
        --topic "$topic.dlq" --partitions 1 --replication-factor 1 \
        --config max.message.bytes=2097152 --config retention.ms=3600000
done

grant() {
    local principal=$1
    shift
    "$bin/kafka-acls.sh" --bootstrap-server "$admin" --add \
        --allow-principal "User:$principal" "$@"
}
grant gateway --operation Write --topic messaging.commands.v1
grant consumer --operation Read --topic messaging.commands.v1 --group andruha-messages-commands-v1
grant consumer --operation Write --topic messaging.commands.v1.dlq --topic messaging.events.v1
grant publisher --operation Write --topic messaging.events.v1
grant dispatcher --operation Read --topic messaging.events.v1 --group andruha-ws-events-v1
grant dispatcher --operation Write --topic messaging.events.v1.dlq
grant dispatcher --operation IdempotentWrite --cluster
touch /tmp/provisioned
wait "$broker"
