from backend.tests.test_live import make_world  # noqa: F401 - isolated real feed and in-memory notifier
from backend.tests.test_page_text import js_parts, run_node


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
    assert not strict.notifier.sent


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
    assert not world.notifier.sent and world.feed.tick()["selected_signal"] is None
    world.feed.announce_selected(plan)
    world.feed.announce_selected(plan)
    assert len(world.notifier.sent) == 1 and world.source.symbol in world.notifier.sent[0][0]
    assert world.feed.snapshot()["selected_signal"]["timeframe"] == "M1"
    assert not world.feed.snapshot()["log"]  # no duplicate legacy M15 admission
    world.pass_seconds(60)
    assert world.feed.tick()["selected_signal"] is None
    assert len(world.notifier.sent) == 1
