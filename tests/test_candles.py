import math

from otc_agent.candles import CandleEngine, TickValidator
from otc_agent.models import Tick


def feed(e, pts):
    return [c for t, p in pts for c in e.on_tick(t, p)]


def test_ohlc_and_boundaries():
    e = CandleEngine(5)
    out = feed(e, [(98, 9), (100, 1), (101, 3), (104.999, 2), (105, 7)])
    c = out[1]
    assert (c.start, c.end, c.open, c.high, c.low, c.close, c.ticks) == (100, 105, 1, 3, 1, 2, 3)
    assert not out[0].complete and c.complete          # joined mid-candle -> first is partial
    assert e.forming.start == 105                      # a tick exactly on the boundary opens the next candle


def test_all_intervals_align():
    for i in (5, 15, 30, 60):
        e = CandleEngine(i)
        feed(e, [(1000 + k, 1 + k) for k in range(300)])
        assert all(c.start % i == 0 for c in e.closed)
        assert all(c.ticks == i for c in list(e.closed)[1:])


def test_closed_candle_never_changes():
    e = CandleEngine(5)
    feed(e, [(100, 1), (105, 2), (110, 3)])
    before = [c.dict() for c in e.closed]
    e.on_tick(107, 99)                                 # late tick for a closed bucket
    assert [c.dict() for c in e.closed] == before and e.late == 1


def test_out_of_order_tick_does_not_set_close():
    e = CandleEngine(5)
    feed(e, [(100, 1), (103, 2), (101, 5)])
    assert e.forming.close == 2 and e.forming.high == 5


def test_short_hole_is_filled_flat_and_flagged():
    e = CandleEngine(5, max_flat_fill=3)
    feed(e, [(95, 1), (100, 2), (116, 4)])
    cs = list(e.closed)
    assert [c.start for c in cs] == [95, 100, 105, 110]
    assert all(c.filled and c.ticks == 0 and c.high == c.low == 2 for c in cs[2:])


def test_long_hole_breaks_continuity():
    e = CandleEngine(5, max_flat_fill=3)
    feed(e, [(t, 1) for t in range(100, 130)] + [(200, 1)])
    seg = e.segment
    feed(e, [(t, 1) for t in range(205, 221)])
    assert seg == 1 and [c.start for c in e.run()] == [205, 210, 215]


def test_feed_gap_marks_candle_unusable():
    e = CandleEngine(5)
    feed(e, [(t, 1) for t in range(100, 112)])
    e.mark_gap()
    feed(e, [(t, 1) for t in range(113, 126)])
    bad = next(c for c in e.closed if c.start == 110)
    assert not bad.complete and [c.start for c in e.run()] == [120]


def test_flush_closes_on_time_only_after_grace():
    e = CandleEngine(5, grace=0.5)
    e.on_tick(100, 1)
    assert not e.flush(105.4) and len(e.flush(105.5)) == 1 and e.forming is None
    e.on_tick(104.9, 9)
    assert e.late == 1


def test_validator():
    v = TickValidator()
    assert v.check(Tick(100, 1.0), 100) == "ok"
    assert v.check(Tick(100, 1.0), 100) == "duplicate"
    assert v.check(Tick(99, 1.0), 100) == "late"
    for bad in (Tick(101, math.nan), Tick(101, 0), Tick(101, -1), Tick(math.inf, 1), Tick(500, 1)):
        assert v.check(bad, 100) == "invalid"
    assert v.last.ts == 100
