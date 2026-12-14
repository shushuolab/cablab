"""知识点局部增删的纯测试, 不使用数据库 fixture。"""

import copy
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from app.models.knowledge_point import KnowledgePoint
from app.schemas.outline_edit import DeleteKnowledgePoints, SaveKnowledgePoint, SaveKnowledgePointTool
from app.services.outline_edit import delete_proposed_points, diff_chapters, save_proposed_point
from pydantic import ValidationError


@pytest.fixture
def chapters():
    def point(title):
        return {
            "id": str(uuid4()),
            "title": title,
            "description": f"{title}的原描述",
            "question_context": {
                "core_concepts": [title, "基础"],
                "key_terms": ["原术语"],
                "common_misconceptions": ["原误区"],
            },
        }

    return [
        {"title": "第一章", "description": "原章节描述", "knowledge_points": [point("调度"), point("内存")]},
        {"title": "第二章", "description": "", "knowledge_points": [point("网络")]},
    ]


def new_point(**changes):
    return {
        "chapter_index": 0,
        "title": "新知识",
        "description": "新学习范围",
        "core_concepts": ["新概念"],
        "key_terms": ["新术语"],
        "common_misconceptions": ["新误区"],
        **changes,
    }


def test_model_numbering_matches_display_and_only_converts_explicit_fields():
    props = SaveKnowledgePointTool.model_json_schema()["properties"]
    assert "chapter_index" not in props and "order_index" not in props
    assert props["chapter_number"]["minimum"] == props["position"]["minimum"] == 1
    params = SaveKnowledgePointTool(
        chapter_number=3,
        position=1,
        title="新知识",
        description="范围",
        core_concepts=["概念"],
        key_terms=["术语"],
        common_misconceptions=["误区"],
    )
    internal = params.to_internal()
    assert internal.chapter_index == 2 and internal.order_index == 0
    patch = SaveKnowledgePointTool(id=uuid4(), title="改名").to_internal()
    assert patch.model_fields_set == {"id", "title"}
    for field in ("chapter_number", "position"):
        for value in (0, -1, None):
            with pytest.raises(ValidationError):
                SaveKnowledgePointTool(id=uuid4(), **{field: value})


def test_model_cannot_submit_internal_zero_based_field_names():
    for field in ("chapter_index", "order_index"):
        with pytest.raises(ValidationError):
            SaveKnowledgePointTool(id=uuid4(), **{field: 1})


def test_add_allocates_id_and_only_changes_selected_chapter(chapters):
    before = copy.deepcopy(chapters)
    proposed, result = save_proposed_point(chapters, SaveKnowledgePoint(**new_point()))
    assert chapters == before
    assert proposed[1] == before[1]
    assert proposed[0]["knowledge_points"][:2] == before[0]["knowledge_points"]
    added = proposed[0]["knowledge_points"][-1]
    assert str(UUID(result["id"])) == added["id"]
    assert added["question_context"]["core_concepts"] == ["新概念"]
    assert result["status"] == "staged" and result["order_index"] == 2
    assert "chapters" not in result and len(str(result)) < 300


def test_optional_fields_advertise_actual_non_null_types_and_encoded_arrays_are_validated():
    props = SaveKnowledgePoint.model_json_schema()["properties"]
    assert props["core_concepts"]["type"] == "array"
    assert props["chapter_index"]["type"] == "integer"
    assert props["title"]["type"] == "string"
    assert SaveKnowledgePoint(**new_point(core_concepts='["nice值", "调度优先级"]')).core_concepts == [
        "nice值",
        "调度优先级",
    ]
    for invalid in ('"text"', "{}", "[]", '["重复", "重复"]', "not json", "[1]"):
        with pytest.raises(ValidationError):
            SaveKnowledgePoint(**new_point(core_concepts=invalid))


def test_partial_update_retains_context_description_id_and_position(chapters):
    original = copy.deepcopy(chapters)
    old = chapters[0]["knowledge_points"][0]
    proposed, result = save_proposed_point(chapters, SaveKnowledgePoint(id=old["id"], title="调度新标题"))
    changed = proposed[0]["knowledge_points"][0]
    assert changed == {**old, "title": "调度新标题"}
    assert result["id"] == old["id"] and "replaced_id" not in result
    assert proposed[0]["knowledge_points"][1:] == chapters[0]["knowledge_points"][1:]
    assert chapters == original


