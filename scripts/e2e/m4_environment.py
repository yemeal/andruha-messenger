"""Extend a private Messages E2E project with the realtime roles."""

import base64
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
import secrets
import uuid

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from environment import ROOT

BROKER = "messaging-kafka"
EDGE_PEER = "api-gateway-peer"
WS_PEER = "websocket-gateway-peer"
WS_NODES = ("websocket-gateway-service", WS_PEER)
MESSAGES_KAFKA_ROLES = ("messages-kafka-consumer", "messages-outbox-publisher")
KAFKA_ROLES = {
    "websocket-gateway-service": "gateway",
    "websocket-event-dispatcher": "dispatcher",
    "messages-kafka-consumer": "messages_consumer",
    "messages-outbox-publisher": "messages_publisher",
}

BROKER_CONFIG = f"""\
node.id=1
process.roles=broker,controller
controller.quorum.voters=1@localhost:19093
listeners=ADMIN://127.0.0.1:19092,CONTROLLER://127.0.0.1:19093,REALTIME://:29092
advertised.listeners=ADMIN://localhost:19092,REALTIME://{BROKER}:29092
listener.security.protocol.map=ADMIN:PLAINTEXT,CONTROLLER:PLAINTEXT,REALTIME:SASL_SSL
inter.broker.listener.name=ADMIN
controller.listener.names=CONTROLLER
listener.name.realtime.sasl.enabled.mechanisms=SCRAM-SHA-512
listener.name.realtime.scram-sha-512.sasl.jaas.config=org.apache.kafka.common.security.scram.ScramLoginModule required;
ssl.keystore.type=PKCS12
ssl.keystore.location=/m4-broker/server.p12
authorizer.class.name=org.apache.kafka.metadata.authorizer.StandardAuthorizer
super.users=User:ANONYMOUS
auto.create.topics.enable=false
offsets.topic.replication.factor=1
group.initial.rebalance.delay.ms=0
log.dirs=/var/lib/kafka/data
"""


def create_broker_files(directory):
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Andruha M4 E2E CA")])
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, BROKER)])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    server = (
        x509.CertificateBuilder()
        .subject_name(server_name)
        .issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(BROKER)]), critical=False
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    password = secrets.token_hex(24)
    (directory / "broker-ca.pem").write_bytes(
        ca.public_bytes(serialization.Encoding.PEM)
    )
    (directory / "server.p12").write_bytes(
        pkcs12.serialize_key_and_certificates(
            b"kafka",
            server_key,
            server,
            [ca],
            serialization.BestAvailableEncryption(password.encode()),
        )
    )
    (directory / "server.properties").write_text(
        f"{BROKER_CONFIG}ssl.keystore.password={password}\nssl.key.password={password}\n",
        encoding="utf-8",
    )
    return password


