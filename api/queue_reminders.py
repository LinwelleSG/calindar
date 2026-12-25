import os
import sys
import threading
from flask import Flask, request
from vercel.headers import set_headers
from vercel.queue.sync import accept_and_handle, subscribe

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app import create_app  # noqa: E402
from app.push_service import REMINDER_QUEUE_TOPIC, process_queue_message  # noqa: E402

_flask_app = create_app('production')
_registered_groups: set[str] = set()
_strong_handlers = []
_reg_lock = threading.Lock()


@subscribe(topic=REMINDER_QUEUE_TOPIC)
def _default_reminder_subscriber(payload):
    process_queue_message(payload, _flask_app)


def _ensure_consumer_group_registered(headers_dict: dict[str, str]) -> None:
    """Ensure the Vercel-assigned `ce-vqsconsumergroup` has an active sync subscriber."""
    cg = None
    for k, v in headers_dict.items():
        if k.lower() == 'ce-vqsconsumergroup' and v:
            cg = v
            break
    if not cg:
        return
    with _reg_lock:
        if cg in _registered_groups:
            return

        @subscribe(topic=REMINDER_QUEUE_TOPIC, consumer_group=cg)
        def _dynamic_handler(payload):
            process_queue_message(payload, _flask_app)

        _strong_handlers.append(_dynamic_handler)
        _registered_groups.add(cg)


app = Flask(__name__)


@app.route('/', defaults={'path': ''}, methods=['POST'])
@app.route('/<path:path>', methods=['POST'])
def queue_callback(path: str):
    hdrs = dict(request.headers)
    print(
        f'[calindar-push] queue_callback_received topic={hdrs.get("ce-vqstopic") or hdrs.get("Ce-Vqstopic")} '
        f'cg={hdrs.get("ce-vqsconsumergroup") or hdrs.get("Ce-Vqsconsumergroup")}',
        flush=True,
    )
    set_headers(hdrs)
    _ensure_consumer_group_registered(hdrs)
    accept_and_handle(request.get_data(), hdrs)
    return ('', 200)
