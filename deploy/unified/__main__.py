"""Run the same installer from the release ZIP and the unpacked directory."""
import sys

sys.dont_write_bytecode = True
from setup import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