def add_realtime(directory, config, source, tag):
    passwords = {principal: secrets.token_hex(24) for principal in KAFKA_ROLES.values()}
    broker_dir = directory / "messaging-broker"
    broker_dir.mkdir()
    key_password = create_broker_files(broker_dir)
    scripts = ROOT / "scripts" / "e2e"
    services = config["services"]
    config["volumes"]["messaging_kafka_data"] = {}
    services[BROKER] = {
        "image": source["services"]["kafka"]["image"],
        "entrypoint": ["bash", "/m4-scripts/m4_kafka.sh", "start"],
        "environment": {
            "M4_CLUSTER_ID": base64.urlsafe_b64encode(uuid.uuid4().bytes)
            .decode()
            .rstrip("="),
            "M4_GATEWAY_PASSWORD": passwords["gateway"],
            "M4_DISPATCHER_PASSWORD": passwords["dispatcher"],
            "M4_CONSUMER_PASSWORD": passwords["messages_consumer"],
            "M4_PUBLISHER_PASSWORD": passwords["messages_publisher"],
            "KAFKA_HEAP_OPTS": "-Xms256m -Xmx512m",
        },
        "volumes": [
            "messaging_kafka_data:/var/lib/kafka/data",
            f"{broker_dir.as_posix()}:/m4-broker:ro",
            f"{scripts.as_posix()}:/m4-scripts:ro",
        ],
        "healthcheck": {
            "test": [
                "CMD",
                "/opt/kafka/bin/kafka-topics.sh",
                "--bootstrap-server",
                "localhost:19092",
                "--list",
            ],
            "interval": "5s",
            "timeout": "10s",
            "retries": 20,
        },
    }
    for name, principal in KAFKA_ROLES.items():
        service = deepcopy(source["services"][name])
        for field in ("networks", "secrets", "configs", "build", "ports", "profiles"):
            service.pop(field, None)
        service["image"] = service["image"].rsplit(":", 1)[0] + ":" + tag
        service["volumes"] = [
            f"{(broker_dir / 'broker-ca.pem').as_posix()}:/run/m4-kafka-ca.pem:ro"
        ]
        service["environment"].update(
            DEV_LOGS="false",
            KAFKA_SASL_USERNAME=principal,
            KAFKA_SASL_PASSWORD=passwords[principal],
            KAFKA_SASL_MECHANISM="SCRAM-SHA-512",
            KAFKA_SSL_CA_FILE="/run/m4-kafka-ca.pem",
        )
        services[name] = service

    for name in MESSAGES_KAFKA_ROLES:
        services[name]["environment"]["KAFKA_BOOTSTRAP_SERVERS"] = f"{BROKER}:29092"
        services[name]["healthcheck"].update(interval="3s", retries=3, start_period="45s")
    services["messages-kafka-consumer"]["environment"].update(
        KAFKA_COMMAND_GROUP_ID="m4-messages-commands",
        MESSAGING_RECEIPT_WRITES_ENABLED="true",
        MESSAGING_SEND_REJECTION_SYNC_ENABLED="true",
    )
    services["messages-dialogues-service"]["environment"].update(
        MESSAGING_MESSAGE_DELETE_ENABLED="true", MESSAGING_RECEIPT_WRITES_ENABLED="true"
    )
    for name in ("websocket-gateway-service", "websocket-event-dispatcher"):
        services[name]["environment"].update(
            WS_KAFKA_BOOTSTRAP_SERVERS=f"{BROKER}:29092",
            WS_KAFKA_DISPATCHER_GROUP="m4-ws-events",
            WS_VALKEY_URL="redis://valkey:6379",
            MESSAGING_RECEIPT_WRITES_ENABLED="true",
        )
    ws = services["websocket-gateway-service"]
    services["websocket-event-dispatcher"]["healthcheck"] = {
        "test": ["CMD", "andruha-websocket-gateway", "healthcheck"],
        "interval": "3s",
        "timeout": "3s",
        "retries": 3,
        "start_period": "30s",
    }
    ws["volumes"].append(
        f"{(directory / 'public.pem').as_posix()}:/run/configs/identity_jwt_public_key:ro"
    )
    ws["ports"] = ["127.0.0.1::8004"]
    ws["environment"]["WS_ALLOWED_ORIGINS"] = "http://127.0.0.1"
    services[WS_PEER] = deepcopy(ws)

    nginx_source = ROOT / "services" / "backend" / "api-gateway" / "nginx.conf"
    peer_config = directory / "nginx-peer.conf"
    peer_config.write_text(
        nginx_source.read_text(encoding="utf-8").replace(
            "websocket-gateway-service:8004", f"{WS_PEER}:8004"
        ),
        encoding="utf-8",
    )
    services[EDGE_PEER] = deepcopy(services["api-gateway"])
    services[EDGE_PEER]["volumes"] = [
        f"{peer_config.as_posix()}:/etc/nginx/nginx.conf:ro"
    ]
    return {key_password, *passwords.values()}


def set_edge_origins(path, config, urls):
    for name in WS_NODES:
        config["services"][name]["environment"]["WS_ALLOWED_ORIGINS"] = ",".join(urls)
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")
