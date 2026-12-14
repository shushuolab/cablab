"""jingles 模块单元测试 (纯内存 + 假存储, 不触碰数据库)。

覆盖: 资产完整性 / 随机选曲与避重 / best-effort 追加 / 流水线便捷入口。
"""

import pytest
from app.services.jingles import (
    append_jingle,
    get_jingles,
    insert_random_jingle,
    pick_jingle,
)


class FakeStorage:
    """记录 append 调用的假存储; fail=True 时模拟写入异常。"""

    def __init__(self, fail: bool = False):
        self.calls: list[tuple[str, bytes, int]] = []
        self.fail = fail

    async def append(self, key: str, data: bytes, position: int) -> None:
        if self.fail:
            raise OSError("simulated storage failure")
        self.calls.append((key, data, position))


def test_assets_present_and_valid_mp3():
    jingles = get_jingles()
    assert len(jingles) == 5
    names = {j.name for j in jingles}
    assert names == {
        "jingle_arpeggio",
        "jingle_warm",
        "jingle_bouncy",
        "jingle_musicbox",
        "jingle_marimba",
    }
    for j in jingles:
        # MP3 帧同步头 (11 bit 全 1)
        assert j.data[0] == 0xFF and (j.data[1] & 0xE0) == 0xE0, f"{j.name} 不是合法 MP3"
        assert 2.0 <= j.duration_seconds <= 6.0, f"{j.name} 时长异常: {j.duration_seconds}"


def test_pick_jingle_returns_asset_and_avoids_excluded():
    names = {j.name for j in get_jingles()}
    assert pick_jingle() is not None
    for excluded in names:
        for _ in range(30):
            picked = pick_jingle(exclude=excluded)
            assert picked is not None
            assert picked.name != excluded
            assert picked.name in names


@pytest.mark.asyncio
async def test_append_jingle_writes_bytes_at_position():
    jingle = get_jingles()[0]
    storage = FakeStorage()
    new_position = await append_jingle(storage, "lesson.mp3", 100, jingle)
    assert new_position == 100 + len(jingle.data)
    assert storage.calls == [("lesson.mp3", jingle.data, 100)]


@pytest.mark.asyncio
async def test_append_jingle_is_best_effort():
    jingle = get_jingles()[0]
    # 写入失败: 原样返回 position, 不抛出
    failing = FakeStorage(fail=True)
    assert await append_jingle(failing, "lesson.mp3", 42, jingle) == 42
    # jingle 为 None: 不产生任何写入
    storage = FakeStorage()
    assert await append_jingle(storage, "lesson.mp3", 0, None) == 0
    assert storage.calls == []


@pytest.mark.asyncio
async def test_insert_random_jingle_chain_and_failure_state():
    storage = FakeStorage()
    # 开场: exclude=None, 成功插入
    pos, secs, name = await insert_random_jingle(storage, "lesson.mp3", 0)
    assert pos > 0 and secs > 0 and isinstance(name, str)
    # 节间: 避开上一段
    pos2, secs2, name2 = await insert_random_jingle(storage, "lesson.mp3", pos, exclude=name)
    assert name2 != name
    assert pos2 > pos and secs2 > 0
    assert len(storage.calls) == 2
    # 失败路径: 位置/时长/名称保持原状, exclude 可继续续传
    failing = FakeStorage(fail=True)
    pos3, secs3, name3 = await insert_random_jingle(failing, "lesson.mp3", 99, exclude=name2)
    assert (pos3, secs3, name3) == (99, 0.0, name2)
