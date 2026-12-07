"""The trade tape and the footprint the terminal draws from it."""
from quorum.models import Candle, Trade
from quorum.orderflow import Tape, footprint, nice_step

MIN = 60_000


def trade(ts, price, qty, buy, tid=""):
    return Trade(ts, price, qty, buy, tid or f"{ts}-{price}-{qty}")


def test_the_tape_skips_trades_it_already_has():
    tape = Tape()
    tape.add([trade(1000, 10, 1, True, "a"), trade(2000, 10, 1, True, "b")], limit_hit=False)
    tape.add([trade(2000, 10, 1, True, "b"), trade(2000, 11, 1, False, "c"), trade(3000, 12, 1, True, "d")], False)
    assert [t.id for t in tape.trades] == ["a", "b", "c", "d"]
    assert tape.since == 3000 and tape.covered_from == 1000


def test_a_full_batch_that_skips_ahead_restarts_coverage():
    tape = Tape()
    tape.add([trade(1000, 10, 1, True)], limit_hit=False)
    tape.add([trade(9000, 10, 1, True), trade(9500, 10, 1, True)], limit_hit=True)  # trades between may be lost
    assert tape.covered_from == 9000
    tape.add([trade(9500, 10, 1, True), trade(9600, 10, 1, True)], limit_hit=True)  # full, but it overlaps
    assert tape.covered_from == 9000


def test_footprint_counts_each_side_at_each_level_from_the_first_whole_bar():
    trades = [
        trade(30_000, 100.4, 9, True),             # in a bar the tape joined halfway: left out
        trade(MIN + 1, 100.4, 2, True), trade(MIN + 2, 100.6, 1, False),
        trade(MIN + 3, 101.2, 3, True), trade(MIN + 4, 100.1, 4, False),
    ]
    fp = footprint(trades, MIN, 0.5, covered_from=30_000, first_bar=0)
    assert list(fp) == [MIN]
    bar = fp[MIN]
    assert bar["levels"] == [[101.0, 0.0, 3.0], [100.5, 1.0, 0.0], [100.0, 4.0, 2.0]]
    assert bar["volume"] == 10 and bar["delta"] == 0  # 3 + 2 lifted the ask, 1 + 4 hit the bid
    assert bar["poc"] == 100.0


def test_footprint_marks_three_to_one_diagonal_imbalances():
    trades = [trade(1, 101, 9, True), trade(2, 100, 2, False), trade(3, 100, 1, True), trade(4, 99, 6, False)]
    bar = footprint(trades, MIN, 1, covered_from=0, first_bar=0)[0]
    assert bar["buy_imbalance"] == [101]  # 9 lifted at 101 against 2 hit one level down
    assert bar["sell_imbalance"] == [99]  # 6 hit at 99 against 1 lifted one level up


def test_no_footprint_without_a_tape():
    assert footprint([], MIN, 1, covered_from=None, first_bar=0) == {}


def test_price_step_is_a_round_number_near_a_tenth_of_a_candle():
    candles = [Candle(i * MIN, 100, 100 + r, 100, 100, 1) for i, r in enumerate([40, 60, 50, 55, 45])]
    assert nice_step(candles) == 5
    assert nice_step([Candle(0, 1, 1.0023, 1, 1, 1)]) == 0.00025
    assert nice_step([Candle(0, 1, 1, 1, 1, 1)]) == 0.0


async def test_the_terminal_serves_candles_from_the_account(engine, team):
    acc = next(iter(engine.accounts.values()))
    data = await engine.terminal(f"{acc.id}:BTC/USDT", "1h")
    assert data["timeframe"] == acc.connector.timeframe  # the fake exchange charts only its own timeframe
    assert len(data["candles"]) > 100 and data["step"] > 0
    assert data["book"] is None and data["footprint"] == {}
