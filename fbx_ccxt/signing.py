import hashlib
import hmac


def message(generation, timestamp, nonce, method, target, body):
    fields = [generation, str(timestamp), str(nonce), method.upper(), target, hashlib.sha256(body).hexdigest()]
    return "\n".join(fields).encode()


def sign(secret, generation, timestamp, nonce, method, target, body):
    return hmac.new(secret, message(generation, timestamp, nonce, method, target, body), hashlib.sha256).hexdigest()


class Nonces:
    def __init__(self):
        self.last = 0

    def next(self, now_us):
        self.last = max(self.last + 1, now_us)
        return self.last
