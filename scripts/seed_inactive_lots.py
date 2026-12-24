from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from database.models import FunPayAccount  # noqa: E402
from database.session import get_session_sync  # noqa: E402
from services import lot_category_search, lots_inventory  # noqa: E402
from telegram.handlers.settings.lots_products import _get_fp_account  # noqa: E402


def nodes_to_check(profile_lots: list[dict], catalog: list[dict]) -> list[int]:
    own = {int(lot["node_id"]) for lot in profile_lots if lot.get("node_id")}
    games = {item["game"] for item in catalog if int(item["node"]) in own}
    siblings = {int(item["node"]) for item in catalog if item["game"] in games}
    return sorted(own | siblings)


def main(account_ids: list[int]) -> None:
    for account_id in account_ids:
        with get_session_sync() as session:
            account = session.get(FunPayAccount, account_id)
            if account is None:
                print(f"account {account_id}: not found")
                continue
            session.expunge(account)
        fp = _get_fp_account(account)
        profile = fp.get_lots() or []
        catalog = lot_category_search.get_catalog(fp)
        nodes = nodes_to_check(profile, catalog)
        print(f"account {account_id}: {len(profile)} active lots, checking {len(nodes)} categories", flush=True)
        started = time.time()

        def fetch(node: int) -> str:
            response = fp.method("get", f"lots/{node}/trade", raise_not_200=False)
            if response.status_code == 429:
                return "429"
            return response.content.decode(errors="ignore")

        def progress(done: int, total: int, added: int) -> None:
            if done % 50 == 0 or done == total:
                print(f"  {done}/{total} categories, inactive found: {added}, {int(time.time() - started)} s",
                      flush=True)

        added = lots_inventory.seed_inactive_lots(account_id, profile, nodes, fetch, on_progress=progress)
        print(f"account {account_id}: done, inactive lots added: {added}", flush=True)


if __name__ == "__main__":
    main([int(arg) for arg in sys.argv[1:]])
