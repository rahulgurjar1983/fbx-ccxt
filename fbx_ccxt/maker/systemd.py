import contextlib
import socket


def notifier(env):
    path = env.get("NOTIFY_SOCKET")
    if not path:
        return lambda text: False
    address = "\0" + path[1:] if path.startswith("@") else path

    def send(text):
        with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as s:
            s.connect(address)
            s.sendall(text.encode())
            return True
        return False

    return send
