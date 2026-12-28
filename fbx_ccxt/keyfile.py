import getpass
import json
import os
import re
import stat
import sys
from dataclasses import dataclass, field

HEX32 = re.compile(r"[0-9a-f]{32}")
HEX64 = re.compile(r"[0-9a-f]{64}")
NO_ACCOUNT = "0" * 32


class KeyFileError(Exception):
    pass


@dataclass(frozen=True)
class Key:
    account: str
    id: str
    scope: str
    secret: bytes = field(repr=False)


def read_key(path):
    info = os.stat(path)
    if info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise KeyFileError(f"{path} can be read by its group or others; chmod 600 it")
    if info.st_uid != os.getuid():
        raise KeyFileError(f"{path} is not owned by the user running the bot")
    with open(path, encoding="utf-8") as f:
        try:
            line = json.load(f)
        except ValueError as e:
            raise KeyFileError(f"{path} is not JSON") from e
    if not isinstance(line, dict) or set(line) != {"account", "id", "scope", "secret"}:
        raise KeyFileError(f"{path} is not a line from fbx-exchange key create")
    if not (HEX32.fullmatch(str(line["account"])) and HEX32.fullmatch(str(line["id"])) and HEX64.fullmatch(str(line["secret"]))):
        raise KeyFileError(f"{path} has an account, id or secret of the wrong form")
    if line["scope"] not in ("read", "trade"):
        raise KeyFileError(f"{path} has scope {line['scope']!r}")
    return Key(line["account"], line["id"], line["scope"], bytes.fromhex(line["secret"]))


def write_key(path, key_id, secret):
    if not HEX32.fullmatch(key_id) or not HEX64.fullmatch(secret):
        raise KeyFileError("the key id must be 32 and the secret 64 lower-case hex characters")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"account": NO_ACCOUNT, "id": key_id, "scope": "trade", "secret": secret}, f)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python -m fbx_ccxt.keyfile PATH")
    try:
        write_key(sys.argv[1], input("Key id: ").strip(), getpass.getpass("Key secret (not shown): ").strip())
    except (KeyFileError, OSError) as e:
        sys.exit(f"refused: {e}")
