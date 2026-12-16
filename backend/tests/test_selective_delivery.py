from backend.tests.test_live import make_world  # noqa: F401 - isolated real feed
from backend.tests.test_page_text import js_parts, run_node
from backend.tests.test_live import codes


def selected(world) -> int:
    return codes(world.feed.snapshot()).count("selected_signal")


def test_browser_announces_only_one_fresh_selected_event_across_ticks_and_snapshots(tmp_path):
    script = js_parts("isNum", "noteSignal", "checkTickSignal", "checkNotifications") + """
    const state = {lost:false}, notif = {baseline:false}, snapshotJob = {fails:1};
    const STORE = {signal:'lastSignal'}, saved = {}, notices = [];
    const readStore = k => saved[k], writeStore = (k,v) => { saved[k] = v; };
    const signalNotice = (row, now, popup) => notices.push([row.side,row.time,popup]);
    const row = (side, time) => ({selected:true, kind:'signal', side, time, expires_at:time+120});
    const raw = row('BUY',200);
    const snap = {selective_only:true, now:200, feed:'ok', selected_signal:null,
      card:raw, log:[raw], alerts:[{level:'down',time:200}]};
    function tick(change) { state.tick = {...snap, ...change}; checkTickSignal(); }
    checkNotifications(snap);
    checkNotifications({...snap, log:[row('SELL',207)], alerts:[{level:'down',time:208}]});
    tick({});
    const selected = row('SELL',210);
    tick({now:210,selected_signal:{...selected,selected:false}});
    checkNotifications({...snap, now:209, selected_signal:selected});
    tick({now:210,feed:'down',selected_signal:selected});
    tick({now:270,selected_signal:selected});
    tick({now:210,selected_signal:selected});
    checkNotifications({...snap, now:220, selected_signal:selected});
    const next = row('BUY',300);
    checkNotifications({...snap, now:301, selected_signal:next});
    tick({now:302,selected_signal:next});
    console.log(JSON.stringify(notices));
    """
    assert run_node(tmp_path, "selective_delivery.js", script) == [["SELL", 210, True], ["BUY", 300, True]]


def test_selective_mode_suppresses_basic_proposals_and_automatic_notifications(make_world):
    control = make_world()
    strict = make_world(selective_only=True)
    control.poll()
    strict.poll()
    batches = []

    class Journal:
        def update(self, frame, rows, now):
            batches.append(rows)

    strict.feed._journal = Journal()
    control.until_signal()
    strict.walk_to(control.source.cursor)
    snapshot = strict.feed.snapshot()
    assert snapshot["selective_only"] and snapshot["selected_signal"] is None
    assert snapshot["log"] == [] and snapshot["card"]["kind"] != "signal"
    assert batches and not any(batches)  # candles still reach the existing outcome tracker
    assert not [code for code in codes(strict.feed.snapshot()) if code in ("selected_signal", "timeframe_signal")]


def test_only_current_committed_plan_can_notify_once(make_world):
    world = make_world(selective_only=True)
    world.poll()
    now = int(world.feed.now())
    at = now // 60 * 60
    plan = {"signal_time": at, "expires_at": at + 120, "timeframe": "M1", "side": "BUY",
            "source": world.source.name, "source_symbol": world.source.symbol, "selective_qualified": True,
            "zone_low": 100., "zone_high": 101., "sl_distance": 3., "tp_distance": 4.}
    for bad in (dict(plan, selective_qualified=False), dict(plan, source_symbol="OTHER"),
                dict(plan, signal_time=at - 60), dict(plan, signal_time=at + 60)):
        world.feed.announce_selected(bad)
    assert selected(world) == 0 and world.feed.tick()["selected_signal"] is None
    world.feed.announce_selected(plan)
    world.feed.announce_selected(plan)
    assert selected(world) == 1
    assert world.feed.snapshot()["selected_signal"]["timeframe"] == "M1"
    assert not world.feed.snapshot()["log"]  # no duplicate legacy M15 admission
    world.pass_seconds(60)
    assert world.feed.tick()["selected_signal"] is None
    assert selected(world) == 1


# --- M1, M5 and M30 are announced beside the M15 rule (2026-12-16) -----------------------------------------


def plan_at(world, at: int, timeframe: str, **change):
    return {"signal_time": at, "expires_at": at + 600, "timeframe": timeframe, "side": "BUY",
            "source": world.source.name, "source_symbol": world.source.symbol,
            "zone_low": 100., "zone_high": 101., "sl_distance": 3., "tp_distance": 4., **change}