@pytest.mark.parametrize("move", [{"order_index": 1}, {"chapter_index": 1}, {"chapter_index": 1, "order_index": 0}])
def test_move_preserves_point_and_uses_final_position(chapters, move):
    old = copy.deepcopy(chapters[0]["knowledge_points"][0])
    proposed, result = save_proposed_point(chapters, SaveKnowledgePoint(id=old["id"], **move))
    assert proposed[result["chapter_index"]]["knowledge_points"][result["order_index"]] == old
    assert sum(k["id"] == old["id"] for ch in proposed for k in ch["knowledge_points"]) == 1


@pytest.mark.parametrize("explicit", [False, True])
def test_content_replacement_allocates_new_id_and_reports_learning_reset(chapters, explicit):
    old = chapters[0]["knowledge_points"][0]
    params = {
        "id": old["id"],
        "title": "更换后",
        "description": "新的学习范围",
        "core_concepts": old["question_context"]["core_concepts"] if explicit else ["不同概念"],
        "key_terms": ["新的术语"],
        "common_misconceptions": ["新的误区"],
        "replace_content": explicit,
    }
    proposed, result = save_proposed_point(chapters, SaveKnowledgePoint(**params))
    assert result["id"] != old["id"] and result["replaced_id"] == old["id"]
    assert result["requires_learning"] is True
    assert proposed[0]["knowledge_points"][0]["id"] == result["id"]
    assert all(k["id"] != old["id"] for ch in proposed for k in ch["knowledge_points"])
    assert chapters[0]["knowledge_points"][0] == old


def test_reordering_same_core_concepts_does_not_replace_point(chapters):
    old = chapters[0]["knowledge_points"][0]
    proposed, result = save_proposed_point(
        chapters,
        SaveKnowledgePoint(id=old["id"], core_concepts=list(reversed(old["question_context"]["core_concepts"]))),
    )
    assert proposed == chapters and result["id"] == old["id"]


@pytest.mark.parametrize(
    "changes",
    [
        {"id": str(uuid4()), "title": "外部"},
        {"chapter_index": 3},
        {"order_index": 10},
        {"title": "内存"},
    ],
)
def test_save_rejects_invalid_target_position_and_duplicate_title_without_mutation(chapters, changes):
    before = copy.deepcopy(chapters)
    with pytest.raises(ValueError):
        save_proposed_point(chapters, SaveKnowledgePoint(**new_point(**changes)))
    assert chapters == before


def test_replacement_requires_complete_new_content(chapters):
    before = copy.deepcopy(chapters)
    with pytest.raises(ValueError, match="实质更换内容"):
        save_proposed_point(
            chapters, SaveKnowledgePoint(id=chapters[0]["knowledge_points"][0]["id"], core_concepts=["改变范围"])
        )
    assert chapters == before


@pytest.mark.parametrize("field", ["title", "description", "core_concepts", "key_terms", "common_misconceptions"])
@pytest.mark.parametrize("replace", [False, True])
def test_add_and_explicit_replacement_require_every_content_field(field, replace):
    params = new_point()
    if replace:
        params.update(id=str(uuid4()), replace_content=True)
    params.pop(field)
    with pytest.raises(ValidationError, match=field):
        SaveKnowledgePoint(**params)
    params["chapter_number"] = params.pop("chapter_index") + 1
    with pytest.raises(ValidationError, match=field):
        SaveKnowledgePointTool(**params)


@pytest.mark.parametrize("field", ["core_concepts", "key_terms", "common_misconceptions"])
@pytest.mark.parametrize("value", [[], None, [" "], ["重复", "重复"]])
def test_content_lists_cannot_be_empty_null_blank_or_duplicate(field, value):
    with pytest.raises(ValidationError):
        SaveKnowledgePoint(**new_point(**{field: value}))


@pytest.mark.parametrize("field", ["key_terms", "common_misconceptions"])
def test_inferred_replacement_cannot_bypass_complete_content_validation(chapters, field):
    before = copy.deepcopy(chapters)
    params = new_point(id=chapters[0]["knowledge_points"][0]["id"])
    params.pop(field)
    with pytest.raises(ValueError, match=field):
        save_proposed_point(chapters, SaveKnowledgePoint(**params))
    assert chapters == before


