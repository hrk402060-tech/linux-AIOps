"""Contract checks for the portable Docker Compose deployment."""

from pathlib import Path
import re
import unittest

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REQUIRED_DEPLOYMENT_FILES = (
    "compose.yaml",
    "backend/Dockerfile",
    "backend/entrypoint.sh",
    "frontend/Dockerfile",
    "frontend/nginx.conf",
    "frontend/nginx.production.conf",
    "deploy/.env.example",
    "docs/deployment.md",
    "scripts/verify_deployment.sh",
)


class DockerDeploymentTest(unittest.TestCase):
    """Verify the Linux migration and deployment contract."""

    def test_required_deployment_files_exist(self) -> None:
        for file_name in REQUIRED_DEPLOYMENT_FILES:
            with self.subTest(file_name=file_name):
                self.assertTrue((PROJECT_ROOT / file_name).is_file())

    def test_compose_defines_required_services_and_volume(self) -> None:
        compose = (PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8")
        for marker in ("postgres:", "backend:", "frontend:", "postgres_data:"):
            with self.subTest(marker=marker):
                self.assertIn(marker, compose)
        self.assertIn("healthcheck:", compose)

    def test_compression_is_scoped_to_public_assets(self) -> None:
        for name in ("nginx.conf", "nginx.production.conf"):
            with self.subTest(config=name):
                config = (PROJECT_ROOT / "frontend" / name).read_text(encoding="utf-8")
                before, location, rest = config.partition("location /assets/ {")
                self.assertTrue(location, "Missing dedicated static asset location")
                assets, _, after = rest.partition("}")
                self.assertNotIn("gzip on;", before + after)
                self.assertIn("gzip on;", assets)
                self.assertIn("gzip_vary on;", assets)
                self.assertIn("gzip_min_length 1024;", assets)
                self.assertIn("gzip_proxied any;", assets)
                types = assets.partition("gzip_types ")[2].partition(";")[0].split()
                self.assertTrue({"application/javascript", "text/javascript", "text/css"} <= set(types))
                self.assertNotIn("add_header ", assets, "Keep inherited security headers")
                self.assertNotIn("proxy_pass ", assets)

    def test_only_versioned_assets_receive_immutable_cache_control(self) -> None:
        immutable = "public, max-age=31536000, immutable"
        cases = {
            "200:/assets/index-E0AQG3sc.js": immutable,
            "206:/assets/loginPlatformRenderer-B_NSnoU9.js": immutable,
            "304:/assets/vendor.a-268e2A7a.css": immutable,
            "200:/index.html": "no-cache",
            "304:/index.html": "no-cache",
            "200:/assets/index.js": "",
            "200:/assets/index-1234567.js": "",
            "200:/assets/index-123456789.js": "",
            "200:/assets/icon-12345678.png": "",
            "200:/assets/index-12345678.js.map": "",
            "200:/api/v1/assets/index-12345678.js": "",
            "404:/assets/missing-deadbeef.js": "",
            "503:/assets/index-E0AQG3sc.js": "",
        }
        for name in ("nginx.conf", "nginx.production.conf"):
            with self.subTest(config=name):
                config = (PROJECT_ROOT / "frontend" / name).read_text(encoding="utf-8")
                prefix, marker, rest = config.partition('map "$status:$uri" $frontend_cache_control {')
                self.assertTrue(marker, "Cache policy must use final URI and status")
                self.assertNotIn("server {", prefix)
                rules = rest.partition("\n}")[0]
                self.assertIn('default "";', rules)
                patterns = re.findall(r'"~([^"]+)"\s+"([^"]+)";', rules)
                for key, expected in cases.items():
                    value = next((v for pattern, v in patterns if re.search(pattern, key)), "")
                    self.assertEqual(value, expected, key)
                self.assertIn("add_header Cache-Control $frontend_cache_control;", config)
                assets = config.partition("location /assets/ {")[2].partition("}")[0]
                self.assertIn("try_files $uri =404;", assets)
                self.assertIn("try_files $uri $uri/ /index.html;", config)

    def test_compose_does_not_contain_acceptance_secrets(self) -> None:
        compose = (PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.assertNotIn("sentinel-local-review-token", compose)
        self.assertNotIn("CREDENTIAL_MASTER_KEY=", compose)

    def test_kubernetes_target_policy_reaches_backend(self) -> None:
        compose = yaml.safe_load((PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8"))
        environment = compose["services"]["backend"]["environment"]
        template = (PROJECT_ROOT / "deploy/.env.example").read_text(encoding="utf-8").splitlines()
        for name in ("KUBERNETES_API_ALLOWED_CIDRS", "KUBERNETES_API_DENIED_CIDRS"):
            with self.subTest(name=name):
                self.assertEqual(environment[name], "${" + name + ":-}")
                self.assertIn(name + "=", template)

    def test_backend_entrypoint_runs_migrations(self) -> None:
        entrypoint = (PROJECT_ROOT / "backend/entrypoint.sh").read_text(encoding="utf-8")
        self.assertIn("alembic -c alembic.ini upgrade head", entrypoint)

    def test_deployment_verifier_checks_security_boundaries(self) -> None:
        verifier = (PROJECT_ROOT / "scripts/verify_deployment.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("sed 's/\\r$//' deploy/.env", verifier)
        self.assertIn("unauthorized_status", verifier)
        self.assertIn("Plaintext secret found", verifier)
        self.assertIn("alembic_version", verifier)

    def test_deployment_verifier_checks_cmdb_and_incident_closure(self) -> None:
        verifier = (PROJECT_ROOT / "scripts/verify_deployment.sh").read_text(
            encoding="utf-8"
        )
        for marker in (
            "/api/v1/cmdb/businesses",
            "/api/v1/cmdb/applications",
            "/api/v1/cmdb/services",
            "/api/v1/cmdb/apis",
            "/api/v1/cmdb/tree",
            "/api/v1/audit-log?source=cmdb_change",
            "/api/v1/incidents",
            "/timeline",
            '[[ "$migration" == "20260918_24" ]]',
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, verifier)


if __name__ == "__main__":
    unittest.main()
