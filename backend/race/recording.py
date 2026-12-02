"""Spool telemetry outside the SQLite writer lock, then commit with the career receipt."""

from math import gcd
from tempfile import TemporaryFile

from ..statistics import telemetry
from ..statistics.models import ChannelBlock
from .session import TICK_US


class Recorder:
    def __init__(self, policy):
        self.policy = policy
        self.spool = TemporaryFile()
        self.rows = {}
        self.stride = (
            gcd(50, policy.period_us // TICK_US)
            if policy.period_us % TICK_US == 0
            else 1
        )

    def collect(self, session, ctx, batch, *, flush=False):
        period = self.policy.period_us
        for eid, rows in batch["rows"].items():
            out = self.rows.setdefault(eid, [])
            for row in rows:
                tick_us = int(row[0]) * TICK_US
                # A slower, asynchronous recorder holds the latest measured native sample.
                at = ((tick_us + period - 1) // period) * period
                if at < tick_us + TICK_US:
                    out.append([at, *row[1:]])
        if not flush and max(map(len, self.rows.values()), default=0) < 256:
            return
        for eid, rows in self.rows.items():
            # A request faster than the sensor produces sparse one-sample blocks.
            size = 1 if period < TICK_US else 4096
            for i in range(0, len(rows), size):
                packet = dict(rows={eid: rows[i : i + size]}, period_ticks=period)
                for block in session.channel_blocks(
                    packet, ctx, period_ticks=period, time_unit_us=1
                ):
                    self.spool.write(block.model_dump_json().encode() + b"\n")
        self.rows.clear()

    def commit(self, db, cid):
        self.spool.seek(0)
        blocks = []
        for line in self.spool:
            blocks.append(ChannelBlock.model_validate_json(line))
            if len(blocks) == 32:
                telemetry.record(db, cid, telemetry.Blocks(blocks=blocks))
                blocks.clear()
        if blocks:
            telemetry.record(db, cid, telemetry.Blocks(blocks=blocks))
