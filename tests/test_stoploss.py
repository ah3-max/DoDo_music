from orchestrator.stoploss import LoopState, StoplossManager


def test_loopstate_counts_and_elapsed():
    s = LoopState(loop_type="selection")
    assert s.iterations == 0 and s.elapsed_minutes() == 0.0
    s.start(); s.start()
    assert s.iterations == 2 and s.started_at is not None
    assert s.elapsed_minutes() < 1.0


def test_manager_state_isolated_per_job_loop():
    m = StoplossManager()
    m.tick("J-0001", "selection")
    m.tick("J-0001", "selection")
    m.tick("J-0002", "selection")
    assert m.get_state("J-0001", "selection").iterations == 2
    assert m.get_state("J-0002", "selection").iterations == 1
    m.reset("J-0001", "selection")
    assert m.get_state("J-0001", "selection").iterations == 0
