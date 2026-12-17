"""Проверки изоляции медиахранилища без запуска контейнеров и доступа к сети."""

import unittest
from pathlib import Path

from m5_environment import BLOB_STORE, DATABASE, STORAGE, add_media


class MediaEnvironmentTests(unittest.TestCase):
    def test_media_stack_replaces_external_storage_and_credentials_with_minio(self):
        source = {
            "services": {
                name: {"environment": {}, "healthcheck": {}}
                for name in (BLOB_STORE, DATABASE, STORAGE)
            }
        }
        external = source["services"][STORAGE]["environment"]
        external.update(
            OBJECT_STORAGE_S3_ENDPOINT="https://external.invalid",
            OBJECT_STORAGE_PUBLIC_URL="https://public.invalid",
            OBJECT_STORAGE_S3_REGION="external-region",
            OBJECT_STORAGE_BUCKET="external-bucket",
            OBJECT_STORAGE_S3_ACCESS_KEY="external-writer",
            OBJECT_STORAGE_S3_SECRET_KEY="external-writer-secret",
            OBJECT_STORAGE_S3_READ_ACCESS_KEY="external-reader",
            OBJECT_STORAGE_S3_READ_SECRET_KEY="external-reader-secret",
            OBJECT_STORAGE_CREATE_BUCKET="false",
        )
        config = {"services": {}, "volumes": {}}
        add_media(Path("isolated"), config, source, "unit-test")

        services = config["services"]
        storage = services[STORAGE]["environment"]
        minio = services[BLOB_STORE]["environment"]
        self.assertEqual(storage["OBJECT_STORAGE_S3_ENDPOINT"], "http://minio:9000")
        self.assertEqual(storage["OBJECT_STORAGE_PUBLIC_URL"], "http://minio:9000")
        self.assertEqual(storage["OBJECT_STORAGE_CREATE_BUCKET"], "true")
        self.assertEqual(storage["OBJECT_STORAGE_S3_REGION"], "us-east-1")
        self.assertEqual(
            storage["OBJECT_STORAGE_S3_ACCESS_KEY"], minio["MINIO_ROOT_USER"]
        )
        self.assertEqual(
            storage["OBJECT_STORAGE_S3_SECRET_KEY"], minio["MINIO_ROOT_PASSWORD"]
        )
        self.assertNotIn("OBJECT_STORAGE_S3_READ_ACCESS_KEY", storage)
        self.assertNotIn("OBJECT_STORAGE_S3_READ_SECRET_KEY", storage)
        self.assertEqual(external["OBJECT_STORAGE_BUCKET"], "external-bucket")
        for key in (
            "OBJECT_STORAGE_BUCKET",
            "OBJECT_STORAGE_S3_ACCESS_KEY",
            "OBJECT_STORAGE_S3_SECRET_KEY",
        ):
            with self.subTest(key=key):
                self.assertNotEqual(storage[key], external[key])