@pytest.mark.parametrize("replace", [False, True])
def test_new_content_preserves_generated_terms_and_misconceptions(chapters, replace):
    params = new_point(key_terms=["新术语"], common_misconceptions=["新内容的常见误解"])
    if replace:
        params.update(id=chapters[0]["knowledge_points"][0]["id"], replace_content=True)
    proposed, result = save_proposed_point(chapters, SaveKnowledgePoint(**params))
    point = proposed[result["chapter_index"]]["knowledge_points"][result["order_index"]]
    assert point["question_context"] == {
        "core_concepts": ["新概念"],
        "key_terms": ["新术语"],
        "common_misconceptions": ["新内容的常见误解"],
    }


@pytest.mark.parametrize("field", ["key_terms", "common_misconceptions"])
def test_assessment_content_cannot_silently_change_on_existing_identity(chapters, field):
    before = copy.deepcopy(chapters)
    with pytest.raises(ValueError, match="replace_content"):
        save_proposed_point(
            chapters, SaveKnowledgePoint(id=chapters[0]["knowledge_points"][0]["id"], **{field: ["新的出题内容"]})
        )
    assert chapters == before
    for value in (None, [""], ["重复", "重复"], ["x" * 257]):
        with pytest.raises(ValidationError):
            SaveKnowledgePoint(**new_point(**{field: value}))


def test_update_in_full_chapter_allowed_but_add_is_rejected(chapters):
    first = chapters[0]["knowledge_points"][0]
    chapters[0]["knowledge_points"] = [
        {**copy.deepcopy(first), "id": str(uuid4()), "title": f"点{i}"} for i in range(100)
    ]
    proposed, _ = save_proposed_point(
        chapters, SaveKnowledgePoint(id=chapters[0]["knowledge_points"][0]["id"], title="更新")
    )
    assert len(proposed[0]["knowledge_points"]) == 100
    with pytest.raises(ValueError, match="最多包含"):
        save_proposed_point(chapters, SaveKnowledgePoint(**new_point()))


def test_restore_uses_owned_removed_id_and_preserves_original_content(chapters):
    removed = {
        "id": str(uuid4()),
        "title": "移除过的点",
        "description": "原描述",
        "question_context": {"core_concepts": ["原范围"]},
        "chapter_index": 0,
        "order_index": 99,
    }
    proposed, result = save_proposed_point(chapters, SaveKnowledgePoint(id=removed["id"]), {removed["id"]: removed})
    assert result["id"] == removed["id"] and result["restored"] is True
    restored = proposed[0]["knowledge_points"][-1]
    assert restored == {key: value for key, value in removed.items() if key not in {"chapter_index", "order_index"}}


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"chapter_index": 0, "title": "标题"},
        new_point(title="   "),
        new_point(description=" "),
        new_point(core_concepts=[]),
        new_point(core_concepts=["重复", "重复"]),
        new_point(core_concepts=[" "]),
        new_point(core_concepts=[str(i) for i in range(6)]),
        new_point(core_concepts=["字" * 257]),
        new_point(chapter_index=-1),
        new_point(id=str(uuid4()), title=None),
        new_point(question_context={}),
        new_point(outline_id=str(uuid4())),
        new_point(chapters=[]),
    ],
)
def test_schema_rejects_missing_blank_null_oversized_and_unscoped_fields(params):
    with pytest.raises(ValidationError):
        SaveKnowledgePoint(**params)


def test_delete_is_atomic_and_preserves_remaining_points(chapters):
    before = copy.deepcopy(chapters)
    kid = chapters[0]["knowledge_points"][0]["id"]
    proposed, result = delete_proposed_points(chapters, DeleteKnowledgePoints(knowledge_point_ids=[kid, kid]))
    assert chapters == before and proposed[0]["knowledge_points"] == before[0]["knowledge_points"][1:]
    assert proposed[1] == before[1] and result["remaining_count"] == 2
    for ids in [[kid, str(uuid4())], [k["id"] for ch in chapters for k in ch["knowledge_points"]]]:
        with pytest.raises(ValueError):
            delete_proposed_points(chapters, DeleteKnowledgePoints(knowledge_point_ids=ids))
        assert chapters == before


