"""Inbox written by the adapter's pre-turn hook (contract §4.1). The model never copies a message."""
import hashlib, json, os, tempfile
from .paths import state_dir


def write_inbox(seat, sender, message_id, body):
    d = os.path.join(state_dir(), "inbox")
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"seat": seat, "sender": sender, "message_id": message_id, "body": body}, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(d, f"{seat}.json"))


def read_inbox(seat):
    return json.load(open(os.path.join(state_dir(), "inbox", f"{seat}.json"), encoding="utf-8"))


def dispatch_tag(body):
    return "D" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:8]


def proto_hash(msg):
    src = msg.get("message_id") or (msg["sender"] + "\n" + msg["body"])
    return hashlib.sha256(src.encode("utf-8")).hexdigest()[:12]


def save_dispatch(n, body):
    p = os.path.join(state_dir(), "inbox", f"dispatch-stage-{n}.md")
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(body)
    return p
