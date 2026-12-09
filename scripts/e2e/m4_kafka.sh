#!/usr/bin/env bash
set -euo pipefail

bin=/opt/kafka/bin
admin=localhost:19092

if [[ "$1" == start ]]; then
    if [[ ! -f /var/lib/kafka/data/meta.properties ]]; then
        "$bin/kafka-storage.sh" format \
            --config /m4-broker/server.properties --cluster-id "$M4_CLUSTER_ID" \
            --add-scram "SCRAM-SHA-512=[name=gateway,password=$M4_GATEWAY_PASSWORD]" \
            --add-scram "SCRAM-SHA-512=[name=dispatcher,password=$M4_DISPATCHER_PASSWORD]" \
            --add-scram "SCRAM-SHA-512=[name=messages_consumer,password=$M4_CONSUMER_PASSWORD]" \
            --add-scram "SCRAM-SHA-512=[name=messages_publisher,password=$M4_PUBLISHER_PASSWORD]"
    fi
    exec "$bin/kafka-server-start.sh" /m4-broker/server.properties
fi

if [[ "$1" != provision ]]; then
    exit 2
fi

for topic in messaging.commands.v1 messaging.events.v1; do
    "$bin/kafka-topics.sh" --bootstrap-server "$admin" --create --if-not-exists \
        --topic "$topic" --partitions 2 --replication-factor 1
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
grant messages_consumer --operation Read --topic messaging.commands.v1 --group m4-messages-commands
grant messages_consumer --operation Write --topic messaging.commands.v1.dlq
grant messages_publisher --operation Write --topic messaging.events.v1
grant dispatcher --operation Read --topic messaging.events.v1 --group m4-ws-events
grant dispatcher --operation Write --topic messaging.events.v1.dlq
grant dispatcher --operation IdempotentWrite --cluster
