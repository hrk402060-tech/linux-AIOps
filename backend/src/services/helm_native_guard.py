"""Helm 3 post-renderer. Compare exact bytes, including comments, before any workload write."""
from hashlib import sha256
import sys


def main(expected: str) -> int:
    manifest = sys.stdin.buffer.read(2 * 1024 * 1024 + 1)
    if not manifest or len(manifest) > 2 * 1024 * 1024 or sha256(manifest.rstrip(b"\n")).hexdigest() != expected:
        return 1
    sys.stdout.buffer.write(manifest)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