def original_points(chapters: list[dict]) -> list[KnowledgePoint]:
    return [
        KnowledgePoint(
            id=UUID(k["id"]),
            title=k["title"],
            description=k["description"],
            chapter_index=ci,
            order_index=ki,
            removed_at=None,
        )
        for ci, chapter in enumerate(chapters)
        for ki, k in enumerate(chapter["knowledge_points"])
    ]


@pytest.mark.parametrize("indexes", [[0], [1], [0, 2]])
def test_diff_deletion_does_not_report_automatic_renumbering(chapters, indexes):
    first = chapters[0]["knowledge_points"][0]
    chapters[0]["knowledge_points"] = [
        {**copy.deepcopy(first), "id": str(uuid4()), "title": f"点{i}"} for i in range(5)
    ]
    originals = original_points(chapters)
    deleted = [chapters[0]["knowledge_points"][i] for i in indexes]
    proposed, _ = delete_proposed_points(
        chapters, DeleteKnowledgePoints(knowledge_point_ids=[p["id"] for p in deleted])
    )
    changes = diff_chapters(proposed, originals)
    assert changes == {"added": [], "removed": [p["title"] for p in deleted], "restored": [], "modified": []}


def test_diff_insert_and_restore_do_not_adjust_following_points(chapters):
    originals = original_points(chapters)
    proposed, _ = save_proposed_point(chapters, SaveKnowledgePoint(**new_point(order_index=0)))
    assert diff_chapters(proposed, originals) == {"added": ["新知识"], "removed": [], "restored": [], "modified": []}
    inserted = proposed[0]["knowledge_points"][0]
    originals.append(
        KnowledgePoint(
            id=UUID(inserted["id"]),
            title=inserted["title"],
            description=inserted["description"],
            chapter_index=0,
            order_index=0,
            removed_at=datetime(2026, 10, 28, tzinfo=UTC),
        )
    )
    assert diff_chapters(proposed, originals) == {"added": [], "removed": [], "restored": ["新知识"], "modified": []}


def test_diff_cross_chapter_move_only_adjusts_moved_point(chapters):
    originals = original_points(chapters)
    moved = chapters[0]["knowledge_points"][0]
    proposed, _ = save_proposed_point(chapters, SaveKnowledgePoint(id=moved["id"], chapter_index=1, order_index=0))
    assert diff_chapters(proposed, originals) == {
        "added": [],
        "removed": [],
        "restored": [],
        "modified": [moved["title"]],
    }


@pytest.mark.parametrize("field,value", [("title", "润色标题"), ("description", "润色描述")])
def test_diff_still_reports_content_change_after_deletion(chapters, field, value):
    originals = original_points(chapters)
    proposed, _ = delete_proposed_points(
        chapters, DeleteKnowledgePoints(knowledge_point_ids=[chapters[0]["knowledge_points"][0]["id"]])
    )
    remaining = proposed[0]["knowledge_points"][0]
    remaining[field] = value
    changes = diff_chapters(proposed, originals)
    assert changes["removed"] == ["调度"]
    assert changes["modified"] == [remaining["title"]]


def test_diff_still_reports_reordering_of_retained_points(chapters):
    originals = original_points(chapters)
    proposed = copy.deepcopy(chapters)
    proposed[0]["knowledge_points"].reverse()
    changes = diff_chapters(proposed, originals)
    assert set(changes["modified"]) == {"调度", "内存"}
    assert not changes["added"] and not changes["removed"]


def test_receipt_uses_final_positions_and_count_after_all_operations():
    from app.services.outline_edit import render_change_receipt

    chapters = [{"knowledge_points": [{"id": "b", "title": "B"}]}, {"knowledge_points": [{"id": "a", "title": "A"}]}]
    receipt = render_change_receipt(
        chapters,
        [
            {"operation": "updated", "id": "a", "title": "A", "chapter_index": 0, "order_index": 0},
            {"operation": "removed", "removed": ["C"]},
        ],
    )
    assert "第2章第1个" in receipt
    assert "当前共2个知识点" in receipt
    assert "学习记录保留" in receipt and "尚未保存" in receipt
