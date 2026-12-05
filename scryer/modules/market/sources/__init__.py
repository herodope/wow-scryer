"""The market adapters: one per addon data file. Each source has a name, a
title, its evidence (measured: the format was read from a real saved file;
source-read: from the addon's code or a write-up), the files it reads, and a
reader returning a Batch.

Auctioneer is not supported: its research findings are in
docs/modules/market.md.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

# auxforever, not aux: AUX is a reserved device name on Windows.
from scryer.modules.market.sources import auctionator, naowh, tsm
from scryer.modules.market.sources import auxforever as aux
from scryer.modules.market.sources.common import Batch, ReadContext


@dataclass(frozen=True)
class Source:
    name: str
    title: str
    evidence: str
    files: Callable[[Path | None], list[Path]]
    read: Callable[[Path, ReadContext], Batch]
    own_scan: bool          # the player's own auction house scans (not server data)


SOURCES = (
    Source(naowh.NAME, naowh.TITLE, naowh.EVIDENCE, naowh.files, naowh.read, True),
    Source(naowh.FEED, naowh.FEED_TITLE, naowh.EVIDENCE, naowh.feed_files, naowh.read_feed, False),
    Source(auctionator.NAME, auctionator.TITLE, auctionator.EVIDENCE, auctionator.files,
           auctionator.read, True),
    Source(aux.NAME, aux.TITLE, aux.EVIDENCE, aux.files, aux.read, True),
    Source(tsm.NAME, tsm.TITLE, tsm.EVIDENCE, tsm.files, tsm.read, False),
)
BY_NAME = {s.name: s for s in SOURCES}
