"""Exercise journal, fencing and real HAProxy traffic over private Unix sockets."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
import json
import shutil
import socket
import socketserver
import sqlite3
import subprocess
import sys
from threading import Thread
import time
import unittest
from unittest.mock import patch

import test_continuity_run as cold
import test_continuity_takeover as switch

sys.path.insert(0, str(cold.BASE / "scripts"))
try:
    import continuity_cycle as cycle
    import continuity_gate as gate
    import continuity_replica as data
finally:
    del sys.path[0]


@unittest.skipUnless(sys.platform == "linux", "Linux durable gateway and directory locks")
class Journal(cold.Job):
    def setUp(self) -> None:
        super().setUp()
        self.hub = self.root / "hub"
        self.stream, self.a, self.b = (cold.uid(k) for k in range(50, 53))
        data.initialize(self.hub, self.stream, self.a, self.b)

    def test_copy_deletion_and_refuse_ungranted_writer(self) -> None:
        data.write(self.hub, self.stream, self.a, 1, {"book": "one", "old": "discard"})
        data.write(self.hub, self.stream, self.a, 1, {"book": "two", "old": None})
        with self.assertRaises(ValueError):
            data.write(self.hub, self.stream, self.b, 1, {"book": "split"})
        self.assertEqual(data.follow(self.hub, self.stream, self.b), 2)
        self.assertEqual(data.follow(self.hub, self.stream, self.b), 0)
        self.assertEqual(data.read(self.hub, self.stream, self.b)["values"], {"book": "two"})

    def test_tampered_log_is_not_committed_to_healthy_replica(self) -> None:
        data.write(self.hub, self.stream, self.a, 1, {"book": "one"})
        db = sqlite3.connect(self.hub / "journal.db")
        self.addCleanup(db.close)
        db.execute("""UPDATE changes SET payload='{"other":"value"}' WHERE seq=1""")
        db.commit()
        with self.assertRaises(ValueError):
            data.follow(self.hub, self.stream, self.b)
        self.assertEqual(data.read(self.hub, self.stream, self.b)["checkpoint"], 0)


class Service(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        assert self.path == "/continuity/v1/ready"
        record = self.server.record
        value = data.read(record["root"], record["stream"], record["site"])
        body = json.dumps({"site": record["site"], "cluster_uid": cold.uid(9),
                           "recovery_batch": record["batch"], "checkpoint": value["checkpoint"],
                           "marker_sha256": value["marker_sha256"]}).encode()
        self.send_response_only(record["status"])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        assert self.path == "/orders"
        row = self.server.record
        body = self.rfile.read(int(self.headers["Content-Length"]))
        data.write(row["root"], row["stream"], row["site"], row["generation"], {"orders": body.decode()})
        self.send_response_only(201)
        self.send_header("Content-Length", "0")
        self.end_headers()


def stop(proxy: subprocess.Popen) -> None:
    proxy.terminate()
    proxy.wait(timeout=5)


@unittest.skipUnless(sys.platform == "linux" and shutil.which("haproxy"), "requires local HAProxy")
class HAProxy(cold.Job):
    def setUp(self) -> None:
        fixture = switch.Takeover()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.plan, self.job, self.root = fixture.plan, fixture.job, fixture.root
        self.a, self.b, self.stream = fixture.old, fixture.new, cold.uid(81)
        self.hub = self.root / "hub"
        data.initialize(self.hub, self.stream, self.a, self.b)
        start = data.read(self.hub, self.stream, self.a)
        self.plan.update(gateway=str(self.hub), mode="cycle", stream=self.stream, returns=2,
                         timeout_seconds=25, marker_sha256=start["marker_sha256"])
        self.primary = self.service(self.a, 1, None)
        self.standby = self.service(self.b, 2, cold.uid(1))
        config = self.root / "ha.cfg"
        config.write_text(f"""global
  stats socket {self.hub}/admin.sock level admin mode 600
  nbthread 1
defaults
  mode http
  timeout client 5s
  timeout connect 3s
  timeout server 5s
  option http-server-close
frontend business
  bind {self.hub}/public.sock mode 600
  use_backend %[str(app),map({self.hub}/routes.map)]
backend primary
  server a {self.hub}/{self.a}.sock
backend standby
  server b {self.hub}/{self.b}.sock
""")
        proc = subprocess.Popen(["haproxy", "-db", "-f", str(config)])
        self.addCleanup(stop, proc)
        for _ in range(100):
            if (self.hub / "public.sock").exists():
                break
            self.assertIsNone(proc.poll())
            time.sleep(.03)

    def service(self, site: str, generation: int, batch: str | None) -> dict:
        row = {"root": self.hub, "site": site, "batch": batch, "stream": self.stream,
               "status": 200, "generation": generation}
        server = socketserver.UnixStreamServer(str(self.hub / (site + ".sock")), Service)
        server.record = row
        Thread(target=server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return row

    def order(self, value: str) -> None:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(4)
            client.connect(str(self.hub / "public.sock"))
            client.sendall(f"POST /orders HTTP/1.0\r\nContent-Length: {len(value)}\r\n\r\n{value}".encode())
            self.assertIn(b" 201 ", client.recv(1024))

    def test_real_requests_follow_failover_and_failback(self) -> None:
        self.assertEqual(self.run_job(check=True), 0, self.stderr.getvalue())
        self.order("one")
        self.primary["status"] = 503
        with ThreadPoolExecutor(1) as pool:
            done = pool.submit(self.run_job, False, cold.uid(5))
            for _ in range(250):
                value = gate.owner(self.hub)
                if done.done() or value["site"] == self.b and value["active"]:
                    break
                time.sleep(.04)
            self.assertEqual(gate.owner(self.hub)["site"], self.b, self.stderr.getvalue())
            self.assertEqual(data.read(self.hub, self.stream, self.b)["values"]["orders"], "one")
            self.order("two")
            self.primary.update(status=200, generation=3)
            self.assertEqual(done.result(timeout=30), 0, self.stderr.getvalue())
        self.assertEqual(gate.grant(self.hub, self.a, 3)["checkpoint"], 2)
        self.assertEqual(data.read(self.hub, self.stream, self.a)["values"]["orders"], "two")
        self.assertEqual((self.hub / "routes.map").read_text(), "app primary\n")
        self.order("three")
        self.assertEqual(data.read(self.hub, self.stream, self.a)["values"]["orders"], "three")
        result = json.loads((self.job / "result.json").read_bytes())
        self.assertEqual(result["status"], "returned")
        self.assertEqual((result["forward_records"], result["return_records"]), (1, 1))

    def test_unconfirmed_proxy_change_blocks_writers(self) -> None:
        self.primary["status"] = 503
        with patch.object(cycle, "switch_proxy", side_effect=TimeoutError):
            self.assertEqual(self.run_job(confirm=cold.uid(5)), 1)
        self.assertFalse(gate.owner(self.hub)["active"])
        self.assertFalse((self.job / "result.json").exists())