def test_a_new_m1_m5_or_m30_plan_is_announced_once_and_m15_never_here(make_world):
    world = make_world()
    world.poll()
    at = int(world.feed.now()) // 60 * 60
    world.feed.announce_position(plan_at(world, at, "M15"))  # M15 has its own rule and alert
    assert "timeframe_signal" not in codes(world.feed.snapshot()) and world.feed.tick()["timeframe_signal"] is None
    for timeframe in ("M1", "M5", "M30"):
        world.feed.announce_position(plan_at(world, at, timeframe))
        world.feed.announce_position(plan_at(world, at, timeframe))  # a repeat of the same plan
    alerts = [a for a in world.feed.snapshot()["alerts"] if a["code"] == "timeframe_signal"]
    assert sorted(a["text"].split(" ·")[0] for a in alerts) == ["M1", "M30", "M5"]
    assert all("BUY дохио" in a["text"] and "сигнал" not in a["text"] for a in alerts)
    notice = world.feed.tick()["timeframe_signal"]
    assert notice["time"] == at and notice["selected"] is False and notice["timeframe"] in ("M1", "M5", "M30")


def test_an_old_foreign_or_selective_plan_is_not_announced(make_world):
    world = make_world()
    world.poll()
    at = int(world.feed.now()) // 60 * 60
    for bad in (plan_at(world, at - 60, "M5"), plan_at(world, at + 60, "M5"),
                plan_at(world, at, "M5", source_symbol="OTHER"), plan_at(world, at, "M5", expires_at=at),
                plan_at(world, at, "M5", side="HOLD")):
        world.feed.announce_position(bad)
    assert "timeframe_signal" not in codes(world.feed.snapshot())
    strict = make_world(selective_only=True)
    strict.poll()
    strict.feed.announce_position(plan_at(strict, int(strict.feed.now()) // 60 * 60, "M5"))
    assert "timeframe_signal" not in codes(strict.feed.snapshot()) and "timeframe_signal" not in strict.feed.tick()


def test_while_the_feed_is_down_no_plan_is_announced(make_world):
    from backend.app.datasource.base import DataSourceError
    world = make_world()
    world.poll()
    world.source.error = DataSourceError("gone")
    world.pass_seconds(120)
    world.poll()
    at = int(world.feed.now()) // 60 * 60
    world.feed.announce_position(plan_at(world, at, "M1"))
    assert "timeframe_signal" not in codes(world.feed.snapshot())


def test_the_page_notifies_one_fresh_timeframe_signal_once_across_ticks_and_snapshots(tmp_path):
    script = js_parts("isNum", "notePlan", "noteSignal", "checkTickSignal", "checkNotifications") + """
    const state = {lost:false}, notif = {baseline:false, lastSignal:0, lastPlan:0}, snapshotJob = {fails:0};
    const STORE = {signal:'lastSignal', plan:'lastPlan'}, saved = {}, notices = [];
    const readStore = k => saved[k], writeStore = (k,v) => { saved[k] = v; };
    const estimatedNow = () => 0;
    const signalNotice = (row, now, popup) => notices.push([row.timeframe,row.side,row.time,popup]);
    const plan = (tf, side, time) => ({selected:false, timeframe:tf, side, time, expires_at:time+600});
    const snap = {selective_only:false, now:100, feed:'ok', log:[], alerts:[], timeframe_signal:null};
    checkNotifications(snap);
    const one = plan('M5','BUY',120);
    state.tick = {...snap, now:121, timeframe_signal:one}; checkTickSignal();
    checkNotifications({...snap, now:122, timeframe_signal:one});
    state.tick = {...snap, now:123, timeframe_signal:one}; checkTickSignal();
    const old = plan('M1','SELL',130);
    state.tick = {...snap, now:200, timeframe_signal:old}; checkTickSignal();
    const down = plan('M30','SELL',240);
    state.tick = {...snap, now:241, feed:'down', timeframe_signal:down}; checkTickSignal();
    const two = plan('M1','SELL',300);
    checkNotifications({...snap, now:301, timeframe_signal:two});
    console.log(JSON.stringify(notices));
    """
    assert run_node(tmp_path, "timeframe_delivery.js", script) == [["M5", "BUY", 120, True], ["M1", "SELL", 300, True]]


def test_the_paper_account_hands_only_new_m1_m5_m30_plans_to_the_announcer():
    from backend.app.timeframe_positions import TimeframePositions
    heard = []
    positions = TimeframePositions.__new__(TimeframePositions)
    positions.now, positions.feed, positions._started = (lambda: 1_000_030.0), ("fake", "XAUTEST"), 999_000
    positions.feed_status, positions.on_position = (lambda: "ok"), heard.append
    rows = [{"timeframe": tf, "signal_time": 1_000_020} for tf in ("M1", "M5", "M15", "M30")]
    rows += [{"timeframe": "M5", "signal_time": 1_000_030 - 60},  # a minute old: too late to act on
             {"timeframe": "M1", "signal_time": 998_000}]  # before this process started (a replay)
    positions._announce_new(rows)
    assert [(r["timeframe"], r["source"], r["source_symbol"]) for r in heard] == [
        ("M1", "fake", "XAUTEST"), ("M5", "fake", "XAUTEST"), ("M30", "fake", "XAUTEST")]
    heard.clear()
    positions.feed_status = lambda: "down"
    positions._announce_new(rows)
    assert heard == []
