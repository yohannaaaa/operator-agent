"""Start the operator's front door:  .venv/bin/python -m operator_agent.server"""

from __future__ import annotations

import fcntl
import os
import time

from . import budget, config, models, paid, registry
from .db import Database
from .front_door import FrontDoor
from .gateway import WorldGateway
from .log import log
from .models import Models
from .relay import Relay
from .router import Router


def single_instance():
    """Two copies would each run their own timers and pollers (interim scenario: the double nudge)."""
    f = (config.data_dir() / "server.lock").open("w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        raise SystemExit("another operator server is already running on this data folder") from None
    return f


def main() -> None:
    os.environ["OPERATOR_CALLS_FOR"] = budget.RUN  # these calls are what the reserve is kept for
    lock = single_instance()  # held until the process ends
    registry.load()           # an invalid entry stops the start
    db = Database(config.data_dir() / "operator.db")
    gateway = WorldGateway(db)
    uncertain = gateway.recover()
    if uncertain:
        log("recovered", uncertain_writes=uncertain)
    paid_key = bool(config.get(paid.KEY))
    log("paid_stand_in", ready=paid_key, cap_usd=paid.MAX_PAID_USD)
    router = Router(db, gateway, Models(paid.PaidModels(models, paid.RUN, tries=2, limit_s=models.CALL_LIMIT_S) if paid_key else None))
    router.start()
    relay = Relay(FrontDoor(db, router=router))
    relay.start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        log("server_stopped", reason="Ctrl+C")
    finally:
        router.stop_waiting()
        relay.shutdown()
        lock.close()


if __name__ == "__main__":
    main()
