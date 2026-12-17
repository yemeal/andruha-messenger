#!/usr/bin/env bash
# Run once as root from the project directory on Linux.
set -euo pipefail
umask 077
domain=${1:?Supply the public DNS name}
[[ "$domain" =~ ^[a-z0-9][a-z0-9.-]+\.[a-z]+$ ]] || exit 2
[[ ! -e .secrets/server.env && ! -e .secrets/broker ]] || {
    echo "Existing server credentials, refusing to replace them." >&2
    exit 1
}
mkdir -p .secrets/broker
chmod 700 .secrets
envfile=.secrets/server.env
cat > "$envfile" <<EOF
SITE_DOMAIN=$domain
APP_ENVIRONMENT=production
DEV_LOGS=false
AUTH_COOKIE_SECURE=true
ANDRUHA_NETWORK_NAME=andruha-production
MESSAGING_RECEIPT_WRITES_ENABLED=true
MESSAGING_MESSAGE_DELETE_ENABLED=true
MESSAGING_SEND_REJECTION_SYNC_ENABLED=true
WS_MESSAGE_ATTACHMENTS_ENABLED=true
WS_KAFKA_BOOTSTRAP_SERVERS=messaging-kafka:29092
MESSAGES_KAFKA_BOOTSTRAP_SERVERS=messaging-kafka:29092
WS_KAFKA_SASL_USERNAME=gateway
WS_DISPATCHER_KAFKA_SASL_USERNAME=dispatcher
MESSAGES_CONSUMER_KAFKA_SASL_USERNAME=consumer
MESSAGES_PUBLISHER_KAFKA_SASL_USERNAME=publisher
EOF
for name in IDENTITY_POSTGRES_PASSWORD PROFILE_POSTGRES_PASSWORD OBJECT_STORAGE_POSTGRES_PASSWORD \
    IDENTITY_INTERNAL_API_TOKEN PROFILE_PROVISIONING_TOKEN PROFILE_PRESENCE_TOKEN \
    OBJECT_STORAGE_SERVICE_TOKEN LINK_PREVIEW_SERVICE_TOKEN WS_KAFKA_SASL_PASSWORD \
    WS_DISPATCHER_KAFKA_SASL_PASSWORD MESSAGES_CONSUMER_KAFKA_SASL_PASSWORD \
    MESSAGES_PUBLISHER_KAFKA_SASL_PASSWORD; do
    printf '%s=%s\n' "$name" "$(openssl rand -hex 32)" >> "$envfile"
done
grep '_KAFKA_SASL_PASSWORD=' "$envfile" > .secrets/broker/bootstrap.env
printf 'CLUSTER_ID=%s\n' "$(openssl rand -base64 16 | tr '+/' '-_' | tr -d '=')" >> .secrets/broker/bootstrap.env

cd .secrets/broker
tmp=$(mktemp -d)
trap 'rm -f "$tmp"/{ca.key,server.key,server.csr,server.pem,extensions} && rmdir "$tmp"' EXIT
openssl req -new -x509 -nodes -newkey rsa:3072 -days 3650 -subj '/CN=Andruha Broker CA' \
    -keyout "$tmp/ca.key" -out ca.pem -addext 'basicConstraints=critical,CA:TRUE' \
    -addext 'keyUsage=critical,keyCertSign,cRLSign' 2>/dev/null
openssl req -new -nodes -newkey rsa:2048 -subj '/CN=messaging-kafka' \
    -keyout "$tmp/server.key" -out "$tmp/server.csr" 2>/dev/null
printf 'subjectAltName=DNS:messaging-kafka\nextendedKeyUsage=serverAuth\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n' > "$tmp/extensions"
openssl x509 -req -in "$tmp/server.csr" -CA ca.pem -CAkey "$tmp/ca.key" -set_serial 1 \
    -out "$tmp/server.pem" -days 1095 -sha256 -extfile "$tmp/extensions"
openssl verify -x509_strict -verify_hostname messaging-kafka -CAfile ca.pem "$tmp/server.pem"
export STORE_PASS="$(openssl rand -hex 24)"
openssl pkcs12 -export -in "$tmp/server.pem" -inkey "$tmp/server.key" -certfile ca.pem \
    -out server.p12 -name broker -passout env:STORE_PASS
cat > server.properties <<EOF
node.id=1
process.roles=broker,controller
controller.quorum.voters=1@127.0.0.1:19093
listeners=ADMIN://127.0.0.1:19092,CONTROLLER://127.0.0.1:19093,REALTIME://:29092
advertised.listeners=ADMIN://127.0.0.1:19092,REALTIME://messaging-kafka:29092
listener.security.protocol.map=ADMIN:PLAINTEXT,CONTROLLER:PLAINTEXT,REALTIME:SASL_SSL
inter.broker.listener.name=ADMIN
controller.listener.names=CONTROLLER
listener.name.realtime.sasl.enabled.mechanisms=SCRAM-SHA-512
listener.name.realtime.scram-sha-512.sasl.jaas.config=org.apache.kafka.common.security.scram.ScramLoginModule required;
ssl.keystore.type=PKCS12
ssl.keystore.location=/broker/server.p12
ssl.keystore.password=$STORE_PASS
ssl.key.password=$STORE_PASS
authorizer.class.name=org.apache.kafka.metadata.authorizer.StandardAuthorizer
super.users=User:ANONYMOUS
auto.create.topics.enable=false
offsets.topic.replication.factor=1
group.initial.rebalance.delay.ms=0
log.retention.hours=72
log.dirs=/var/lib/kafka/data
EOF
chmod 644 ca.pem
chown -R 1000:1000 .
