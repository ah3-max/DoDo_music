"""階段三：停損計數持久化到 gate_state['_stoploss']（重啟不歸零）。"""
from types import SimpleNamespace

from orchestrator.stoploss import StoplossManager


def test_snapshot_then_hydrate_new_manager():
    job = SimpleNamespace(id="J-0001", gate_state={"img": "pending"})
    m1 = StoplossManager()
    m1.tick("J-0001", "selection")
    m1.tick("J-0001", "selection")
    m1.snapshot(job)

    # gate_state 併入 _stoploss，且不覆蓋既有 gate 鍵
    assert job.gate_state["img"] == "pending"
    assert job.gate_state["_stoploss"]["selection"]["iterations"] == 2

    # 新 manager（模擬重啟）hydrate 後計數還原
    m2 = StoplossManager()
    m2.hydrate(job)
    assert m2.get_state("J-0001", "selection").iterations == 2


def test_hydrate_empty_is_safe():
    job = SimpleNamespace(id="J-0002", gate_state={})
    m = StoplossManager()
    m.hydrate(job)
    assert m.get_state("J-0002", "qc").iterations == 0


def test_snapshot_reflects_reset():
    job = SimpleNamespace(id="J-0003", gate_state={})
    m = StoplossManager()
    m.tick("J-0003", "qc")
    m.reset("J-0003", "qc")
    m.snapshot(job)
    assert job.gate_state["_stoploss"] == {}
