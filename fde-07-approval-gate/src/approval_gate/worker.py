"""The worker: a process that polls Temporal for work and runs workflow + activity code.

Run as many as you like, on as many machines as you like. Kill any of them at any moment:
Temporal hands their work to another worker, which REPLAYS the workflow's history and
carries on. Workers hold no state of their own; that's what makes them disposable.
"""

from __future__ import annotations

import asyncio

import httpx
from temporalio.client import Client
from temporalio.worker import Worker

from .activities import Activities
from .config import Settings
from .slack import SlackClient
from .workflow import PurchaseApprovalWorkflow


def build_worker(client: Client, s: Settings, transport: httpx.AsyncBaseTransport | None = None, **worker_options) -> Worker:
    slack = SlackClient(s.slack_bot_token, s.slack_api_url, s.slack_channel, transport)
    acts = Activities(slack, s.procurement_url, s.directory_path, transport)
    return Worker(
        client,
        task_queue=s.task_queue,
        workflows=[PurchaseApprovalWorkflow],
        activities=[acts.load_policy, acts.post_approval_request, acts.post_reminder,
                    acts.update_approval_message, acts.close_approval_message, acts.create_purchase_order],
        **worker_options,
    )


async def run_worker(s: Settings) -> None:
    client = await Client.connect(s.temporal_address, namespace=s.temporal_namespace)
    print(f"worker polling task queue '{s.task_queue}' on {s.temporal_address}", flush=True)
    await build_worker(client, s).run()


if __name__ == "__main__":
    asyncio.run(run_worker(Settings()))
