"""Cards, notices and the button handler of the document library (TASK-100 spec 10). Stub of T100-06: T100-09 writes it.

Contract with core.docs.service (the runner calls these):
- `send(row)`: `row` is a `docs_posts` row. True: sent. False: no access, the row becomes `gone`. An exception: tried again
  after 60, 300 and 3,600 s. Post with `row["nonce"]` and enforce_nonce. A row with place `card` has no text: build the card
  from `svc.version(id=row["version_id"])` and store the message id in `docs_versions.message_id` (buttons.py binds to it).
  Send every row with no allowed mentions and no embeds of addresses (a card may ping the approver role only); the titles in
  `row["text"]` are already escaped.
- `close(version)`: the system ended an open proposal (a newer copy, or the source was removed). `version` is the joined
  row of `svc.version`, with `message_id`."""


class DocsSurface:
    def __init__(self, app):
        self.app = app

    async def send(self, row) -> bool:
        raise NotImplementedError

    async def close(self, version) -> None:
        return None


def make_docs_handler(app):
    async def handler(interaction, action: str, card_id: str) -> None:
        raise NotImplementedError

    return handler
