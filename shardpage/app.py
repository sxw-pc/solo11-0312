"""Register the domain operations for the offline command runner."""

from pathlib import Path

from . import contract, inventory, merge, pages, switch
from .store import Store


STORE = Store(Path(__file__).with_name('schema.sql').read_text(encoding='utf-8-sig'), {
    'inventory.install': inventory.install,
    'inventory.availability': inventory.availability,
    'query.grant': contract.grant,
    'query.open': contract.open_query,
    'query.switch': switch.switch,
    'page.begin': pages.begin,
    'page.fill': merge.fill,
    'page.prepare': merge.prepare,
    'page.publish': pages.publish,
    'page.abandon': pages.abandon,
})
