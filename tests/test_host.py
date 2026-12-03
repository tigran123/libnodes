"""Host telemetry degrades to a dash; it never takes a page down."""

from __future__ import annotations

import os

from libnodes import host


def test_a_host_with_no_load_average_still_has_stats(tmp_path, monkeypatch):
    """Android's libc has no getloadavg, so Python there has no `os.getloadavg` at all:
    every page that draws the rail was a 500 on the Note 10+ and the Tab S4.
    `raising=False`, because this suite runs there too."""
    monkeypatch.delattr(os, "getloadavg", raising=False)
    stats = host._Sampler().sample(tmp_path)
    assert stats.load is None
    assert stats.disk_total


async def test_the_rail_draws_without_a_load_average(client, monkeypatch):
    monkeypatch.delattr(os, "getloadavg", raising=False)
    monkeypatch.setattr(host, "_sampler", host._Sampler())
    assert (await client.get("/devices")).status_code == 200
