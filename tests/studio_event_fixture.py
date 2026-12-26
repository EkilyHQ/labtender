"""Generate deterministic catalog revisions with the isolated member's signer."""
import time

import studio_events as events
import studio_members as sm
from studio_catalog import row_id


def make_events(writer, count, *, key=1, pad=0):
    """Signed sequential catalog changes. Never populate a real home."""
    j = writer.journal
    stream = sm.digest([writer.me, key])
    uid = row_id(writer.log.group, "mark", key)
    prev = j.events.heads.get(writer.me, events.EMPTY)
    rev, clock = writer.state.revisions.get(stream, 0), j.events.clock
    pages = []
    for n in range(rev, rev + count):
        change = dict(id=uid, type="directory", value=dict(holds={}), observed=n+1, previous=n,
                      scope="studio", files=[], deleted=False)
        if pad:
            change["value"]["fixture"] = "x" * pad
        doc = sm.signed(j.secret, events.EVENT, dict(group=j.state.group, by=writer.me, seq=prev[0]+1,
                        parent=prev[1], clock=clock+1, base=j.state.slot, kind="catalog",
                        op=sm.digest([stream, n])[:32], at=int(time.time()),
                        data=dict(stream=stream, revision=n, changes=[change])))
        pages.append(doc)
        prev, clock = events.cursor(doc), clock + 1
    for i in range(0, len(pages), 128):
        j.events.ingest(pages[i:i + 128])
    return uid, pages
