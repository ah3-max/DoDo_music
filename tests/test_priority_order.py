"""
F4 priority 方向驗收測試。
loop（statemachine）與 list（jobs API）的 order_by 應一致：priority 小 = 先。

注意（brittle）：以下測試用 inspect.getsource 字串比對守 priority 方向。
修改 run_job_loop 或 list_jobs 的排序寫法（即使語意不變）時需同步更新本測試。
"""
import inspect
import pytest


def test_loop_uses_priority_asc():
    """statemachine.run_job_loop 的 order_by 必須是 priority.asc()。"""
    import orchestrator.statemachine as sm
    src = inspect.getsource(sm.run_job_loop)
    assert "priority.asc()" in src, "run_job_loop 應用 priority.asc() 而非 desc()"
    assert "priority.desc()" not in src, "run_job_loop 不可出現 priority.desc()"


def test_list_uses_priority_asc():
    """jobs API list_jobs 的 order_by 必須是 priority.asc()。"""
    import orchestrator.api.jobs as jobs_api
    src = inspect.getsource(jobs_api.list_jobs)
    assert "priority.asc()" in src, "list_jobs 應用 priority.asc()"
