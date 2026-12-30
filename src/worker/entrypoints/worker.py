"""Entrypoint workera: odkrywa i rejestruje wszystkie workflow z pakietu worker.workflows."""

import asyncio
import logging

import mistralai.workflows as workflows

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("plan-lekcji-worker")


async def main() -> None:
    classes = workflows.discover_all_workflows_in_package("worker.workflows")
    names = []
    for cls in classes:
        # @workflows.workflow.define opakowuje klasę; nazwa może być atrybutem lub polem klasy.
        name = getattr(cls, "name", None) or getattr(cls, "__name__", str(cls))
        names.append(name)
    log.info("Zarejestrowane workflow: %s", names)
    await workflows.run_worker(classes)


if __name__ == "__main__":
    asyncio.run(main())
