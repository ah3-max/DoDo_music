"""P6/S-027：字卡編輯 + 重組（D3 A 案預設）— fakes，不需 PG。"""
from types import SimpleNamespace

import pytest

from orchestrator.services import captions as C
from orchestrator.services.captions import resolve_captions
from orchestrator.api import jobs as J


def test_resolve_captions_defaults():
    assert resolve_captions(None, "我的影片") == {"intro": "我的影片", "outro": "Thanks for listening"}
    assert resolve_captions({"intro": "早安"}, "T") == {"intro": "早安", "outro": "Thanks for listening"}
    assert resolve_captions({"intro": "", "outro": "掰"}, "T") == {"intro": "T", "outro": "掰"}


class _ExecResult:
    def __init__(self, one=None, many=None):
        self._one = one; self._many = many or []
    def scalar_one_or_none(self): return self._one
    def scalars(self): return SimpleNamespace(all=lambda: self._many, first=lambda: (self._many[0] if self._many else None))


class _FakeDB:
    def __init__(self, results): self._r = list(results); self.added = []
    async def execute(self, *a, **k): return self._r.pop(0) if self._r else _ExecResult()
    def add(self, o): self.added.append(o)
    async def commit(self): pass


@pytest.mark.asyncio
async def test_patch_captions_merges(monkeypatch):
    dna = SimpleNamespace(captions={"intro": "old"})
    async def _job404(jid, db): return SimpleNamespace(id="J-0001")
    monkeypatch.setattr(J, "_get_job_or_404", _job404)
    db = _FakeDB([_ExecResult(dna)])
    r = await J.update_captions("J-0001", J.CaptionsUpdate(outro="bye"), db)
    assert r["data"]["captions"] == {"intro": "old", "outro": "bye"}


@pytest.mark.asyncio
async def test_rebuild_endpoint_rejects_render(monkeypatch):
    async def _job404(jid, db): return SimpleNamespace(id="J-0001", status="render")
    monkeypatch.setattr(J, "_get_job_or_404", _job404)
    with pytest.raises(J.HTTPException) as ei:
        await J.rebuild_captions("J-0001", _FakeDB([]))
    assert ei.value.status_code == 409


@pytest.mark.asyncio
async def test_rebuild_with_captions_no_clip_returns_false():
    job = SimpleNamespace(id="J-0001", title="T", project_dir="/tmp/x", length_target_min=1)
    # 查 video assets 回空 → 無 raw clip
    db = _FakeDB([_ExecResult(many=[])])
    assert await C.rebuild_with_captions(job, db) is False


@pytest.mark.asyncio
async def test_rebuild_with_captions_happy(monkeypatch, tmp_path):
    proj = tmp_path / "proj"
    (proj / "selected").mkdir(parents=True)
    clip_path = proj / "selected" / "clip.mp4"
    clip_path.write_bytes(b"x")
    raw_clip = SimpleNamespace(path=str(clip_path), meta={"role": "clip"},
                               type="video", is_winner=False)
    dna = SimpleNamespace(captions={"intro": "hi"})
    job = SimpleNamespace(id="J-0001", title="T", project_dir=str(proj), length_target_min=1)

    # execute 呼叫序：1) 查 video assets(找 clip) 2) 查 dna 3) 查 video winners
    db = _FakeDB([_ExecResult(many=[raw_clip]), _ExecResult(dna), _ExecResult(many=[])])

    seen = {}
    async def _assemble(clip, secs, out, intro_text="", outro_text=""):
        seen["intro"] = intro_text; seen["outro"] = outro_text; return True
    async def _mix(v, a, o): return True
    pkg_seen = {}
    async def _pkg(j, d, notify=True): pkg_seen["notify"] = notify; return True
    monkeypatch.setattr("orchestrator.services.video._assemble_video", _assemble)
    monkeypatch.setattr("orchestrator.services.music._mix_audio_video", _mix)
    monkeypatch.setattr("orchestrator.services.packaging.run_package_stage", _pkg)

    ok = await C.rebuild_with_captions(job, db)
    assert ok is True
    assert seen["intro"] == "hi" and seen["outro"] == "Thanks for listening"
    assert any(getattr(a, "is_winner", False) for a in db.added)
    assert pkg_seen["notify"] is False        # G-09：重打包不重發通知
