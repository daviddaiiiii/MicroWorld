"""Validate worker evidence for the frozen execution policy."""

import re

from pathology_evidence import need

ISOLATION = "staged-container-v1"
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
CURRENT_REVISION = 2


def verify_worker_receipt(worker, plan):
    need(
        isinstance(worker, dict)
        and worker.get("completed") is True
        and worker.get("network_access") is False,
        "Result needs completed isolated model inference",
    )
    revision = plan.get("harness_revision")
    if revision in (None, 1):
        # Historical outputs may be audited under their original frozen contract.
        need(worker.get("isolation") == "landlock+seccomp", "Historical worker isolation mismatch")
        return
    need(
        revision == CURRENT_REVISION and worker.get("isolation") == ISOLATION,
        "New methods require a fresh staged trial",
    )
    need(
        worker.get("read_only_inputs") is True
        and all(type(worker.get(key)) is int and worker[key] > 0 for key in ("uid", "gid")),
        "Trial requires read-only inputs and an unprivileged identity",
    )
    need(re.fullmatch(r"microworld-[0-9a-f]{32}", str(worker.get("trial_id"))), "Missing trial identity")
    image = worker.get("worker_image")
    need(isinstance(image, str) and IMAGE_ID.fullmatch(image), "Missing worker image identity")
    if "worker_image" in plan:
        need(image == plan["worker_image"], "Worker image differs from the frozen plan")
